export function indexHierarchy(root, { maxNodes = 10000, maxDepth = 1000 } = {}) {
  const index = {
    nodes: [],
    nodesById: new Map(),
    parentById: new Map(),
    childrenById: new Map(),
    postorder: [],
  };
  if (!root) return index;

  const stack = [{ node: root, parentId: null, depth: 0 }];
  while (stack.length) {
    const { node, parentId, depth } = stack.pop();
    if (!node || typeof node.id !== "string" || !node.id) {
      throw new Error("The project tree contains a node without a valid ID.");
    }
    if (depth > maxDepth) {
      throw new Error(`The project tree exceeds the supported depth of ${maxDepth}.`);
    }
    if (index.nodesById.has(node.id)) {
      throw new Error(`The project tree contains a duplicate node or cycle at "${node.id}".`);
    }
    if (index.nodes.length >= maxNodes) {
      throw new Error(`The project tree exceeds the supported size of ${maxNodes} nodes.`);
    }
    if ((node.parent_id ?? null) !== parentId) {
      const parentDescription = node.parent_id ? `missing parent "${node.parent_id}"` : "no parent";
      throw new Error(`Node "${node.id}" has an invalid hierarchy reference (${parentDescription}).`);
    }
    if (node.children != null && !Array.isArray(node.children)) {
      throw new Error(`Node "${node.id}" has an invalid children collection.`);
    }

    const children = node.children || [];
    index.nodes.push(node);
    index.nodesById.set(node.id, node);
    index.parentById.set(node.id, parentId);
    index.childrenById.set(node.id, children);
    for (let childIndex = children.length - 1; childIndex >= 0; childIndex -= 1) {
      stack.push({ node: children[childIndex], parentId: node.id, depth: depth + 1 });
    }
  }

  index.postorder = [...index.nodes].reverse();
  return index;
}

export function layoutVerticalTree(root, {
  collapsedIds = new Set(),
  matchesNode = () => true,
  queryActive = false,
  nodeWidth = 240,
  nodeHeight = 142,
  horizontalGap = 54,
  verticalGap = 68,
  margin = 64,
  maxNodes = 10000,
  maxDepth = 1000,
} = {}) {
  const index = indexHierarchy(root, { maxNodes, maxDepth });
  const empty = {
    ...index,
    positions: new Map(),
    width: 0,
    height: 0,
    visibleChildren: new Map(),
    matchesById: new Map(),
  };
  if (!root) return empty;

  const subtreeMatches = new Map();
  for (const node of index.postorder) {
    const matches = Boolean(matchesNode(node))
      || (index.childrenById.get(node.id) || []).some((child) => subtreeMatches.get(child.id));
    subtreeMatches.set(node.id, matches);
  }

  const visibleChildren = new Map();
  const subtreeWidths = new Map();
  for (const node of index.postorder) {
    const children = collapsedIds.has(node.id) && !queryActive
      ? []
      : (index.childrenById.get(node.id) || []).filter((child) => subtreeMatches.get(child.id));
    visibleChildren.set(node.id, children);
    const childrenWidth = children.reduce((total, child) => total + subtreeWidths.get(child.id), 0)
      + Math.max(0, children.length - 1) * horizontalGap;
    subtreeWidths.set(node.id, Math.max(nodeWidth, childrenWidth));
  }

  const rootWidth = subtreeWidths.get(root.id);
  const positions = new Map();
  let maxVisibleDepth = 0;
  const pending = [{ node: root, subtreeX: margin, depth: 0 }];
  while (pending.length) {
    const { node, subtreeX, depth } = pending.pop();
    maxVisibleDepth = Math.max(maxVisibleDepth, depth);
    const subtreeWidth = subtreeWidths.get(node.id);
    const x = subtreeX + (subtreeWidth - nodeWidth) / 2;
    positions.set(node.id, { x, y: margin + depth * (nodeHeight + verticalGap), node, depth });

    const children = visibleChildren.get(node.id) || [];
    const childrenWidth = children.reduce((total, child) => total + subtreeWidths.get(child.id), 0)
      + Math.max(0, children.length - 1) * horizontalGap;
    let childX = subtreeX + (subtreeWidth - childrenWidth) / 2;
    const childPositions = [];
    for (const child of children) {
      childPositions.push({ node: child, subtreeX: childX, depth: depth + 1 });
      childX += subtreeWidths.get(child.id) + horizontalGap;
    }
    for (let childIndex = childPositions.length - 1; childIndex >= 0; childIndex -= 1) {
      pending.push(childPositions[childIndex]);
    }
  }

  return {
    ...index,
    positions,
    visibleChildren,
    matchesById: subtreeMatches,
    width: rootWidth + margin * 2,
    height: (maxVisibleDepth + 1) * nodeHeight + maxVisibleDepth * verticalGap + margin * 2,
  };
}
