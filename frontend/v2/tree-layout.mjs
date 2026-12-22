// Horizontal (left-to-right) tidy tree layout for the project workspace.
//
// Leaves are stacked top to bottom in tree order; every parent is centred on
// its visible children. A per-depth contour shifts a subtree down whenever a
// parent would overlap the previous block in its column, so blocks of
// different heights never collide. Pure and DOM-free: tested with node --test.

export const NODE_SIZES = {
  project: { w: 252, h: 80 },
  inbox: { w: 252, h: 80 },
  phase: { w: 236, h: 70 },
  milestone: { w: 228, h: 66 },
  task: { w: 228, h: 64 },
  subtask: { w: 212, h: 46 },
};

export const CANONICAL_TYPES = ["project", "phase", "milestone", "task", "subtask"];

/** Map any stored node_type onto one of the five visual types. */
export function visualType(node, depth = 1) {
  const type = String(node?.node_type || "").toLowerCase();
  if (depth === 0) return type === "inbox" ? "inbox" : "project";
  if (CANONICAL_TYPES.includes(type) && type !== "project") return type;
  if (type === "project") return "phase";
  if (["goal", "epic", "stage"].includes(type)) return "phase";
  if (["step", "checklist", "todo-item"].includes(type)) return "subtask";
  return "task";
}

/**
 * @param {object} root  node with `id` and `children`
 * @param {object} options
 *   isCollapsed(id) -> bool, sizeOf(node, depth) -> {w,h}, column (px per depth),
 *   gap (px between blocks in a column), groupGap (extra px between sibling groups)
 */
export function layoutTree(root, options = {}) {
  const isCollapsed = options.isCollapsed || (() => false);
  const sizeOf = options.sizeOf || ((node, depth) => NODE_SIZES[visualType(node, depth)]);
  const column = options.column ?? 300;
  const gap = options.gap ?? 12;
  const groupGap = options.groupGap ?? 10;
  const positions = new Map();
  const edges = [];
  const order = [];
  const contour = []; // lowest occupied y per depth
  if (!root) return { positions, edges, order, width: 0, height: 0 };

  // Iterative DFS keeps very deep trees from overflowing the call stack.
  const stack = [{ node: root, depth: 0, parent: null, phase: 0 }];
  let cursor = 0;
  let previousParent = null;
  while (stack.length) {
    const frame = stack[stack.length - 1];
    const { node, depth } = frame;
    if (frame.phase === 0) {
      frame.phase = 1;
      const size = sizeOf(node, depth);
      frame.size = size;
      order.push(node.id);
      if (frame.parent) edges.push([frame.parent.id, node.id]);
      const children = !isCollapsed(node.id) ? (node.children || []) : [];
      frame.visible = children;
      if (children.length) {
        for (let index = children.length - 1; index >= 0; index -= 1) {
          stack.push({ node: children[index], depth: depth + 1, parent: node, phase: 0 });
        }
        continue;
      }
      // Leaf: next free slot, with a little air between different parents.
      if (previousParent !== null && frame.parent && previousParent !== frame.parent.id) cursor += groupGap;
      previousParent = frame.parent ? frame.parent.id : null;
      let y = Math.max(cursor, (contour[depth] ?? -Infinity) + gap);
      place(node.id, depth, y, size);
      cursor = y + size.h + gap;
      stack.pop();
      continue;
    }
    // Parent after its children: centre on the first and last visible child.
    stack.pop();
    const first = positions.get(frame.visible[0].id);
    const last = positions.get(frame.visible[frame.visible.length - 1].id);
    const centre = (first.y + first.h / 2 + last.y + last.h / 2) / 2;
    let y = centre - frame.size.h / 2;
    const floor = (contour[depth] ?? -Infinity) + gap;
    if (y < floor) {
      const delta = floor - y;
      shiftSubtree(node, delta);
      cursor += delta;
      y = floor;
    }
    place(node.id, depth, y, frame.size);
  }

  function place(id, depth, y, size) {
    positions.set(id, { x: depth * column, y, w: size.w, h: size.h, depth });
    contour[depth] = Math.max(contour[depth] ?? -Infinity, y + size.h);
  }

  function shiftSubtree(node, delta) {
    const pending = [...(isCollapsed(node.id) ? [] : node.children || [])];
    while (pending.length) {
      const current = pending.pop();
      const position = positions.get(current.id);
      if (!position) continue;
      position.y += delta;
      contour[position.depth] = Math.max(contour[position.depth] ?? -Infinity, position.y + position.h);
      if (!isCollapsed(current.id)) pending.push(...(current.children || []));
    }
  }

  let width = 0;
  let height = 0;
  for (const position of positions.values()) {
    width = Math.max(width, position.x + position.w);
    height = Math.max(height, position.y + position.h);
  }
  return { positions, edges, order, width, height };
}

/** Orthogonal connector with rounded corners from parent's right edge to child's left edge. */
export function connectorPath(parent, child, radius = 8) {
  const x1 = parent.x + parent.w;
  const y1 = parent.y + parent.h / 2;
  const x2 = child.x;
  const y2 = child.y + child.h / 2;
  const mid = x1 + Math.max(16, (x2 - x1) / 2);
  if (Math.abs(y2 - y1) < 1) return `M${x1} ${y1}H${x2}`;
  const r = Math.min(radius, Math.abs(y2 - y1) / 2, (x2 - x1) / 4);
  const dir = y2 > y1 ? 1 : -1;
  return `M${x1} ${y1}H${mid - r}Q${mid} ${y1} ${mid} ${y1 + dir * r}V${y2 - dir * r}Q${mid} ${y2} ${mid + r} ${y2}H${x2}`;
}

/** True when two rectangles intersect (used for viewport culling). */
export function intersects(a, b) {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}
