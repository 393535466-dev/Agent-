import type { GraphNode, ProjectSpec } from "./types";

type Position = { x: number; y: number };

function positions(spec: ProjectSpec): { byId: Record<string, Position>; width: number; height: number } {
  const levels = new Map<string, number>();
  const first = spec.nodes.find((node) => node.kind === "input") ?? spec.nodes[0];
  if (first) {
    levels.set(first.id, 0);
    const queue = [first.id];
    while (queue.length) {
      const current = queue.shift()!;
      for (const edge of spec.edges.filter((candidate) => candidate.source === current)) {
        if (!levels.has(edge.target)) {
          levels.set(edge.target, (levels.get(current) ?? 0) + 1);
          queue.push(edge.target);
        }
      }
    }
  }
  const columns = new Map<number, number>();
  const byId: Record<string, Position> = {};
  for (const node of spec.nodes) {
    const level = levels.get(node.id) ?? 0;
    const row = columns.get(level) ?? 0;
    columns.set(level, row + 1);
    byId[node.id] = { x: 28 + level * 205, y: 36 + row * 112 };
  }
  const maxLevel = Math.max(0, ...levels.values());
  const maxRows = Math.max(1, ...columns.values());
  return { byId, width: Math.max(400, maxLevel * 205 + 210), height: Math.max(280, maxRows * 112 + 40) };
}

export default function GraphCanvas({ spec, selectedId, onSelect }: {
  spec: ProjectSpec; selectedId: string | null; onSelect: (node: GraphNode) => void;
}) {
  const layout = positions(spec);
  return (
    <div className="graph-scroll" aria-label="工作流图">
      <svg className="graph-svg" width={layout.width} height={layout.height} viewBox={`0 0 ${layout.width} ${layout.height}`}>
        <defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L0,6 L7,3 z" fill="#a4bfb2" /></marker></defs>
        {spec.edges.map((edge, index) => {
          const start = layout.byId[edge.source], end = layout.byId[edge.target];
          if (!start || !end) return null;
          const x1 = start.x + 154, y1 = start.y + 28, x2 = end.x, y2 = end.y + 28;
          const bend = Math.max(35, Math.abs(x2 - x1) / 2);
          return <g key={`${edge.source}-${edge.target}-${index}`}>
            <path className="graph-edge" d={`M${x1},${y1} C${x1 + bend},${y1} ${x2 - bend},${y2} ${x2},${y2}`} markerEnd="url(#arrow)" />
            {(edge.description || (edge.condition && edge.condition !== "always")) && <text className="edge-label" x={(x1 + x2) / 2} y={(y1 + y2) / 2 - 5} textAnchor="middle">{edge.description || edge.condition}</text>}
          </g>;
        })}
        {spec.nodes.map((node) => {
          const point = layout.byId[node.id];
          return <g key={node.id} role="button" aria-label={node.label} tabIndex={0} className={`graph-node ${selectedId === node.id ? "is-selected" : ""}`}
            onClick={() => onSelect(node)} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelect(node); } }}>
            <rect x={point.x} y={point.y} width="154" height="56" rx="9" />
            <text x={point.x + 13} y={point.y + 24} className="graph-node-label">{node.label.length > 13 ? `${node.label.slice(0, 12)}…` : node.label}</text>
            <text x={point.x + 13} y={point.y + 42} className="graph-node-type">{node.kind === "router" ? "条件分支" : node.kind === "llm" ? "模型节点" : node.kind === "tool" ? "工具节点" : node.kind === "human" ? "人工输入" : node.kind === "input" ? "输入节点" : "输出节点"}</text>
          </g>;
        })}
      </svg>
    </div>
  );
}
