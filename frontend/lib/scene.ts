/**
 * Composite scene model: files by default, symbols on demand.
 *
 * The old view rendered every symbol at once, which on a 392-symbol repo is a
 * tangle nobody can read. Here the default unit is the *file* — a repo becomes
 * a few dozen nodes wired by imports — and drilling into one file swaps it for
 * its symbols while everything else stays collapsed.
 */

import { GraphDocument, GraphNode } from "./api";

export type Level = "file" | "symbol";

export interface CompositeNode {
  id: string;
  label: string;
  level: Level;
  /** Owning file — equals `id` for file nodes. */
  fileId: string;
  kind: string;
  centrality: number;
  in_degree: number;
  out_degree: number;
  pagerank: number;
  file?: string;
  start_line?: number;
  end_line?: number;
  language?: string;
  external?: boolean;
  /** How many symbols a collapsed file contains. */
  symbolCount?: number;
  /** Set when the node has a single connection — used to pull it in close. */
  loose?: boolean;
  fy?: number;
  x?: number;
  y?: number;
  z?: number;
}

export interface CompositeLink {
  source: string | CompositeNode;
  target: string | CompositeNode;
  kind: "calls" | "imports";
  confidence: "high" | "medium" | "low";
  weight: number;
  callSites: number;
  /** True when the edge stands in for several collapsed relationships. */
  aggregated?: boolean;
}

export interface CompositeScene {
  nodes: CompositeNode[];
  links: CompositeLink[];
  hiddenCount: number;
}

export const ELEVATION = 260;

export function endId(end: string | CompositeNode): string {
  return typeof end === "string" ? end : end.id;
}

export function fileOf(nodeId: string): string {
  const marker = nodeId.indexOf("::");
  return marker === -1 ? nodeId : nodeId.slice(0, marker);
}

function toCompositeFile(node: GraphNode, symbolCount: number): CompositeNode {
  const n = node as GraphNode & {
    centrality?: number;
    in_degree?: number;
    out_degree?: number;
    pagerank?: number;
  };
  return {
    id: node.id,
    label: node.label.split("/").pop() ?? node.label,
    level: "file",
    fileId: node.id,
    kind: node.node_kind === "module" ? "module" : "file",
    centrality: n.centrality ?? 0,
    in_degree: n.in_degree ?? 0,
    out_degree: n.out_degree ?? 0,
    pagerank: n.pagerank ?? 0,
    file: node.id,
    language: node.language,
    external: node.node_kind === "module",
    symbolCount,
  };
}

function toCompositeSymbol(node: GraphNode): CompositeNode {
  const n = node as GraphNode & {
    centrality?: number;
    in_degree?: number;
    out_degree?: number;
    pagerank?: number;
  };
  return {
    id: node.id,
    label: node.label,
    level: "symbol",
    fileId: fileOf(node.id),
    kind: node.kind ?? "function",
    centrality: n.centrality ?? 0,
    in_degree: n.in_degree ?? 0,
    out_degree: n.out_degree ?? 0,
    pagerank: n.pagerank ?? 0,
    file: node.file,
    start_line: node.start_line,
    end_line: node.end_line,
  };
}

export interface BuildOptions {
  imports: GraphDocument | null;
  calls: GraphDocument | null;
  expanded: Set<string>;
  showOrphans: boolean;
  /** Edge confidences to keep; empty means keep all. */
  confidenceFilter: Set<string>;
}

/**
 * Compose the scene.
 *
 * File→file import edges carry the collapsed view. Expanding a file swaps its
 * node for its symbols; call edges that cross into a still-collapsed file are
 * aggregated onto that file's node, so drilling in never explodes the rest of
 * the graph.
 */
export function buildCompositeScene({
  imports,
  calls,
  expanded,
  showOrphans,
  confidenceFilter,
}: BuildOptions): CompositeScene {
  if (!imports || !calls) return { nodes: [], links: [], hiddenCount: 0 };

  const symbolsByFile = new Map<string, GraphNode[]>();
  for (const node of calls.nodes) {
    if (node.node_kind !== "symbol") continue;
    const file = fileOf(node.id);
    if (!symbolsByFile.has(file)) symbolsByFile.set(file, []);
    symbolsByFile.get(file)!.push(node);
  }

  // Every file that participates in the graph at all.
  const fileNodes = new Map<string, GraphNode>();
  for (const node of imports.nodes) {
    if (node.node_kind === "file" || node.node_kind === "module") {
      fileNodes.set(node.id, node);
    }
  }
  for (const file of symbolsByFile.keys()) {
    if (!fileNodes.has(file)) {
      fileNodes.set(file, {
        id: file,
        node_kind: "file",
        label: file,
      } as GraphNode);
    }
  }

  const nodes: CompositeNode[] = [];
  const emitted = new Set<string>();

  for (const [fileId, fileNode] of fileNodes) {
    const symbols = symbolsByFile.get(fileId) ?? [];
    if (expanded.has(fileId) && symbols.length > 0) {
      for (const symbol of symbols) {
        nodes.push(toCompositeSymbol(symbol));
        emitted.add(symbol.id);
      }
    } else {
      nodes.push(toCompositeFile(fileNode, symbols.length));
      emitted.add(fileId);
    }
  }

  /** Where a graph id lands in the current scene: itself, or its file. */
  const project = (id: string): string | null => {
    if (emitted.has(id)) return id;
    const file = fileOf(id);
    return emitted.has(file) ? file : null;
  };

  const keepConfidence = (c: string) =>
    confidenceFilter.size === 0 || confidenceFilter.has(c);

  const merged = new Map<string, CompositeLink>();
  const addLink = (
    rawSource: string,
    rawTarget: string,
    kind: "calls" | "imports",
    confidence: string,
    weight: number,
    callSites: number
  ) => {
    if (!keepConfidence(confidence)) return;
    const source = project(rawSource);
    const target = project(rawTarget);
    if (!source || !target || source === target) return;

    const key = `${source}|${target}|${kind}`;
    const existing = merged.get(key);
    if (existing) {
      existing.weight += weight;
      existing.callSites += callSites;
      existing.aggregated = true;
      // Keep the weakest confidence so an aggregate is never over-stated.
      if (confidence === "low") existing.confidence = "low";
      else if (confidence === "medium" && existing.confidence === "high") {
        existing.confidence = "medium";
      }
      return;
    }
    merged.set(key, {
      source,
      target,
      kind,
      confidence: confidence as CompositeLink["confidence"],
      weight,
      callSites,
      aggregated: rawSource !== source || rawTarget !== target,
    });
  };

  for (const edge of imports.edges) {
    addLink(edge.source, edge.target, "imports", edge.confidence ?? "high", edge.weight ?? 1, 1);
  }
  // Call edges only matter once something is expanded; otherwise they collapse
  // onto the same file pairs the import edges already describe.
  if (expanded.size > 0) {
    for (const edge of calls.edges) {
      const source = project(edge.source);
      const target = project(edge.target);
      if (!source || !target) continue;
      // Skip file→file call aggregates: they duplicate the import layer.
      const touchesExpanded =
        expanded.has(fileOf(edge.source)) || expanded.has(fileOf(edge.target));
      if (!touchesExpanded) continue;
      addLink(
        edge.source,
        edge.target,
        "calls",
        edge.confidence ?? "high",
        edge.weight ?? 1,
        edge.call_sites?.length ?? edge.weight ?? 1
      );
    }
  }

  let links = [...merged.values()];

  // --- degree, orphan pruning, elevation ---
  const degree = new Map<string, number>();
  for (const link of links) {
    degree.set(endId(link.source), (degree.get(endId(link.source)) ?? 0) + 1);
    degree.set(endId(link.target), (degree.get(endId(link.target)) ?? 0) + 1);
  }

  let visible = nodes;
  let hiddenCount = 0;
  if (!showOrphans) {
    // Isolated and singly-connected nodes are the wisps drifting in empty
    // space. Symbols of a file the user explicitly expanded always stay.
    const keep = (n: CompositeNode) =>
      (degree.get(n.id) ?? 0) > 1 || (n.level === "symbol" && expanded.has(n.fileId));
    visible = nodes.filter(keep);
    hiddenCount = nodes.length - visible.length;
    const visibleIds = new Set(visible.map((n) => n.id));
    links = links.filter(
      (l) => visibleIds.has(endId(l.source)) && visibleIds.has(endId(l.target))
    );
  }

  for (const node of visible) {
    node.loose = (degree.get(node.id) ?? 0) <= 1;
    node.fy = (node.centrality - 0.5) * ELEVATION;
  }

  return { nodes: visible, links, hiddenCount };
}

export interface Adjacency {
  neighbors: Map<string, Set<string>>;
}

export function buildAdjacency(scene: CompositeScene): Adjacency {
  const neighbors = new Map<string, Set<string>>();
  const add = (a: string, b: string) => {
    if (!neighbors.has(a)) neighbors.set(a, new Set());
    neighbors.get(a)!.add(b);
  };
  for (const link of scene.links) {
    add(endId(link.source), endId(link.target));
    add(endId(link.target), endId(link.source));
  }
  return { neighbors };
}

export function shortestPath(
  adjacency: Adjacency,
  from: string,
  to: string
): string[] | null {
  if (from === to) return [from];
  const previous = new Map<string, string>();
  const seen = new Set([from]);
  const queue = [from];
  while (queue.length) {
    const current = queue.shift()!;
    for (const next of adjacency.neighbors.get(current) ?? []) {
      if (seen.has(next)) continue;
      seen.add(next);
      previous.set(next, current);
      if (next === to) {
        const path = [to];
        let step = to;
        while (previous.has(step)) {
          step = previous.get(step)!;
          path.unshift(step);
        }
        return path;
      }
      queue.push(next);
    }
  }
  return null;
}

export const KIND_COLOR: Record<string, string> = {
  function: "#34e08a",
  method: "#5ec8ff",
  class: "#e879f9",
  file: "#8fb8ff",
  module: "#fbbf24",
};

export function nodeColor(node: CompositeNode): string {
  return KIND_COLOR[node.kind] ?? KIND_COLOR.function;
}

export function nodeRadius(node: CompositeNode): number {
  // File nodes read as containers, so they start larger than symbols.
  const base = node.level === "file" ? 3.6 : 2.2;
  return base + node.centrality * (node.level === "file" ? 6.5 : 4.6);
}
