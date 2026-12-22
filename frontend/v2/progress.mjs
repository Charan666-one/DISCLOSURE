// Client-side progress, identical to backend/tree.py, so optimistic updates
// show correct numbers instantly. The server stays the source of truth.
//
// "leaves" (default, "work items"): every leaf block is one unit of work; a
// branch is done-leaves / all-leaves, so nested work is counted once. A
// completed block counts all of its leaves as done. Manual % only on leaves.
// "equal": average of children. "weighted": children weighted by priority.
// Cancelled blocks are ignored everywhere.

export function computeProgress(roots, mode = "leaves") {
  const progress = new Map();
  const leaves = new Map();
  const workItems = new Map(); // id -> [done, total]
  for (const root of roots) {
    const stack = [{ node: root, visited: false }];
    while (stack.length) {
      const frame = stack[stack.length - 1];
      const node = frame.node;
      const counted = (node.children || []).filter((child) => child.status !== "cancelled");
      if (!frame.visited) {
        frame.visited = true;
        for (const child of node.children || []) stack.push({ node: child, visited: false });
        continue;
      }
      stack.pop();
      const completed = node.status === "completed";
      // Work items: done/total leaves (a completed branch counts all leaves done).
      if (!counted.length) {
        workItems.set(node.id, [completed ? 1 : 0, 1]);
      } else {
        let done = 0;
        let total = 0;
        for (const child of counted) {
          const [childDone, childTotal] = workItems.get(child.id);
          done += childDone;
          total += childTotal;
        }
        workItems.set(node.id, [completed ? total : done, total]);
      }
      const override = node.progress_override;
      if (mode === "leaves") {
        if (!counted.length) {
          leaves.set(node.id, 1);
          progress.set(node.id, completed ? 100 : override ?? 0);
          continue;
        }
        const weights = counted.map((child) => leaves.get(child.id));
        const total = weights.reduce((sum, value) => sum + value, 0);
        leaves.set(node.id, total);
        if (completed) {
          progress.set(node.id, 100);
          continue;
        }
        const sum = counted.reduce((acc, child, index) => acc + progress.get(child.id) * weights[index], 0);
        progress.set(node.id, round(sum / total));
        continue;
      }
      if (override !== null && override !== undefined) {
        progress.set(node.id, Number(override));
        continue;
      }
      if (completed || !counted.length) {
        progress.set(node.id, completed ? 100 : 0);
        continue;
      }
      if (mode === "weighted") {
        const weights = counted.map((child) => Math.max(1, child.priority || 1));
        const total = weights.reduce((sum, value) => sum + value, 0);
        progress.set(node.id, round(counted.reduce((acc, child, index) => acc + progress.get(child.id) * weights[index], 0) / total));
      } else {
        progress.set(node.id, round(counted.reduce((acc, child) => acc + progress.get(child.id), 0) / counted.length));
      }
    }
  }
  return { progress, workItems };
}

function round(value) {
  return Math.round(value * 100) / 100;
}
