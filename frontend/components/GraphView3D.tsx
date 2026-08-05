"use client";

import { forwardRef, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import * as THREE from "three";
import { GraphDocument, api } from "@/lib/api";
import {
  Adjacency,
  CompositeLink,
  CompositeNode,
  CompositeScene,
  buildAdjacency,
  buildCompositeScene,
  endId,
  nodeColor,
  nodeRadius,
  shortestPath,
} from "@/lib/scene";

// react-force-graph touches `window` at module scope, so it can only load in
// the browser. next/dynamic does not forward refs, so the imperative handle
// (cameraPosition, camera, controls) is re-attached explicitly.
const ForceGraph3D = dynamic(
  async () => {
    const mod = await import("react-force-graph-3d");
    const Inner = mod.default as any;
    const Forwarded = forwardRef<any, any>((props, ref) => <Inner ref={ref} {...props} />);
    Forwarded.displayName = "ForceGraph3DForwarded";
    return Forwarded;
  },
  { ssr: false, loading: () => null }
);

export interface GraphHandle {
  focusNodes: (ids: string[]) => void;
}

interface Props {
  repoId: number;
  highlighted: Set<string>;
  onExplain: (node: CompositeNode) => void;
  onReady?: (handle: GraphHandle) => void;
}

const CONFIDENCES = ["high", "medium", "low"] as const;

export function GraphView3D({ repoId, highlighted, onExplain, onReady }: Props) {
  const graphRef = useRef<any>(null);
  const wrapRef = useRef<HTMLDivElement>(null);
  const didAutoFit = useRef(false);

  const [imports, setImports] = useState<GraphDocument | null>(null);
  const [calls, setCalls] = useState<GraphDocument | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [size, setSize] = useState({ width: 800, height: 600 });

  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [showOrphans, setShowOrphans] = useState(false);
  const [confidenceFilter, setConfidenceFilter] = useState<Set<string>>(new Set());

  const [hoverNode, setHoverNode] = useState<CompositeNode | null>(null);
  const [hoverLink, setHoverLink] = useState<CompositeLink | null>(null);
  const [pointer, setPointer] = useState({ x: 0, y: 0 });
  const [pinned, setPinned] = useState<CompositeNode | null>(null);
  const [selected, setSelected] = useState<CompositeNode | null>(null);
  const [isolate, setIsolate] = useState(false);
  const [pathEnds, setPathEnds] = useState<string[]>([]);
  const [pathNodes, setPathNodes] = useState<string[]>([]);
  const [query, setQuery] = useState("");
  const [showLegend, setShowLegend] = useState(true);
  const searchRef = useRef<HTMLInputElement>(null);
  const hoverTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // --- data ---------------------------------------------------------------
  useEffect(() => {
    setLoading(true);
    setError(null);
    setExpanded(new Set());
    setSelected(null);
    setPinned(null);
    didAutoFit.current = false;
    Promise.all([api.graph(repoId, "imports", false), api.graph(repoId, "calls", false)])
      .then(([i, c]) => {
        setImports(i);
        setCalls(c);
      })
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
  }, [repoId]);

  const scene = useMemo<CompositeScene>(
    () => buildCompositeScene({ imports, calls, expanded, showOrphans, confidenceFilter }),
    [imports, calls, expanded, showOrphans, confidenceFilter]
  );
  const adjacency = useMemo<Adjacency>(() => buildAdjacency(scene), [scene]);

  const sceneRef = useRef<CompositeScene>({ nodes: [], links: [], hiddenCount: 0 });
  useEffect(() => {
    sceneRef.current = scene;
  }, [scene]);

  const rendered = useMemo<CompositeScene>(() => {
    if (!isolate || !selected) return scene;
    const keep = new Set([selected.id, ...(adjacency.neighbors.get(selected.id) ?? [])]);
    return {
      nodes: scene.nodes.filter((n) => keep.has(n.id)),
      links: scene.links.filter((l) => keep.has(endId(l.source)) && keep.has(endId(l.target))),
      hiddenCount: scene.hiddenCount,
    };
  }, [scene, isolate, selected, adjacency]);

  // --- sizing -------------------------------------------------------------
  useEffect(() => {
    if (!wrapRef.current) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize({ width, height });
    });
    observer.observe(wrapRef.current);
    return () => observer.disconnect();
  }, []);

  // --- camera -------------------------------------------------------------
  const resetView = useCallback(() => graphRef.current?.zoomToFit(900, 110), []);

  const focusNodes = useCallback((ids: string[]) => {
    const graph = graphRef.current;
    if (!graph || ids.length === 0) return;
    const wanted = new Set(ids);
    const nodes = sceneRef.current.nodes.filter((n) => wanted.has(n.id) && n.x !== undefined);
    if (nodes.length === 0) return;
    const centre = nodes.reduce(
      (acc, n) => ({
        x: acc.x + (n.x ?? 0) / nodes.length,
        y: acc.y + (n.y ?? 0) / nodes.length,
        z: acc.z + (n.z ?? 0) / nodes.length,
      }),
      { x: 0, y: 0, z: 0 }
    );
    const distances = nodes
      .map((n) => Math.hypot((n.x ?? 0) - centre.x, (n.y ?? 0) - centre.y, (n.z ?? 0) - centre.z))
      .sort((a, b) => a - b);
    const spread = Math.max(70, distances[Math.floor(distances.length * 0.75)] ?? 70);
    const distance = Math.max(130, spread * 1.9 + 90);
    graph.cameraPosition(
      { x: centre.x, y: centre.y + distance * 0.4, z: centre.z + distance },
      centre,
      1500
    );
  }, []);

  const focusNode = useCallback((id: string) => {
    const graph = graphRef.current;
    const node = sceneRef.current.nodes.find((n) => n.id === id);
    if (!graph || !node || node.x === undefined) return;
    const camera = graph.camera?.();
    // Approach along the current view direction, so the camera eases inward
    // instead of swinging to a fixed side of the graph.
    const from = camera
      ? new THREE.Vector3(camera.position.x, camera.position.y, camera.position.z)
      : new THREE.Vector3(0, 0, 300);
    const to = new THREE.Vector3(node.x!, node.y!, node.z ?? 0);
    const direction = from.clone().sub(to);
    if (direction.lengthSq() < 1) direction.set(0, 0.3, 1);
    direction.normalize().multiplyScalar(100);
    const target = to.clone().add(direction);
    graph.cameraPosition({ x: target.x, y: target.y + 16, z: target.z }, to, 1200);
  }, []);

  useEffect(() => {
    onReady?.({ focusNodes });
  }, [onReady, focusNodes]);

  useEffect(() => {
    if (highlighted.size === 0) return;
    const timer = setTimeout(() => focusNodes([...highlighted]), 500);
    return () => clearTimeout(timer);
  }, [highlighted, focusNodes]);

  // --- controls -----------------------------------------------------------
  useEffect(() => {
    const controls = graphRef.current?.controls?.();
    if (!controls) return;
    // Damping is what makes rotate and dolly decelerate instead of stopping
    // dead — the difference between "snappy" and "smooth".
    controls.enableDamping = true;
    controls.dampingFactor = 0.075;
    controls.rotateSpeed = 0.8;
    controls.zoomSpeed = 0.6;
    controls.panSpeed = 0.75;
    controls.screenSpacePanning = true;
  }, [imports, calls, size]);

  // Pull singly-connected nodes tight against their one relationship rather
  // than letting repulsion fling them to the rim as scattered wisps.
  useEffect(() => {
    const graph = graphRef.current;
    if (!graph?.d3Force) return;
    const link = graph.d3Force("link");
    if (link?.distance) {
      link.distance((l: any) => {
        const s = typeof l.source === "object" ? l.source : null;
        const t = typeof l.target === "object" ? l.target : null;
        return s?.loose || t?.loose ? 28 : 105;
      });
    }
    const charge = graph.d3Force("charge");
    if (charge?.strength) charge.strength(-190);
  }, [rendered]);

  // --- zoom-driven progressive disclosure ---------------------------------
  const [cameraDistance, setCameraDistance] = useState(600);
  useEffect(() => {
    let frame = 0;
    let last = 0;
    const tick = (time: number) => {
      frame = requestAnimationFrame(tick);
      if (time - last < 120) return;
      last = time;
      const camera = graphRef.current?.camera?.();
      if (camera) {
        const d = Math.hypot(camera.position.x, camera.position.y, camera.position.z);
        setCameraDistance((prev) => (Math.abs(prev - d) > 4 ? d : prev));
      }
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, []);

  /** 0 → far (file names only), 1 → close (symbol labels legible). */
  const detail = useMemo(() => {
    const far = 620;
    const near = 190;
    return Math.min(1, Math.max(0, (far - cameraDistance) / (far - near)));
  }, [cameraDistance]);

  // --- highlight sets -----------------------------------------------------
  const focusSet = useMemo(() => {
    if (pathNodes.length) return new Set(pathNodes);
    if (selected) return new Set([selected.id, ...(adjacency.neighbors.get(selected.id) ?? [])]);
    if (highlighted.size) return highlighted;
    return null;
  }, [pathNodes, selected, adjacency, highlighted]);

  const pathLinkKeys = useMemo(() => {
    const keys = new Set<string>();
    for (let i = 0; i < pathNodes.length - 1; i++) {
      keys.add(`${pathNodes[i]}|${pathNodes[i + 1]}`);
      keys.add(`${pathNodes[i + 1]}|${pathNodes[i]}`);
    }
    return keys;
  }, [pathNodes]);

  // --- three.js objects ---------------------------------------------------
  const materials = useRef(new Map<string, THREE.MeshLambertMaterial>());
  const labels = useRef(new Map<string, THREE.Sprite>());

  const makeLabel = useCallback((text: string, color: string) => {
    const canvas = document.createElement("canvas");
    const measure = canvas.getContext("2d")!;
    const font = "600 34px ui-monospace, SFMono-Regular, Menlo, monospace";
    measure.font = font;
    const width = Math.ceil(measure.measureText(text).width) + 24;
    canvas.width = width;
    canvas.height = 48;
    const ctx = canvas.getContext("2d")!;
    ctx.font = font;
    ctx.fillStyle = color;
    ctx.textBaseline = "middle";
    ctx.fillText(text, 12, 26);
    const texture = new THREE.CanvasTexture(canvas);
    texture.minFilter = THREE.LinearFilter;
    const sprite = new THREE.Sprite(
      new THREE.SpriteMaterial({ map: texture, transparent: true, depthWrite: false, opacity: 0 })
    );
    sprite.scale.set(width / 3.6, 48 / 3.6, 1);
    return sprite;
  }, []);

  const nodeThreeObject = useCallback(
    (raw: any) => {
      const node = raw as CompositeNode;
      const active = focusSet ? focusSet.has(node.id) : true;
      const isSelected = selected?.id === node.id;
      const cited = highlighted.has(node.id);
      const group = new THREE.Group();
      const color = new THREE.Color(nodeColor(node));
      const radius = nodeRadius(node) * (isSelected ? 1.45 : cited ? 1.22 : 1);

      const material = new THREE.MeshLambertMaterial({
        color,
        emissive: color,
        emissiveIntensity: active ? 0.32 + node.centrality * 0.8 : 0.04,
        transparent: true,
        opacity: active ? 1 : 0.1,
      });
      materials.current.set(node.id, material);
      group.add(new THREE.Mesh(new THREE.SphereGeometry(radius, 20, 16), material));

      if (active && (isSelected || cited || node.centrality > 0.5)) {
        group.add(
          new THREE.Mesh(
            new THREE.SphereGeometry(radius * 1.85, 16, 12),
            new THREE.MeshBasicMaterial({
              color,
              transparent: true,
              opacity: isSelected ? 0.22 : 0.09 + node.centrality * 0.1,
              side: THREE.BackSide,
              depthWrite: false,
            })
          )
        );
      }

      const text =
        node.level === "file" && node.symbolCount
          ? `${node.label}  ·${node.symbolCount}`
          : node.label;
      const sprite = makeLabel(text, node.level === "file" ? "#cfe3ff" : "#a7f3d0");
      sprite.position.set(0, radius + 7, 0);
      labels.current.set(node.id, sprite);
      group.add(sprite);
      return group;
    },
    [focusSet, selected, highlighted, makeLabel]
  );

  // Idle glimmer + label fade, driven per frame so both are smooth rather than
  // stepping on React re-renders.
  useEffect(() => {
    let frame = 0;
    const animate = (time: number) => {
      frame = requestAnimationFrame(animate);
      const t = time / 1000;
      for (const node of sceneRef.current.nodes) {
        const material = materials.current.get(node.id);
        if (material) {
          const active = focusSet ? focusSet.has(node.id) : true;
          const isHot = hoverNode?.id === node.id || selected?.id === node.id;
          if (active) {
            // Central nodes breathe deeper and faster; peripheral ones barely.
            const speed = 0.7 + node.centrality * 1.5;
            const depth = 0.05 + node.centrality * 0.2;
            const phase = (node.id.length % 7) * 0.9;
            const base = (0.32 + node.centrality * 0.8) * (isHot ? 1.9 : 1);
            const target = base + Math.sin(t * speed + phase) * depth;
            material.emissiveIntensity += (target - material.emissiveIntensity) * 0.15;
            material.opacity += (1 - material.opacity) * 0.15;
          } else {
            material.emissiveIntensity += (0.04 - material.emissiveIntensity) * 0.12;
            material.opacity += (0.1 - material.opacity) * 0.12;
          }
        }
        const sprite = labels.current.get(node.id);
        if (sprite) {
          const inFocus = focusSet ? focusSet.has(node.id) : true;
          const isHot = hoverNode?.id === node.id || selected?.id === node.id;
          // Centrality needed to earn a label right now: everything qualifies
          // up close, only the hubs qualify from far away.
          const bar = 0.26 * (1 - detail);
          let target: number;
          if (node.level === "file") {
            // Below the bar a file still gets a faint label so the cluster
            // reads as named things, not anonymous dots — it just doesn't
            // compete with the hubs until you come closer.
            target = node.centrality >= bar ? 0.95 : Math.max(0.22, detail * 0.95);
          } else {
            target = Math.max(0, Math.min(1, detail * 1.3 - 0.2));
          }
          if (isHot) target = 1;
          target *= inFocus ? 1 : 0.1;
          const mat = sprite.material as THREE.SpriteMaterial;
          mat.opacity += (target - mat.opacity) * 0.1;
          sprite.visible = mat.opacity > 0.02;
        }
      }
    };
    frame = requestAnimationFrame(animate);
    return () => cancelAnimationFrame(frame);
  }, [focusSet, detail, hoverNode, selected]);

  // --- links --------------------------------------------------------------
  const linkColor = useCallback(
    (raw: any) => {
      const link = raw as CompositeLink;
      const s = endId(link.source);
      const t = endId(link.target);
      if (pathLinkKeys.size) {
        return pathLinkKeys.has(`${s}|${t}`) ? "#7CFFB2" : "rgba(58,77,65,0.05)";
      }
      // Hovering a node dims every edge that doesn't touch it, so one node's
      // connections stay traceable through a dense cluster.
      if (hoverNode && s !== hoverNode.id && t !== hoverNode.id) return "rgba(58,77,65,0.04)";
      const active = !focusSet || (focusSet.has(s) && focusSet.has(t));
      if (!active) return "rgba(58,77,65,0.05)";
      if (link.confidence === "low") return "rgba(232,160,32,0.6)";
      if (link.kind === "imports") return "rgba(143,184,255,0.55)";
      if (link.confidence === "medium") return "rgba(52,224,138,0.44)";
      return "rgba(124,255,178,0.72)";
    },
    [focusSet, pathLinkKeys, hoverNode]
  );

  const linkWidth = useCallback(
    (raw: any) => {
      const link = raw as CompositeLink;
      const s = endId(link.source);
      const t = endId(link.target);
      if (pathLinkKeys.has(`${s}|${t}`)) return 2.8;
      if (hoverNode && (s === hoverNode.id || t === hoverNode.id)) {
        return 1.7 + Math.min(link.callSites, 10) * 0.2;
      }
      return 0.3 + Math.min(link.callSites, 12) * 0.2;
    },
    [pathLinkKeys, hoverNode]
  );

  // --- interactions -------------------------------------------------------
  const toggleExpand = useCallback((fileId: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(fileId)) next.delete(fileId);
      else next.add(fileId);
      return next;
    });
    setSelected(null);
    setIsolate(false);
    didAutoFit.current = false;
  }, []);

  const handleNodeClick = useCallback(
    (node: CompositeNode) => {
      if (pathEnds.length === 1 && pathEnds[0] !== node.id) {
        const path = shortestPath(adjacency, pathEnds[0], node.id);
        setPathNodes(path ?? []);
        setPathEnds([]);
        if (path) focusNodes(path);
        return;
      }
      setPathNodes([]);
      if (node.level === "file" && node.symbolCount) {
        toggleExpand(node.id);
        return;
      }
      setSelected(node);
      focusNode(node.id);
    },
    [pathEnds, adjacency, focusNodes, focusNode, toggleExpand]
  );

  const onNodeHover = useCallback((raw: any) => {
    // Debounced so sweeping across a dense cluster doesn't strobe the card.
    if (hoverTimer.current) clearTimeout(hoverTimer.current);
    hoverTimer.current = setTimeout(() => setHoverNode((raw as CompositeNode) ?? null), 70);
  }, []);

  const searchMatches = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return [];
    return scene.nodes
      .filter((n) => n.label.toLowerCase().includes(q) || n.id.toLowerCase().includes(q))
      .sort((a, b) => b.centrality - a.centrality)
      .slice(0, 8);
  }, [query, scene]);

  const jumpTo = useCallback(
    (node: CompositeNode) => {
      setQuery("");
      if (pathEnds.length === 1 && pathEnds[0] !== node.id) {
        const path = shortestPath(adjacency, pathEnds[0], node.id);
        setPathNodes(path ?? []);
        setPathEnds([]);
        setSelected(node);
        if (path) focusNodes(path);
        return;
      }
      setPathNodes([]);
      // Jumping to a file from search should do what clicking it does: expand
      // it. Selecting-without-expanding was an inconsistency between the two
      // ways of reaching the same node.
      if (node.level === "file" && node.symbolCount) {
        toggleExpand(node.id);
        setTimeout(() => focusNode(node.id), 60);
        return;
      }
      setSelected(node);
      focusNode(node.id);
    },
    [adjacency, focusNodes, focusNode, pathEnds, toggleExpand]
  );

  // --- keyboard -----------------------------------------------------------
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const typing =
        document.activeElement instanceof HTMLInputElement ||
        document.activeElement instanceof HTMLTextAreaElement;
      if (e.key === "/" && !typing) {
        e.preventDefault();
        searchRef.current?.focus();
      } else if (e.code === "Space" && !typing) {
        e.preventDefault();
        resetView();
      } else if (e.key === "Escape") {
        if (typing) (document.activeElement as HTMLElement).blur();
        setSelected(null);
        setPinned(null);
        setIsolate(false);
        setPathEnds([]);
        setPathNodes([]);
      } else if (e.key.toLowerCase() === "i" && !typing && selected) {
        setIsolate((v) => !v);
      } else if (e.key.toLowerCase() === "l" && !typing) {
        setShowLegend((v) => !v);
      } else if (e.key.toLowerCase() === "o" && !typing) {
        setShowOrphans((v) => !v);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [resetView, selected]);

  // --- hover card placement ----------------------------------------------
  const card = hoverNode ?? pinned;
  const cardStyle = useMemo(() => {
    const W = 300;
    const H = 150;
    const pad = 14;
    // Offset from the cursor so the card never covers the node it describes,
    // then clamped so it can't be cut off near a viewport edge.
    let x = pointer.x + 26;
    let y = pointer.y - 12;
    if (x + W > size.width - pad) x = pointer.x - W - 26;
    if (y + H > size.height - pad) y = size.height - H - pad;
    return { left: Math.max(pad, x), top: Math.max(pad, y), width: W };
  }, [pointer, size]);

  const breadcrumbs = useMemo(() => {
    const crumbs: { label: string; onClick?: () => void }[] = [];
    const file = selected?.level === "symbol" ? selected.fileId : [...expanded][0];
    if (file) {
      crumbs.push({
        label: file.split("/").pop() ?? file,
        onClick: () => {
          setSelected(null);
          setIsolate(false);
          resetView();
        },
      });
    }
    if (selected?.level === "symbol") crumbs.push({ label: selected.label });
    return crumbs;
  }, [selected, expanded, resetView]);

  return (
    <div
      ref={wrapRef}
      className="relative h-full w-full overflow-hidden"
      onMouseMove={(e) => {
        const rect = wrapRef.current?.getBoundingClientRect();
        if (rect) setPointer({ x: e.clientX - rect.left, y: e.clientY - rect.top });
      }}
    >
      {/* ---------- toolbar ---------- */}
      <div className="absolute top-3 left-3 z-20 flex flex-wrap items-center gap-2">
        <div className="relative">
          <input
            ref={searchRef}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="/  search file or symbol"
            className="w-64 bg-ink-900/90 backdrop-blur border border-ink-700 rounded-lg px-3 py-1.5 text-[12px] font-mono text-slate-200 placeholder:text-slate-600 outline-none focus:border-acid-600"
          />
          {searchMatches.length > 0 && (
            <div className="absolute top-full mt-1 w-96 rounded-lg border border-ink-700 bg-ink-900/97 backdrop-blur overflow-hidden z-30">
              {searchMatches.map((n) => (
                <button
                  key={n.id}
                  onClick={() => jumpTo(n)}
                  className="w-full text-left px-3 py-2 hover:bg-ink-800 transition-colors border-b border-ink-800 last:border-0"
                >
                  <div className="font-mono text-[12px] text-acid-400 truncate">
                    {n.label}
                    <span className="ml-2 text-[9px] uppercase text-slate-600">{n.level}</span>
                  </div>
                  <div className="font-mono text-[10px] text-slate-500 truncate">
                    {n.file ?? n.id} · centrality {n.centrality.toFixed(2)}
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        <button
          onClick={() => setShowOrphans((v) => !v)}
          className={[
            "px-3 py-1.5 rounded-lg text-[11px] font-mono border transition-colors bg-ink-900/90 backdrop-blur",
            showOrphans
              ? "border-amber-500/50 text-amber-300"
              : "border-ink-700 text-slate-500 hover:text-slate-300",
          ].join(" ")}
          title="Show isolated and singly-connected nodes (o)"
        >
          {showOrphans ? "loose shown" : `+${scene.hiddenCount} loose`}
        </button>

        {expanded.size > 0 && (
          <button
            onClick={() => {
              setExpanded(new Set());
              setSelected(null);
              didAutoFit.current = false;
            }}
            className="px-3 py-1.5 rounded-lg text-[11px] font-mono border border-acid-600/50 text-acid-400 bg-ink-900/90 backdrop-blur hover:border-acid-500"
          >
            collapse all ({expanded.size})
          </button>
        )}

        <button onClick={resetView} className="btn-ghost !py-1.5 !text-[11px] bg-ink-900/90 backdrop-blur">
          reset ⎵
        </button>
        <button
          onClick={() => {
            setPathNodes([]);
            setPathEnds(pathEnds.length ? [] : [selected?.id ?? ""].filter(Boolean));
          }}
          className={[
            "px-3 py-1.5 rounded-lg text-[11px] font-mono border transition-colors bg-ink-900/90 backdrop-blur",
            pathEnds.length
              ? "border-acid-500 text-acid-400 animate-pulseGlow"
              : "border-ink-700 text-slate-500 hover:text-slate-300",
          ].join(" ")}
        >
          {pathEnds.length ? "pick target…" : "path"}
        </button>
      </div>

      {/* ---------- breadcrumbs ---------- */}
      {breadcrumbs.length > 0 && (
        <div className="absolute top-14 left-3 z-20 flex items-center gap-1.5 rounded-lg border border-ink-700 bg-ink-900/90 backdrop-blur px-3 py-1.5 text-[11px] font-mono">
          <button
            onClick={() => {
              setExpanded(new Set());
              setSelected(null);
              resetView();
            }}
            className="text-slate-500 hover:text-acid-400 transition-colors"
          >
            repo
          </button>
          {breadcrumbs.map((crumb, i) => (
            <span key={i} className="flex items-center gap-1.5">
              <span className="text-slate-700">›</span>
              <button
                onClick={crumb.onClick}
                disabled={!crumb.onClick}
                className={
                  crumb.onClick
                    ? "text-slate-400 hover:text-acid-400 transition-colors"
                    : "text-acid-400"
                }
              >
                {crumb.label}
              </button>
            </span>
          ))}
        </div>
      )}

      {/* ---------- status ---------- */}
      <div className="absolute top-3 right-3 z-20 flex flex-col items-end gap-2">
        {highlighted.size > 0 && (
          <div className="rounded-lg border border-acid-600/40 bg-ink-900/90 backdrop-blur px-3 py-1.5 text-[11px] font-mono text-acid-400 shadow-glow-soft">
            {highlighted.size} node{highlighted.size > 1 ? "s" : ""} from last answer
          </div>
        )}
        {pathNodes.length > 0 && (
          <div className="rounded-lg border border-acid-500 bg-ink-900/90 backdrop-blur px-3 py-1.5 text-[11px] font-mono text-acid-400">
            path · {pathNodes.length} nodes, {pathNodes.length - 1} hops
          </div>
        )}
        {isolate && selected && (
          <div className="rounded-lg border border-sky-500/50 bg-ink-900/90 backdrop-blur px-3 py-1.5 text-[11px] font-mono text-sky-300">
            isolated · {rendered.nodes.length} of {scene.nodes.length}
          </div>
        )}
        <div className="rounded-lg border border-ink-700 bg-ink-900/80 backdrop-blur px-3 py-1.5 text-[10px] font-mono text-slate-500">
          {rendered.nodes.length} nodes · {rendered.links.length} edges
          {expanded.size === 0 ? " · files" : ` · ${expanded.size} expanded`}
        </div>
      </div>

      {/* ---------- legend ---------- */}
      {showLegend ? (
        <div className="absolute bottom-3 left-3 z-20 rounded-lg border border-ink-700 bg-ink-900/94 backdrop-blur w-[236px] max-h-[62vh] flex flex-col">
          <div className="flex items-center justify-between px-3 pt-2.5 pb-1.5 shrink-0">
            <span className="text-[10px] uppercase tracking-widest text-slate-500">Legend</span>
            <button
              onClick={() => setShowLegend(false)}
              className="text-slate-600 hover:text-slate-300 text-[13px] leading-none"
            >
              ×
            </button>
          </div>
          {/* Scrolls, so the shortcut hints can't be clipped off the bottom. */}
          <div className="overflow-y-auto px-3 pb-3 space-y-1.5 text-[10px] font-mono text-slate-400">
            <div><span className="text-acid-400">↕</span> height = centrality</div>
            <div><span className="text-acid-400">◍</span> size + glow = centrality</div>
            <div><span className="text-acid-400">━</span> thickness = call sites</div>

            <div className="pt-1.5 mt-1 border-t border-ink-800">
              <div className="text-slate-500 mb-1">confidence — click to filter</div>
              <div className="flex flex-wrap gap-1">
                {CONFIDENCES.map((c) => {
                  const on = confidenceFilter.size === 0 || confidenceFilter.has(c);
                  return (
                    <button
                      key={c}
                      onClick={() =>
                        setConfidenceFilter((prev) => {
                          const next = new Set(prev);
                          if (next.size === 0) {
                            CONFIDENCES.forEach((x) => x !== c && next.add(x));
                          } else if (next.has(c)) {
                            next.delete(c);
                          } else {
                            next.add(c);
                          }
                          return next.size === CONFIDENCES.length ? new Set() : next;
                        })
                      }
                      className={[
                        "px-1.5 py-0.5 rounded border text-[9px] transition-colors",
                        on
                          ? c === "low"
                            ? "border-warn-500/60 text-warn-400"
                            : "border-acid-600/60 text-acid-400"
                          : "border-ink-700 text-slate-700",
                      ].join(" ")}
                    >
                      {c}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="pt-1.5 mt-1 border-t border-ink-800 grid grid-cols-2 gap-x-2 gap-y-1">
              <div><span style={{ color: "#8fb8ff" }}>●</span> file</div>
              <div><span style={{ color: "#34e08a" }}>●</span> function</div>
              <div><span style={{ color: "#5ec8ff" }}>●</span> method</div>
              <div><span style={{ color: "#e879f9" }}>●</span> class</div>
            </div>

            <div className="pt-1.5 mt-1 border-t border-ink-800 text-slate-600 leading-relaxed">
              click a file to expand · shift-click pins a card
              <br />⎵ reset · / search · i isolate · o loose · l legend
            </div>
          </div>
        </div>
      ) : (
        <button
          onClick={() => setShowLegend(true)}
          className="absolute bottom-3 left-3 z-20 btn-ghost !py-1.5 !text-[11px] bg-ink-900/90 backdrop-blur"
        >
          legend (l)
        </button>
      )}

      <Minimap scene={rendered} focusSet={focusSet} distance={cameraDistance} offset={showLegend} />

      {/* ---------- hover-follow card ---------- */}
      {card && (
        <div
          className={[
            "absolute z-30 rounded-lg border bg-ink-900/96 backdrop-blur px-3 py-2.5 pointer-events-none",
            pinned && card.id === pinned.id ? "border-sky-500/60" : "border-acid-600/40",
            "shadow-glow-soft",
          ].join(" ")}
          style={cardStyle}
        >
          <div className="font-mono text-[12px] text-acid-400 truncate">{card.label}</div>
          <div className="mt-0.5 text-[10px] font-mono text-slate-500 truncate">
            {card.level === "file"
              ? `${card.symbolCount ?? 0} symbols · ${card.language ?? "file"}`
              : `${card.file}:${card.start_line}-${card.end_line}`}
          </div>
          <div className="mt-1.5 flex gap-2 text-[10px] font-mono">
            <span className="text-acid-500">c {card.centrality.toFixed(2)}</span>
            <span className="text-slate-500">in {card.in_degree}</span>
            <span className="text-slate-500">out {card.out_degree}</span>
            <span className="text-slate-600">{card.kind}</span>
          </div>
          <div className="mt-1.5 text-[9px] font-mono text-slate-600">
            {card.level === "file" && card.symbolCount
              ? "click to expand · shift-click to pin"
              : "click to select · shift-click to pin"}
          </div>
        </div>
      )}

      {hoverLink && !card && (
        <div
          className="absolute z-30 rounded-lg border border-ink-600 bg-ink-900/96 backdrop-blur px-3 py-2 pointer-events-none"
          style={cardStyle}
        >
          <div className="font-mono text-[11px] text-slate-300">
            <span className="text-acid-400">{hoverLink.kind}</span>{" "}
            {endId(hoverLink.source).split("::").pop()?.split("/").pop()} →{" "}
            {endId(hoverLink.target).split("::").pop()?.split("/").pop()}
          </div>
          <div className="mt-0.5 text-[10px] font-mono text-slate-500">
            <span className={hoverLink.confidence === "low" ? "text-warn-400" : ""}>
              {hoverLink.confidence}
            </span>
            {" · "}
            {hoverLink.callSites} {hoverLink.kind === "imports" ? "import" : "call site"}
            {hoverLink.callSites === 1 ? "" : "s"}
            {hoverLink.aggregated ? " · aggregated" : ""}
          </div>
        </div>
      )}

      {/* ---------- selected panel ---------- */}
      {selected && (
        <div className="absolute bottom-3 right-3 z-20 w-[330px] rounded-xl border border-acid-600/40 bg-ink-900/96 backdrop-blur p-4 shadow-glow-soft">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="font-mono text-sm text-acid-400 truncate">{selected.label}</div>
              <div className="text-[10px] font-mono text-slate-500 mt-0.5 truncate">
                {selected.file ?? selected.id}
                {selected.start_line ? `:${selected.start_line}-${selected.end_line}` : ""}
              </div>
            </div>
            <button onClick={() => setSelected(null)} className="text-slate-500 hover:text-slate-200 shrink-0">
              ×
            </button>
          </div>

          <div className="mt-3 grid grid-cols-3 gap-2 text-center">
            {[
              ["centrality", selected.centrality.toFixed(2)],
              ["in", String(selected.in_degree)],
              ["out", String(selected.out_degree)],
            ].map(([label, value]) => (
              <div key={label} className="rounded-lg bg-ink-850 border border-ink-700 py-1.5">
                <div className="text-acid-400 font-mono text-sm">{value}</div>
                <div className="text-[9px] uppercase tracking-wider text-slate-600 mt-0.5">{label}</div>
              </div>
            ))}
          </div>

          <div className="mt-3 flex flex-wrap gap-2">
            <button onClick={() => onExplain(selected)} className="btn-accent flex-1 !py-1.5 !text-xs">
              Explain this
            </button>
            <button
              onClick={() => setIsolate((v) => !v)}
              className={["btn-ghost !py-1.5 !text-xs", isolate ? "border-sky-500/60 text-sky-300" : ""].join(" ")}
            >
              {isolate ? "un-isolate" : "isolate"}
            </button>
            {selected.level === "symbol" && (
              <button onClick={() => toggleExpand(selected.fileId)} className="btn-ghost !py-1.5 !text-xs">
                collapse file
              </button>
            )}
            <button onClick={() => setPathEnds([selected.id])} className="btn-ghost !py-1.5 !text-xs">
              path from
            </button>
          </div>
        </div>
      )}

      {/* ---------- states ---------- */}
      {loading && (
        <div className="absolute inset-0 grid place-items-center z-10 text-sm text-slate-500">
          <div className="flex items-center gap-2">
            <span className="h-2 w-2 rounded-full bg-acid-500 animate-ping" />
            building topography…
          </div>
        </div>
      )}
      {error && (
        <div className="absolute inset-0 grid place-items-center z-10 p-6">
          <div className="panel border-red-500/40 bg-red-500/5 p-4 text-sm text-red-300 max-w-md">{error}</div>
        </div>
      )}
      {!loading && !error && rendered.nodes.length === 0 && (
        <div className="absolute inset-0 grid place-items-center text-sm text-slate-500 text-center px-6">
          <div>
            No connected files in this repo.
            {scene.hiddenCount > 0 && (
              <button onClick={() => setShowOrphans(true)} className="ml-2 text-acid-400 underline">
                show {scene.hiddenCount} loose nodes
              </button>
            )}
          </div>
        </div>
      )}

      <ForceGraph3D
        ref={graphRef}
        width={size.width}
        height={size.height}
        graphData={rendered as any}
        backgroundColor="rgba(0,0,0,0)"
        showNavInfo={false}
        nodeThreeObject={nodeThreeObject}
        nodeLabel={() => ""}
        onNodeHover={onNodeHover}
        onLinkHover={(l: any) => setHoverLink((l as CompositeLink) ?? null)}
        onNodeClick={(node: any, event: MouseEvent) => {
          if (event?.shiftKey) {
            setPinned(node as CompositeNode);
            return;
          }
          handleNodeClick(node as CompositeNode);
        }}
        onBackgroundClick={() => {
          setSelected(null);
          setPinned(null);
          setPathNodes([]);
          setPathEnds([]);
        }}
        linkColor={linkColor}
        linkWidth={linkWidth}
        linkCurvature={0.26}
        linkDirectionalArrowLength={3}
        linkDirectionalArrowRelPos={0.92}
        linkDirectionalParticles={(l: any) =>
          pathLinkKeys.has(`${endId(l.source)}|${endId(l.target)}`) ? 3 : 0
        }
        linkDirectionalParticleWidth={2}
        linkOpacity={0.9}
        cooldownTicks={150}
        warmupTicks={25}
        d3AlphaDecay={0.03}
        d3VelocityDecay={0.34}
        onEngineStop={() => {
          if (didAutoFit.current) return;
          didAutoFit.current = true;
          graphRef.current?.zoomToFit(800, 110);
        }}
      />
    </div>
  );
}

/** Top-down overview with a viewport ring, for recovering orientation. */
function Minimap({
  scene,
  focusSet,
  distance,
  offset,
}: {
  scene: CompositeScene;
  focusSet: Set<string> | null;
  distance: number;
  offset: boolean;
}) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    let frame = 0;
    let last = 0;
    const draw = (time: number) => {
      frame = requestAnimationFrame(draw);
      if (time - last < 200) return;
      last = time;
      const canvas = ref.current;
      if (!canvas) return;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      const { width: w, height: h } = canvas;
      ctx.clearRect(0, 0, w, h);

      const positioned = scene.nodes.filter((n) => n.x !== undefined);
      if (positioned.length === 0) return;
      const xs = positioned.map((n) => n.x!);
      const zs = positioned.map((n) => n.z ?? 0);
      const span = Math.max(Math.max(...xs) - Math.min(...xs), Math.max(...zs) - Math.min(...zs), 1) * 1.15;
      const cx = (Math.min(...xs) + Math.max(...xs)) / 2;
      const cz = (Math.min(...zs) + Math.max(...zs)) / 2;

      for (const node of positioned) {
        const px = w / 2 + ((node.x! - cx) / span) * w;
        const py = h / 2 + (((node.z ?? 0) - cz) / span) * h;
        const active = focusSet ? focusSet.has(node.id) : true;
        ctx.fillStyle = active
          ? node.level === "file"
            ? "rgba(143,184,255,0.9)"
            : "rgba(52,224,138,0.85)"
          : "rgba(90,110,98,0.28)";
        ctx.beginPath();
        ctx.arc(px, py, node.level === "file" ? 2.2 : 1.4, 0, Math.PI * 2);
        ctx.fill();
      }

      // Viewport ring — shrinks as the camera closes in.
      const radius = Math.max(6, Math.min(w / 2 - 2, (distance / span) * w * 0.4));
      ctx.strokeStyle = "rgba(124,255,178,0.5)";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(w / 2, h / 2, radius, 0, Math.PI * 2);
      ctx.stroke();
    };
    frame = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(frame);
  }, [scene, focusSet, distance]);

  return (
    <div
      className="absolute bottom-3 z-20 rounded-lg border border-ink-700 bg-ink-900/90 backdrop-blur p-1.5 transition-all"
      style={{ left: offset ? 252 : 130 }}
    >
      <canvas ref={ref} width={150} height={108} className="block" />
      <div className="text-[9px] font-mono text-slate-600 text-center pt-0.5">overview</div>
    </div>
  );
}
