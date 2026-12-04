import assert from "node:assert/strict";
import test from "node:test";
import { indexHierarchy, layoutVerticalTree } from "../frontend/progress-map-layout.mjs";

function node(id, parentId = null, children = []) {
  return { id, parent_id: parentId, children };
}

test("lays out a single root and handles an empty tree", () => {
  const root = node("root");
  const layout = layoutVerticalTree(root);
  assert.equal(layout.positions.size, 1);
  assert.equal(layout.positions.get("root").depth, 0);
  assert.equal(layout.positions.get("root").y, 64);
  assert.deepEqual(layoutVerticalTree(null).positions, new Map());
});

test("places root above multiple children and centers it over their span", () => {
  const root = node("root", null, [node("a", "root"), node("b", "root"), node("c", "root")]);
  const layout = layoutVerticalTree(root);
  const parent = layout.positions.get("root");
  const children = root.children.map((child) => layout.positions.get(child.id));
  assert.ok(children.every((child) => child.y > parent.y));
  assert.ok(children[0].x < children[1].x && children[1].x < children[2].x);
  assert.equal(
    parent.x + 120,
    (children[0].x + children[2].x + 240) / 2,
  );
});

test("supports deeply nested trees without recursive traversal", () => {
  const root = node("0");
  let parent = root;
  for (let depth = 1; depth <= 500; depth += 1) {
    const child = node(String(depth), parent.id);
    parent.children.push(child);
    parent = child;
  }
  const layout = layoutVerticalTree(root);
  assert.equal(layout.positions.size, 501);
  assert.equal(layout.positions.get("500").depth, 500);
  assert.ok(layout.positions.get("500").y > layout.positions.get("499").y);
});

test("allocates disjoint subtree widths for uneven branches", () => {
  const root = node("root", null, [
    node("large", "root", [
      node("large-a", "large", [node("large-a1", "large-a"), node("large-a2", "large-a")]),
      node("large-b", "large"),
      node("large-c", "large"),
    ]),
    node("small", "root"),
  ]);
  const layout = layoutVerticalTree(root);
  const large = layout.positions.get("large");
  const small = layout.positions.get("small");
  const largeLeaves = ["large-a1", "large-a2", "large-b", "large-c"].map((id) => layout.positions.get(id));
  assert.ok(largeLeaves.every((leaf) => leaf.x + 240 <= small.x || small.x + 240 <= leaf.x));
  const leftmost = Math.min(...largeLeaves.map((leaf) => leaf.x));
  const rightmost = Math.max(...largeLeaves.map((leaf) => leaf.x));
  assert.equal(large.x + 120, (leftmost + rightmost + 240) / 2);
});

test("places a large sibling set without node overlap", () => {
  const root = node("root", null, Array.from({ length: 250 }, (_, index) => node(`child-${index}`, "root")));
  const layout = layoutVerticalTree(root);
  const children = root.children.map((child) => layout.positions.get(child.id));
  assert.equal(layout.positions.size, 251);
  for (let index = 1; index < children.length; index += 1) {
    assert.ok(children[index].x >= children[index - 1].x + 240 + 54);
  }
});

test("keeps wide trees larger than a mobile viewport for horizontal panning", () => {
  const root = node("root", null, Array.from({ length: 8 }, (_, index) => node(`mobile-${index}`, "root")));
  const layout = layoutVerticalTree(root);
  assert.ok(layout.width > 390);
  assert.equal(layout.positions.get("mobile-0").x, 64);
  assert.equal(layout.positions.get("mobile-7").x + 240 - layout.positions.get("mobile-0").x, 8 * 240 + 7 * 54);
});

test("collapse hides descendants, while search reveals matching branches", () => {
  const root = node("root", null, [
    node("left", "root", [node("left-child", "left")]),
    node("right", "root", [node("match", "right")]),
  ]);
  const collapsed = layoutVerticalTree(root, { collapsedIds: new Set(["left"]) });
  assert.equal(collapsed.positions.has("left-child"), false);
  const searched = layoutVerticalTree(root, {
    collapsedIds: new Set(["right"]),
    matchesNode: (item) => item.id === "match",
    queryActive: true,
  });
  assert.equal(searched.positions.has("match"), true);
  assert.equal(searched.positions.has("left-child"), false);
});

test("rejects missing parent references, duplicate IDs, and cycles", () => {
  assert.throws(() => indexHierarchy(node("orphan", "missing")), /invalid hierarchy reference/);
  assert.throws(
    () => layoutVerticalTree(node("root", null, [node("duplicate", "root"), node("duplicate", "root")])),
    /duplicate node or cycle/,
  );
  const cyclic = node("root");
  cyclic.children.push(cyclic);
  assert.throws(() => indexHierarchy(cyclic), /duplicate node or cycle/);
});

test("bounds excessive depth and node counts", () => {
  const root = node("root", null, [node("child", "root")]);
  assert.throws(() => indexHierarchy(root, { maxDepth: 0 }), /supported depth/);
  assert.throws(() => indexHierarchy(root, { maxNodes: 1 }), /supported size/);
});

test("keeps hierarchy children separate from unrelated dependency data", () => {
  const root = node("root", null, [node("child", "root")]);
  root.dependencies = [{ source_id: "root", target_id: "child", kind: "depends_on" }];
  const layout = layoutVerticalTree(root);
  assert.deepEqual([...layout.visibleChildren.get("root")].map((item) => item.id), ["child"]);
  assert.equal(layout.positions.size, 2);
});
