// Manual tree building without AI: turn an indented outline into the same tree shape
// that AI generation produces, so it goes through the same preview and approval.
//
//   Research
//     Read papers !high 3h
//     Collect dataset due 2027-01-15
//   Build
//     Train model
//       Tune learning rate 1.5h
//
// Indentation (spaces, tabs, or "-", "*", "+", "1." bullets) sets the level. Markers on a line:
// !high / !low / p1–p5 (priority), 3h or 1.5h (estimate), and an ISO date (deadline).

const LEVEL_TYPES = {
  1: ["task"],
  2: ["phase", "task"],
  3: ["phase", "task", "subtask"],
};
const DEEP_TYPES = ["phase", "milestone", "task", "subtask"];

/** Node type for a depth, given how many levels the outline uses. */
export function typeForDepth(depth, levels) {
  const types = LEVEL_TYPES[levels] || DEEP_TYPES;
  return types[Math.min(depth, types.length - 1)];
}

/** Read one outline line: title plus the markers it carries. */
export function parseLine(text) {
  let title = text;
  let priority = 3;
  let estimate = null;
  let due = null;
  title = title.replace(/(^|\s)!(high|urgent|important)\b/i, () => { priority = 5; return " "; });
  title = title.replace(/(^|\s)!low\b/i, () => { priority = 1; return " "; });
  title = title.replace(/(^|\s)p([1-5])\b/i, (_, lead, value) => { priority = Number(value); return " "; });
  title = title.replace(/(^|\s)~?(\d+(?:\.\d+)?)\s?(h|hr|hrs|hours?)\b/i, (_, lead, value) => { estimate = Number(value); return " "; });
  title = title.replace(/(^|\s)(?:due\s+)?(\d{4}-\d{2}-\d{2})\b/i, (_, lead, value) => { due = value; return " "; });
  title = title.replace(/\s{2,}/g, " ").trim();
  return { title, priority, estimate_hours: estimate, due_date: due };
}

/**
 * Parse an outline into { nodes, levels, warnings }. Nodes match the generate-tree proposal shape:
 * { ref, title, description, type, priority, estimate_hours, due_date, depends_on, children }.
 */
export function parseOutline(source, { maxNodes = 200 } = {}) {
  const warnings = [];
  const entries = [];
  for (const raw of String(source || "").replace(/\t/g, "    ").split(/\r?\n/)) {
    if (!raw.trim() || /^\s*(#|\/\/)/.test(raw)) continue;
    const match = raw.match(/^(\s*)(?:[-*+•]|\d+[.)])?\s*(.*)$/);
    const indent = match[1].length;
    const fields = parseLine(match[2]);
    if (!fields.title) continue;
    entries.push({ indent, ...fields });
  }
  if (entries.length > maxNodes) {
    warnings.push(`Only the first ${maxNodes} lines were used`);
    entries.length = maxNodes;
  }
  // Map raw indentation to depth: a line is one level deeper than the closest shallower line above it.
  const stack = [];
  const roots = [];
  let counter = 0;
  let levels = 0;
  for (const entry of entries) {
    while (stack.length && stack[stack.length - 1].indent >= entry.indent) stack.pop();
    const depth = stack.length;
    levels = Math.max(levels, depth + 1);
    counter += 1;
    const item = {
      ref: `o${counter}`, title: entry.title.slice(0, 300), description: "", type: "task", depth,
      priority: entry.priority, estimate_hours: entry.estimate_hours, due_date: entry.due_date, depends_on: [], children: [],
    };
    (depth ? stack[stack.length - 1].item.children : roots).push(item);
    stack.push({ indent: entry.indent, item });
  }
  const assign = (items) => {
    for (const item of items) {
      item.type = typeForDepth(item.depth, levels);
      delete item.depth;
      assign(item.children);
    }
  };
  assign(roots);
  return { nodes: roots, levels, warnings };
}

/** Stats in the same shape as the server's generate-tree proposal. */
export function outlineStats(nodes) {
  const byType = {};
  let estimate = 0;
  const stack = [...nodes];
  while (stack.length) {
    const item = stack.pop();
    byType[item.type] = (byType[item.type] || 0) + 1;
    estimate += item.estimate_hours || 0;
    stack.push(...item.children);
  }
  return { by_type: byType, dependencies: 0, estimate_hours: estimate || null };
}
