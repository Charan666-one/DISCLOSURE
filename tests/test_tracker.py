from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import stat
import time

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from argon2 import PasswordHasher
from botocore.exceptions import ClientError
from starlette.requests import Request

from backend import backup as backup_module
from backend import main
from backend.auth import SESSION_COOKIE, token_digest
from backend.backup import (
    create_backup,
    restore_backup,
    upload_independent_backup,
    verify_backup,
)
from backend.config import load_settings


@pytest.fixture
def unauthenticated_client(tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_TRACKER_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("AUTH_PASSWORD_HASH", PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("test-password"))
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-with-at-least-32-bytes")
    monkeypatch.setenv("ALLOWED_HOSTS", "testserver")
    monkeypatch.setenv(
        "TRUSTED_ORIGINS",
        "https://disclosure.example,http://localhost:8000,http://127.0.0.1:8000",
    )
    main.initialize_database()
    with TestClient(main.app) as test_client:
        yield test_client


@pytest.fixture
def client(unauthenticated_client):
    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]
    response = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    unauthenticated_client.headers.update({"X-CSRF-Token": response.json()["csrf_token"]})
    yield unauthenticated_client


def create_node(client, title, **values):
    response = client.post("/api/nodes", json={"title": title, **values})
    assert response.status_code == 201
    return response.json()


def test_login_requires_csrf_and_authenticates_with_http_only_cookie(unauthenticated_client):
    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]
    missing_csrf = unauthenticated_client.post(
        "/api/auth/login", json={"password": "test-password"}
    )
    assert missing_csrf.status_code == 403

    response = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    assert response.headers["set-cookie"].lower().find("httponly") >= 0
    assert unauthenticated_client.cookies.get(SESSION_COOKIE)
    assert unauthenticated_client.get("/api/auth/session").json()["authenticated"] is True


def test_failed_login_is_generic_and_rate_limited(unauthenticated_client):
    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]
    responses = [
        unauthenticated_client.post(
            "/api/auth/login",
            json={"password": "incorrect"},
            headers={"X-CSRF-Token": csrf},
        )
        for _ in range(5)
    ]
    assert all(response.status_code == 401 for response in responses)
    assert {response.json()["detail"] for response in responses} == {"Invalid credentials"}

    limited = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "incorrect"},
        headers={"X-CSRF-Token": csrf},
    )
    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "900"


def test_private_api_requires_authentication_and_health_is_public(unauthenticated_client):
    assert unauthenticated_client.get("/api/nodes").status_code == 401
    assert unauthenticated_client.post("/api/nodes", json={"title": "Private"}).status_code == 401
    assert unauthenticated_client.get("/api/health").json() == {"status": "ok"}


def test_logout_revokes_the_current_session(client):
    response = client.post(
        "/api/auth/logout",
        headers={"Origin": "https://disclosure.example"},
    )
    assert response.status_code == 204
    assert client.get("/api/nodes").status_code == 401


def test_logout_without_a_session_still_requires_csrf(unauthenticated_client):
    response = unauthenticated_client.post("/api/auth/logout")
    assert response.status_code == 403


def test_state_changes_require_csrf(client):
    client.headers.pop("X-CSRF-Token")
    response = client.post("/api/nodes", json={"title": "No CSRF"})
    assert response.status_code == 403


def test_expired_session_is_rejected(client):
    session_token = client.cookies.get(SESSION_COOKIE)
    session_hash = token_digest(session_token, "test-session-secret-with-at-least-32-bytes")
    with main.connect() as connection:
        connection.execute(
            "UPDATE auth_sessions SET expires_at = 0 WHERE token_hash = ?", (session_hash,)
        )
    assert client.get("/api/nodes").status_code == 401


def test_nested_nodes_aggregate_and_record_status_history(client):
    goal = create_node(client, "Learn Italian")
    first = create_node(client, "Practice", parent_id=goal["id"], priority=1, progress_override=100)
    create_node(client, "Study", parent_id=goal["id"], priority=3, progress_override=0)

    equal_tree = client.get("/api/nodes?aggregation=equal").json()
    weighted_tree = client.get("/api/nodes?aggregation=weighted").json()
    assert equal_tree[0]["progress"] == 50
    assert weighted_tree[0]["progress"] == 25

    updated = client.patch(f"/api/nodes/{first['id']}", json={"status": "in_progress"})
    assert updated.status_code == 200
    history = client.get(f"/api/nodes/{first['id']}/history").json()
    assert [event["event_type"] for event in history][:2] == ["status.changed", "node.created"]


def test_move_rejects_parent_cycle(client):
    parent = create_node(client, "Parent")
    child = create_node(client, "Child", parent_id=parent["id"])
    response = client.patch(f"/api/nodes/{parent['id']}", json={"parent_id": child["id"]})
    assert response.status_code == 409
    assert response.json()["detail"].startswith("A node cannot be moved")


def test_list_nodes_rejects_orphan_parent_reference(client):
    node = create_node(client, "Orphaned node")
    with main.connect() as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute(
            "UPDATE nodes SET parent_id = ? WHERE id = ?", ("missing-parent", node["id"])
        )

    response = client.get("/api/nodes")
    assert response.status_code == 500
    assert "missing parent" in response.json()["detail"]


def test_list_nodes_rejects_corrupt_parent_cycle(client):
    parent = create_node(client, "Parent")
    child = create_node(client, "Child", parent_id=parent["id"])
    with main.connect() as connection:
        connection.execute(
            "UPDATE nodes SET parent_id = ? WHERE id = ?", (child["id"], parent["id"])
        )

    response = client.get("/api/nodes")
    assert response.status_code == 500
    assert "contains a cycle" in response.json()["detail"]


def test_sibling_order_can_be_changed_and_move_appends(client):
    parent = create_node(client, "Parent")
    first = create_node(client, "First", parent_id=parent["id"])
    second = create_node(client, "Second", parent_id=parent["id"])
    third = create_node(client, "Third", parent_id=parent["id"])
    moved = client.patch(f"/api/nodes/{third['id']}", json={"position": 0})
    assert moved.status_code == 200
    children = client.get("/api/nodes").json()[0]["children"]
    assert [child["title"] for child in children] == ["Third", "First", "Second"]

    other_parent = create_node(client, "Other")
    response = client.patch(f"/api/nodes/{first['id']}", json={"parent_id": other_parent["id"]})
    assert response.status_code == 200
    children = client.get("/api/nodes").json()
    other = next(node for node in children if node["id"] == other_parent["id"])
    assert other["children"][0]["id"] == first["id"]


def test_dependencies_are_distinct_and_cycles_are_rejected(client):
    first = create_node(client, "First")
    second = create_node(client, "Second")
    third = create_node(client, "Third")
    assert client.post(
        f"/api/nodes/{first['id']}/dependencies",
        json={"target_id": second["id"], "kind": "depends_on"},
    ).status_code == 201
    assert client.post(
        f"/api/nodes/{second['id']}/dependencies",
        json={"target_id": third["id"], "kind": "depends_on"},
    ).status_code == 201
    cycle = client.post(
        f"/api/nodes/{third['id']}/dependencies",
        json={"target_id": first["id"], "kind": "depends_on"},
    )
    assert cycle.status_code == 409
    assert "cycle" in cycle.json()["detail"]


def test_deleting_subtree_preserves_event_history(client):
    parent = create_node(client, "Parent")
    child = create_node(client, "Child", parent_id=parent["id"])
    response = client.delete(f"/api/nodes/{parent['id']}")
    assert response.status_code == 204
    assert client.get("/api/nodes").json() == []
    with main.connect() as connection:
        preserved = connection.execute(
            "SELECT node_title, event_type, node_id FROM events WHERE node_title = ?",
            ("Parent",),
        ).fetchall()
    assert any(row["event_type"] == "node.deleted" and row["node_id"] is None for row in preserved)
    assert client.get(f"/api/nodes/{child['id']}").status_code == 404


def test_blank_titles_are_rejected(client):
    response = client.post("/api/nodes", json={"title": "   "})
    assert response.status_code == 422


def test_canvas_coordinates_persist_and_record_history(client):
    node = create_node(client, "Map node", canvas_x=120, canvas_y=240)
    updated = client.patch(
        f"/api/nodes/{node['id']}", json={"canvas_x": 330, "canvas_y": 450}
    )
    assert updated.status_code == 200
    assert (updated.json()["canvas_x"], updated.json()["canvas_y"]) == (330, 450)
    history = client.get(f"/api/nodes/{node['id']}/history").json()
    map_event = next(event for event in history if event["event_type"] == "map.position.changed")
    assert map_event["from_value"] == {"x": 120.0, "y": 240.0}
    assert map_event["to_value"] == {"x": 330, "y": 450}


def test_reset_layout_clears_project_and_descendant_positions(client):
    project = create_node(client, "Project", canvas_x=80, canvas_y=90)
    block = create_node(client, "Block", parent_id=project["id"], canvas_x=300, canvas_y=400)
    response = client.post(f"/api/nodes/{project['id']}/reset-layout")
    assert response.status_code == 200
    assert response.json()["nodes_reset"] == 2
    nodes = client.get("/api/nodes").json()
    assert nodes[0]["canvas_x"] is None
    assert nodes[0]["children"][0]["canvas_y"] is None
    history = client.get(f"/api/nodes/{block['id']}/history").json()
    assert history[0]["event_type"] == "map.layout.reset"


def test_additive_migration_keeps_legacy_node_data(tmp_path, monkeypatch):
    database = tmp_path / "legacy.db"
    monkeypatch.setenv("GOAL_TRACKER_DB", str(database))
    with sqlite3.connect(database) as connection:
        connection.execute(
            """CREATE TABLE nodes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, parent_id TEXT,
                position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "INSERT INTO nodes VALUES (?,?,?,?,?,?)",
            ("legacy-id", "Existing project", None, 0, "created", "updated"),
        )

    main.initialize_database()
    with main.connect() as connection:
        migrated = connection.execute(
            "SELECT id,title,canvas_x,canvas_y FROM nodes WHERE id='legacy-id'"
        ).fetchone()
    assert tuple(migrated) == ("legacy-id", "Existing project", None, None)


def test_database_uses_private_permissions_and_foreign_key_enforcement(client):
    with main.connect() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert stat.S_IMODE(main.db_path().stat().st_mode) == 0o600


def test_sqlite_backup_can_be_verified_and_restored(client, tmp_path):
    project = create_node(client, "Preserved project")
    database_path = main.db_path()
    backup_path = create_backup(database_path, tmp_path / "backups")
    assert backup_path != database_path
    verify_backup(backup_path)

    restored_path = tmp_path / "restored.db"
    restore_backup(backup_path, restored_path)
    with sqlite3.connect(restored_path) as restored:
        row = restored.execute("SELECT id, title FROM nodes").fetchone()
    assert row == (project["id"], "Preserved project")


def test_local_backup_never_overwrites_an_existing_timestamp(client, tmp_path, monkeypatch):
    fixed_time = datetime(2026, 1, 1, tzinfo=timezone.utc)

    class FixedDatetime:
        @staticmethod
        def now(tz=None):
            return fixed_time

    monkeypatch.setattr(backup_module, "datetime", FixedDatetime)
    backup_directory = tmp_path / "backups"
    first_backup = create_backup(main.db_path(), backup_directory)
    first_contents = first_backup.read_bytes()

    with pytest.raises(FileExistsError):
        create_backup(main.db_path(), backup_directory)

    assert first_backup.read_bytes() == first_contents
    verify_backup(first_backup)


def test_online_backup_includes_committed_wal_data(tmp_path):
    database_path = tmp_path / "wal-source.db"
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.executescript(
        """
        CREATE TABLE nodes (
            id TEXT PRIMARY KEY, title TEXT, parent_id TEXT, position INTEGER,
            created_at TEXT, updated_at TEXT
        );
        CREATE TABLE dependencies (
            source_id TEXT, target_id TEXT, kind TEXT, created_at TEXT
        );
        CREATE TABLE events (
            id TEXT, node_id TEXT, node_title TEXT, event_type TEXT, created_at TEXT
        );
        """
    )
    connection.execute(
        "INSERT INTO nodes VALUES ('wal-node', 'Committed in WAL', NULL, 0, 'now', 'now')"
    )
    connection.commit()
    wal_path = Path(f"{database_path}-wal")
    assert wal_path.is_file() and wal_path.stat().st_size > 0

    backup_path = create_backup(database_path, tmp_path / "backups")
    with sqlite3.connect(backup_path) as backup_connection:
        title = backup_connection.execute(
            "SELECT title FROM nodes WHERE id = 'wal-node'"
        ).fetchone()[0]
    connection.close()
    assert title == "Committed in WAL"


def test_remote_backup_configuration_and_successful_upload(client, tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_BUCKET", "disclosure-independent")
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_PREFIX", "/private/archive/")
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_REGION", "us-east-1")
    monkeypatch.setenv(
        "GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL", "https://objects.example/"
    )
    settings = load_settings(validate=True)
    assert settings.remote_backup_bucket == "disclosure-independent"
    assert settings.remote_backup_prefix == "private/archive"
    assert settings.remote_backup_endpoint_url == "https://objects.example"

    backup_path = create_backup(main.db_path(), tmp_path / "local")

    class FakeS3Client:
        def put_object(self, **parameters):
            self.parameters = parameters
            self.body = parameters["Body"].read()

    fake_client = FakeS3Client()
    monkeypatch.setattr(
        backup_module.boto3,
        "client",
        lambda service, **options: fake_client,
    )
    remote_path = upload_independent_backup(backup_path, settings)

    assert remote_path == (
        "s3://disclosure-independent/private/archive/" + backup_path.name
    )
    assert fake_client.parameters["IfNoneMatch"] == "*"
    assert fake_client.parameters["ChecksumSHA256"]
    assert fake_client.body == backup_path.read_bytes()


def test_failed_remote_upload_reports_error_and_keeps_local_backup(
    unauthenticated_client, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("GOAL_TRACKER_BACKUP_DIR", str(tmp_path / "local-backups"))
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_BUCKET", "disclosure-independent")
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_PREFIX", "private/archive")
    monkeypatch.delenv("GOAL_TRACKER_REMOTE_BACKUP_REGION", raising=False)
    monkeypatch.delenv("GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL", raising=False)
    secret_text = "do-not-print-this-test-secret"

    class FailingS3Client:
        def put_object(self, **parameters):
            raise ClientError(
                {
                    "Error": {
                        "Code": "AccessDenied",
                        "Message": secret_text,
                    }
                },
                "PutObject",
            )

    monkeypatch.setattr(
        backup_module.boto3,
        "client",
        lambda service, **options: FailingS3Client(),
    )
    assert backup_module.main(["create"]) == 1
    output = capsys.readouterr()

    local_backups = list((tmp_path / "local-backups").glob("disclosure-*.sqlite3"))
    assert len(local_backups) == 1
    verify_backup(local_backups[0])
    assert str(local_backups[0]) in output.out
    assert str(local_backups[0]) in output.err
    assert "AccessDenied" in output.err
    assert secret_text not in output.out + output.err


def test_database_data_survives_application_restart(client):
    project = create_node(client, "Persistent project")
    with TestClient(main.app) as restarted:
        csrf = restarted.get("/api/auth/csrf").json()["csrf_token"]
        login = restarted.post(
            "/api/auth/login",
            json={"password": "test-password"},
            headers={"X-CSRF-Token": csrf},
        )
        restarted.headers.update({"X-CSRF-Token": login.json()["csrf_token"]})
        roots = restarted.get("/api/nodes").json()
    assert roots[0]["id"] == project["id"]


def test_origin_referer_and_originless_csrf_policy(client):
    malicious = client.post(
        "/api/nodes",
        json={"title": "Malicious"},
        headers={"Origin": "https://evil.example"},
    )
    assert malicious.status_code == 403
    assert malicious.json()["detail"] == "Origin not allowed"

    wrong_port = client.post(
        "/api/nodes",
        json={"title": "Wrong port"},
        headers={"Origin": "https://disclosure.example:8443"},
    )
    assert wrong_port.status_code == 403

    malformed = client.post(
        "/api/nodes",
        json={"title": "Malformed"},
        headers={"Origin": "https://disclosure.example/path"},
    )
    assert malformed.status_code == 403

    trusted_origin = client.post(
        "/api/nodes",
        json={"title": "Trusted origin"},
        headers={"Origin": "https://disclosure.example"},
    )
    assert trusted_origin.status_code == 201

    trusted_referer = client.post(
        "/api/nodes",
        json={"title": "Trusted referer"},
        headers={"Referer": "https://disclosure.example/projects/1?view=map"},
    )
    assert trusted_referer.status_code == 201

    malicious_referer = client.post(
        "/api/nodes",
        json={"title": "Malicious referer"},
        headers={"Referer": "https://evil.example/form"},
    )
    assert malicious_referer.status_code == 403

    originless_with_csrf = client.post(
        "/api/nodes",
        json={"title": "Originless client"},
    )
    assert originless_with_csrf.status_code == 201

    client.headers.pop("X-CSRF-Token")
    originless_without_csrf = client.post(
        "/api/nodes",
        json={"title": "Originless without csrf"},
    )
    assert originless_without_csrf.status_code == 403


def test_trusted_origin_normalization_and_malformed_origin_config(monkeypatch):
    monkeypatch.setenv("TRUSTED_ORIGINS", "https://Disclosure.example:443/")
    settings = load_settings(validate=False)
    assert settings.trusted_origins == ("https://disclosure.example",)

    monkeypatch.setenv("TRUSTED_ORIGINS", "https://disclosure.example/path")
    with pytest.raises(RuntimeError, match="valid web origins"):
        load_settings(validate=False)


def test_login_origin_and_csrf_protection(unauthenticated_client):
    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]
    malicious = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={
            "Origin": "https://evil.example",
            "X-CSRF-Token": csrf,
        },
    )
    assert malicious.status_code == 403

    missing_token = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={"Origin": "https://disclosure.example"},
    )
    assert missing_token.status_code == 403

    success = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={
            "Origin": "https://disclosure.example",
            "X-CSRF-Token": csrf,
        },
    )
    assert success.status_code == 200


def test_logout_rejects_missing_or_untrusted_csrf(client):
    untrusted = client.post(
        "/api/auth/logout",
        headers={"Origin": "https://evil.example"},
    )
    assert untrusted.status_code == 403

    missing_csrf = client.post(
        "/api/auth/logout",
        headers={
            "Origin": "https://disclosure.example",
            "X-CSRF-Token": "",
        },
    )
    assert missing_csrf.status_code == 403

    valid = client.post(
        "/api/auth/logout",
        headers={
            "Referer": "https://disclosure.example/account",
            "X-CSRF-Token": client.headers["X-CSRF-Token"],
        },
    )
    assert valid.status_code == 204


def test_security_headers_are_added_to_success_and_error_responses(client):
    success = client.get("/api/nodes")
    assert success.headers["x-content-type-options"] == "nosniff"
    assert success.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert success.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in success.headers["content-security-policy"]

    unauthenticated = client.get("/api/health")
    assert unauthenticated.headers["content-security-policy"]


def test_account_wide_login_tracking_covers_distributed_ip_attempts(unauthenticated_client):
    account_key = main._account_login_key(
        "test-session-secret-with-at-least-32-bytes"
    )
    now = 1000
    for index in range(10):
        assert main._reserve_login_attempt(f"ip-{index}", account_key, now) is None
    assert main._reserve_login_attempt("ip-10", account_key, now) == 900


def test_failed_login_attempt_persists_after_reopening_database(unauthenticated_client):
    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]
    response = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "incorrect"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 401

    account_key = main._account_login_key(
        "test-session-secret-with-at-least-32-bytes"
    )
    client_key = token_digest(
        "testclient", "test-session-secret-with-at-least-32-bytes"
    )
    with sqlite3.connect(main.db_path()) as reopened:
        rows = dict(
            reopened.execute(
                "SELECT client_key_hash, failures FROM login_attempts"
            ).fetchall()
        )
    assert rows[client_key] == 1
    assert rows[account_key] == 1


def test_concurrent_login_attempt_reservations_cannot_bypass_account_limit(
    unauthenticated_client,
):
    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]

    def reserve(index):
        ip_address = f"198.51.100.{index + 1}"
        request = Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/auth/login",
                "raw_path": b"/api/auth/login",
                "query_string": b"",
                "headers": [
                    (b"cookie", f"disclosure_csrf={csrf}".encode()),
                    (b"x-csrf-token", csrf.encode()),
                ],
                "server": ("testserver", 80),
                "client": (ip_address, 12345),
                "root_path": "",
            }
        )
        try:
            main.login(
                main.LoginPayload(password="incorrect"),
                request,
                Response(),
            )
        except HTTPException as exc:
            return exc.status_code
        return 200

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(reserve, range(40)))

    assert results.count(401) == 10
    assert results.count(429) == 30
    account_key = main._account_login_key(
        "test-session-secret-with-at-least-32-bytes"
    )
    with main.connect() as connection:
        account_failures = connection.execute(
            "SELECT failures FROM login_attempts WHERE client_key_hash = ?",
            (account_key,),
        ).fetchone()[0]
    assert account_failures == 10


def test_account_lockout_progressively_escalates_and_stays_bounded(
    unauthenticated_client,
):
    for threshold, expected_retry_after in ((10, 900), (20, 1800), (40, 3600)):
        account_key = f"progressive-account-{threshold}"
        now = 1000
        admitted = 0
        while admitted < threshold:
            retry_after = main._reserve_login_attempt(
                f"progressive-ip-{threshold}-{admitted}",
                account_key,
                now,
            )
            if retry_after is None:
                admitted += 1
            else:
                now += retry_after

        assert (
            main._reserve_login_attempt(
                f"progressive-ip-{threshold}-next", account_key, now
            )
            == expected_retry_after
        )


def test_ip_throttle_and_expired_window_recovery(unauthenticated_client):
    account_key = main._account_login_key(
        "test-session-secret-with-at-least-32-bytes"
    )
    for _ in range(5):
        assert main._reserve_login_attempt("same-ip", account_key, 1000) is None
    assert main._reserve_login_attempt("same-ip", account_key, 1000) == 900

    assert main._reserve_login_attempt("same-ip", account_key, 4600) is None
    client_key = "same-ip"
    with main.connect() as connection:
        row = connection.execute(
            "SELECT failures, window_started_at, blocked_until FROM login_attempts "
            "WHERE client_key_hash = ?",
            (client_key,),
        ).fetchone()
    assert tuple(row) == (1, 4600, None)


def test_account_login_window_expires(unauthenticated_client):
    account_key = main._account_login_key(
        "test-session-secret-with-at-least-32-bytes"
    )
    for index in range(10):
        assert (
            main._reserve_login_attempt(f"expired-window-ip-{index}", account_key, 1000)
            is None
        )
    assert main._reserve_login_attempt("expired-window-next", account_key, 1000) == 900
    assert (
        main._reserve_login_attempt(
            "expired-window-next-day", account_key, 1000 + main.ACCOUNT_LOGIN_WINDOW_SECONDS
        )
        is None
    )
    with main.connect() as connection:
        stale_rows = connection.execute(
            "SELECT COUNT(*) FROM login_attempts WHERE client_key_hash = ?",
            ("expired-window-ip-0",),
        ).fetchone()[0]
    assert stale_rows == 0


def test_successful_login_resets_client_and_account_counters(unauthenticated_client):
    secret = "test-session-secret-with-at-least-32-bytes"
    client_key = token_digest("testclient", secret)
    account_key = main._account_login_key(secret)
    now = int(time.time())
    for _ in range(4):
        assert main._reserve_login_attempt(client_key, account_key, now=now) is None

    csrf = unauthenticated_client.get("/api/auth/csrf").json()["csrf_token"]
    response = unauthenticated_client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    with main.connect() as connection:
        count = connection.execute(
            "SELECT COUNT(*) FROM login_attempts WHERE client_key_hash IN (?, ?)",
            (client_key, account_key),
        ).fetchone()[0]
    assert count == 0


def test_successful_login_rotates_session_tokens(client):
    old_token = client.cookies.get(SESSION_COOKIE)
    old_hash = token_digest(
        old_token,
        "test-session-secret-with-at-least-32-bytes",
    )
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    response = client.post(
        "/api/auth/login",
        json={"password": "test-password"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    with main.connect() as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM auth_sessions"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM auth_sessions WHERE token_hash = ?",
            (old_hash,),
        ).fetchone()[0] == 0


def test_production_settings_require_explicit_security_configuration(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("GOAL_TRACKER_DB", raising=False)
    monkeypatch.delenv("TRUSTED_ORIGINS", raising=False)
    with pytest.raises(RuntimeError):
        load_settings(validate=True)

    monkeypatch.setenv("GOAL_TRACKER_DB", "/data/goals.db")
    monkeypatch.setenv("AUTH_PASSWORD_HASH", PasswordHasher().hash("password"))
    monkeypatch.setenv("SESSION_SECRET", "x" * 40)
    monkeypatch.setenv("ALLOWED_HOSTS", "disclosure.example")
    monkeypatch.setenv("TRUSTED_ORIGINS", "https://disclosure.example")
    settings = load_settings(validate=True)
    assert settings.production
    assert settings.trusted_origins == ("https://disclosure.example",)


def test_production_s3_endpoint_requires_https(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_BUCKET", "disclosure-independent")
    monkeypatch.setenv("GOAL_TRACKER_REMOTE_BACKUP_ENDPOINT_URL", "http://objects.example")
    with pytest.raises(RuntimeError, match="must use HTTPS in production"):
        load_settings(validate=False)


def test_input_boundaries_reject_oversized_fields(client):
    oversized = client.post(
        "/api/nodes",
        json={"title": "Boundary", "description": "x" * 5001},
    )
    assert oversized.status_code == 422

    too_many_tags = client.post(
        "/api/nodes",
        json={"title": "Boundary", "tags": ["tag"] * 51},
    )
    assert too_many_tags.status_code == 422


def test_oversized_request_body_is_rejected(client):
    response = client.post(
        "/api/nodes",
        content="x" * (1024 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_corrupt_backup_is_rejected_without_replacing_database(client, tmp_path):
    database_path = main.db_path()
    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")

    existing = database_path
    with pytest.raises((RuntimeError, sqlite3.DatabaseError, FileNotFoundError)):
        restore_backup(corrupt, existing, tmp_path / "backups")
    assert existing.is_file()


def test_incompatible_backup_schema_is_rejected(client, tmp_path):
    incompatible = tmp_path / "incompatible.sqlite3"
    with sqlite3.connect(incompatible) as connection:
        connection.execute("CREATE TABLE nodes (id TEXT PRIMARY KEY)")
    with pytest.raises(RuntimeError):
        verify_backup(incompatible)


def test_restore_creates_pre_restore_backup_and_preserves_recovery_copy(client, tmp_path):
    original = create_node(client, "Original")
    source_backup = create_backup(main.db_path(), tmp_path / "sources")
    create_node(client, "Post-backup change")

    pre_restore_directory = tmp_path / "pre-restores"
    restore_backup(source_backup, main.db_path(), pre_restore_directory)

    pre_restore_files = list(pre_restore_directory.glob("disclosure-*.sqlite3"))
    assert len(pre_restore_files) == 1
    verify_backup(pre_restore_files[0])
    with sqlite3.connect(main.db_path()) as restored:
        titles = [
            row[0]
            for row in restored.execute("SELECT title FROM nodes")
        ]
    assert titles == [original["title"]]


def test_restore_replace_failure_preserves_current_database(
    client, tmp_path, monkeypatch
):
    create_node(client, "Before restore")
    source_backup = create_backup(main.db_path(), tmp_path / "sources")
    create_node(client, "Must survive failed restore")

    def fail_replace(source, destination):
        raise OSError("simulated replacement failure")

    monkeypatch.setattr(backup_module.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replacement failure"):
        restore_backup(
            source_backup,
            main.db_path(),
            tmp_path / "pre-restore-backups",
        )

    with sqlite3.connect(main.db_path()) as current:
        titles = {
            row[0] for row in current.execute("SELECT title FROM nodes")
        }
    assert titles == {"Before restore", "Must survive failed restore"}
    pre_restore_backups = list(
        (tmp_path / "pre-restore-backups").glob("disclosure-*.sqlite3")
    )
    assert len(pre_restore_backups) == 1
    verify_backup(pre_restore_backups[0])
