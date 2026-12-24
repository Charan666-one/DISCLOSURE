// Vertical (top-down) tree layout for the project workspace.
//
// The root sits on top and its branches spread left to right below it. Each
// branch hangs in one indented column under its head, on a rail, so a project
// grows down the page instead of thousands of pixels sideways. Every branch owns
// its own strip, so blocks never overlap. Pure and DOM-free: tested with node --test.

export const NODE_SIZES = {
  project: { w: 272, h: 88 },
  inbox: { w: 272, h: 88 },
  phase: { w: 236, h: 80 },
  milestone: { w: 224, h: 78 },
  task: { w: 224, h: 78 },
  subtask: { w: 212, h: 46 },
};
const LEAF_HEIGHT = 60; // no progress bar row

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

export function nodeSize(node, depth) {
  const type = visualType(node, depth);
  const size = NODE_SIZES[type];
  return !node.children?.length && ["phase", "milestone", "task"].includes(type) ? { w: size.w, h: LEAF_HEIGHT } : size;
}

/**
 * @param {object} root  node with `id` and `children`
 * @param {object} options
 *   isCollapsed(id) -> bool, sizeOf(node, depth) -> {w,h}, branchGap (px between branches),
 *   rowGap (px between levels), gap (px between blocks in a column), indent (px per level in a column)
 *
 * Each position is { x, y, w, h, depth, column } and, for a block in a column, `rail`: the x of the
 * vertical line it hangs from. `column` names the column a block belongs to.
 */
export function layoutTree(root, options = {}) {
  const isCollapsed = options.isCollapsed || (() => false);
  const sizeOf = options.sizeOf || nodeSize;
  const branchGap = options.branchGap ?? 32;
  const rowGap = options.rowGap ?? 56;
  const gap = options.gap ?? 12;
  const indent = options.indent ?? 28;
  const positions = new Map();
  const edges = [];
  const order = [];
  if (!root) return { positions, edges, order, width: 0, height: 0 };

  // Pre-order with explicit stacks: very deep trees must not overflow the call stack.
  const frames = [];
  const pending = [{ node: root, depth: 0, parent: null }];
  while (pending.length) {
    const frame = pending.pop();
    frame.size = sizeOf(frame.node, frame.depth);
    frame.kids = [];
    frames.push(frame);
    order.push(frame.node.id);
    if (frame.parent) { edges.push([frame.parent.node.id, frame.node.id]); frame.parent.kids.push(frame); }
    if (isCollapsed(frame.node.id)) continue;
    const children = frame.node.children || [];
    for (let index = children.length - 1; index >= 0; index -= 1) pending.push({ node: children[index], depth: frame.depth + 1, parent: frame });
  }

  const [top] = frames;
  // Judged on the whole project, not the visible part: collapsing something must not rearrange the rest.
  top.hangs = !(root.children || []).some((child) => child.children?.length);
  const place = (frame, x, y, column) => {
    const position = { x, y, w: frame.size.w, h: frame.size.h, depth: frame.depth, column };
    if (frame.parent?.hangs || frame.shared) position.rail = x - indent + RAIL;
    if (frame.hangs && frame.node.children?.length) position.stem = x + RAIL;
    positions.set(frame.node.id, position);
  };
  // One column: blocks in reading order, indented by depth.
  let width = 0;
  let height = 0;
  const hang = (list, left, y, column, baseDepth) => {
    let right = left;
    for (const frame of list) {
      const x = left + (frame.depth - baseDepth) * indent;
      frame.hangs = true;
      place(frame, x, y, column);
      right = Math.max(right, x + frame.size.w);
      height = Math.max(height, y + frame.size.h);
      y += frame.size.h + gap + (frame.kids.length ? 6 : 0); // room for the collapse handle
    }
    width = Math.max(width, right);
    return right;
  };

  if (top.hangs) {
    hang(frames, 0, 0, root.id, 0);
    return { positions, edges, order, width, height, rowGap };
  }

  const strips = branchStrips(frames);
  const y = top.size.h + rowGap;
  let left = 0;
  const centres = [];
  for (const { frames: list, shared } of strips) {
    const [head] = list;
    if (shared) for (const frame of list) frame.shared = true;
    const right = hang(list, left + (shared ? indent : 0), y, head.node.id, 1);
    centres.push(shared ? left + RAIL : left + head.size.w / 2);
    left = right + branchGap;
  }
  // The root is centred over its branches; a narrow tree moves over to make room for it.
  let x = centres.length ? (centres[0] + centres[centres.length - 1] - top.size.w) / 2 : 0;
  if (x < 0) {
    for (const position of positions.values()) {
      position.x -= x;
      if (position.rail !== undefined) position.rail -= x;
      if (position.stem !== undefined) position.stem -= x;
    }
    width -= x;
    x = 0;
  }
  place(top, x, 0, root.id);
  width = Math.max(width, x + top.size.w);
  height = Math.max(height, top.size.h);
  return { positions, edges, order, width, height, rowGap };
}

const RAIL = 12; // distance of a column's rail from its left edge

/** Side-by-side strips under the root; neighbouring childless blocks share one column. */
function branchStrips(frames) {
  const result = [];
  let loose = null;
  for (let index = 1; index < frames.length; index += 1) {
    const frame = frames[index];
    if (frame.depth > 1) { result[result.length - 1].frames.push(frame); continue; }
    if (frame.node.children?.length) {
      loose = null;
      result.push({ frames: [frame], shared: false });
    } else if (loose) {
      loose.frames.push(frame);
      loose.shared = true;
    } else {
      loose = { frames: [frame], shared: false };
      result.push(loose);
    }
  }
  return result;
}

/** Orthogonal connector with rounded corners: down from the parent, then into the child's top or, in a column, its left side. */
export function connectorPath(parent, child, { radius = 10, rowGap = 56 } = {}) {
  const bottom = parent.y + parent.h;
  if (child.rail !== undefined) {
    const y = child.y + child.h / 2;
    const r = Math.min(radius, child.x - child.rail);
    const turn = `V${y - r}Q${child.rail} ${y} ${child.rail + r} ${y}H${child.x}`;
    if (parent.stem === child.rail) return `M${child.rail} ${bottom}${turn}`;
    // A column of its own under a spreading parent: across first, then down the rail.
    return `${elbow(parent.x + parent.w / 2, bottom, child.rail, bottom + rowGap / 2, radius)}${turn}`;
  }
  const x = child.x + child.w / 2;
  return `${elbow(parent.x + parent.w / 2, bottom, x, child.y - rowGap / 2, radius)}V${child.y}`;
}

function elbow(x1, y1, x2, bus, radius) {
  const distance = Math.abs(x2 - x1);
  if (distance < 1) return `M${x1} ${y1}`;
  const r = Math.min(radius, distance / 2);
  const dir = x2 > x1 ? 1 : -1;
  return `M${x1} ${y1}V${bus - r}Q${x1} ${bus} ${x1 + dir * r} ${bus}H${x2 - dir * r}Q${x2} ${bus} ${x2} ${bus + r}`;
}

/** The block an arrow key leads to, by what is on screen: along a column, along a row, or to the parent. */
export function neighbour(layout, id, key) {
  const { positions, order, edges } = layout;
  const from = positions.get(id);
  if (!from) return null;
  const index = order.indexOf(id);
  const parent = edges.find(([, child]) => child === id)?.[0] ?? null;
  if (key === "ArrowDown") {
    const next = order[index + 1];
    if (next && (positions.get(next).column === from.column || positions.get(next).depth > from.depth)) return next;
    return null;
  }
  if (key === "ArrowUp") {
    const previous = order[index - 1];
    return from.rail !== undefined && previous && positions.get(previous).column === from.column ? previous : parent;
  }
  // Sideways: the closest block in another column, preferring the same height.
  const side = key === "ArrowRight" ? 1 : -1;
  let best = null;
  let bestScore = Infinity;
  for (const [other, p] of positions) {
    if (p.column === from.column) continue;
    const dx = side * (p.x + p.w / 2 - from.x - from.w / 2);
    if (dx < 20) continue;
    const score = dx + 3 * Math.abs(p.y + p.h / 2 - from.y - from.h / 2);
    if (score < bestScore) { best = other; bestScore = score; }
  }
  return best;
}

/** True when two rectangles intersect (used for viewport culling). */
export function intersects(a, b) {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}
