import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend import main


@pytest.fixture
def unauthenticated_client(tmp_path, monkeypatch):
    monkeypatch.setenv("GOAL_TRACKER_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("AUTH_PASSWORD_HASH", PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1).hash("test-password"))
    monkeypatch.setenv("SESSION_SECRET", "test-session-secret-with-at-least-32-bytes")
    monkeypatch.setenv("ALLOWED_HOSTS", "testserver")
    # Keep tests deterministic: the background backup scheduler is tested directly.
    monkeypatch.setenv("GOAL_TRACKER_AUTO_BACKUP_HOURS", "0")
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
