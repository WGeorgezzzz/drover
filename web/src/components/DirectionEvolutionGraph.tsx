import { useEffect, useRef } from "react";
import { GitBranch } from "lucide-react";
import { localizeStudyTitle, studyRecencyKey } from "../api/researchLines.mjs";
import type { Row } from "../api/client";

export interface EvolutionMapRef {
  campaign_id: string;
  dir_name: string;
  title: string;
  dataset_task?: string;
  problem_plain?: string;
  best_progress_plain?: string;
  ruled_out_plain?: string;
  next_step_plain?: string;
  nodes_count?: number;
  elites_count?: number;
  updated_at?: string;
  map_url: string;
}

interface Props {
  lineTitle: string;
  studies: Row[];
  activeStudyId: string;
  onSelect: (studyId: string) => void;
  findMap: (st: Row) => EvolutionMapRef | null;
}

function shortDate(st: Row): string {
  const k = studyRecencyKey(st);
  const m = k.match(/^\d{4}-(\d{2}-\d{2})/);
  return m ? m[1] : k.slice(0, 10) || "早期";
}

function shortMetric(raw: string): string {
  const s = String(raw || "").trim();
  if (!s) return "";
  const mPct = s.match(/\d+(?:\.\d+)?\s*%/);
  if (mPct) return mPct[0].replace(/\s+/g, "");
  const mNum = s.match(/^\d+(?:\.\d+)?$/);
  if (mNum) return mNum[0];
  if (s === "运行中") return "运行中";
  return s.length > 14 ? s.slice(0, 13) + "…" : s;
}

function truncateLabel(text: string, maxUnits: number): string {
  let units = 0;
  let out = "";
  for (const ch of text) {
    units += /[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]/.test(ch) ? 1.0 : 0.55;
    if (units > maxUnits) {
      return out + "…";
    }
    out += ch;
  }
  return out;
}

export function DirectionEvolutionGraph({
  lineTitle,
  studies,
  activeStudyId,
  onSelect,
  findMap,
}: Props) {
  const scrollRef = useRef<HTMLDivElement | null>(null);

  // Order chronologically (oldest -> newest) so evolution flows naturally left -> right
  const chrono = [...studies].sort((a, b) =>
    studyRecencyKey(a).localeCompare(studyRecencyKey(b)),
  );

  // Group into stage columns by date (max 4 nodes per column so the graph stays compact vertically)
  const columns: Array<{ label: string; items: Row[] }> = [];
  const maxPerCol = 4;
  for (const st of chrono) {
    const lbl = shortDate(st);
    const last = columns[columns.length - 1];
    if (last && last.label === lbl && last.items.length < maxPerCol) {
      last.items.push(st);
    } else {
      columns.push({ label: lbl, items: [st] });
    }
  }

  // Auto-scroll to the rightmost (latest) stage on direction switch
  useEffect(() => {
    const el = scrollRef.current;
    if (el && el.scrollWidth > el.clientWidth) {
      el.scrollLeft = el.scrollWidth;
    }
  }, [lineTitle, studies.length]);

  if (chrono.length === 0) {
    return null;
  }

  const nodeW = 256;
  const nodeH = 66;
  const colGap = 40;
  const colStep = nodeW + colGap;
  const rowGap = 14;
  const rowStep = nodeH + rowGap;
  const padX = 18;
  const headerY = 22;
  const topOffset = 34;

  const maxRows = Math.max(...columns.map((c) => c.items.length), 1);
  const svgWidth = Math.max(680, columns.length * colStep - colGap + padX * 2);
  const svgHeight = Math.max(126, topOffset + maxRows * rowStep - rowGap + 18);

  type Pos = { x: number; y: number; colIdx: number; study: Row };
  const positions = new Map<string, Pos>();
  const colAnchors: Pos[] = [];

  columns.forEach((col, ci) => {
    const colHeight = col.items.length * rowStep - rowGap;
    const totalInnerH = maxRows * rowStep - rowGap;
    const startY = topOffset + Math.round((totalInnerH - colHeight) / 2);
    let anchor: Pos | null = null;
    col.items.forEach((st, ri) => {
      const p: Pos = {
        x: padX + ci * colStep,
        y: startY + ri * rowStep,
        colIdx: ci,
        study: st,
      };
      positions.set(st.id, p);
      if (!anchor || findMap(st)) {
        anchor = p;
      }
    });
    if (anchor) colAnchors.push(anchor);
  });

  // Build smooth Bezier edges from each column's anchor to every node in the next column
  const edges: Array<{ x1: number; y1: number; x2: number; y2: number; active: boolean }> = [];
  for (let ci = 1; ci < columns.length; ci++) {
    const prevAnchor = colAnchors[ci - 1];
    if (!prevAnchor) continue;
    for (const st of columns[ci].items) {
      const dst = positions.get(st.id);
      if (!dst) continue;
      edges.push({
        x1: prevAnchor.x + nodeW,
        y1: prevAnchor.y + nodeH / 2,
        x2: dst.x,
        y2: dst.y + nodeH / 2,
        active: st.id === activeStudyId || prevAnchor.study.id === activeStudyId,
      });
    }
  }

  return (
    <section className="dirEvoCard">
      <div className="dirEvoHead">
        <div className="inline">
          <GitBranch size={15} />
          <strong>方向演进图</strong>
          <span className="researchMetaText">
            按时间脉络展示本方向 {chrono.length} 个子课题 · 点击任意节点展开详情与思路图
          </span>
        </div>
        <div className="dirEvoLegend">
          <span>
            <i className="dirEvoDot map" /> 含深入思路演进图
          </span>
          <span>
            <i className="dirEvoDot done" /> 已完成子课题
          </span>
          <span>
            <i className="dirEvoDot run" /> 进行中
          </span>
        </div>
      </div>

      <div className="dirEvoCanvas" ref={scrollRef}>
        <svg
          width={svgWidth}
          height={svgHeight}
          viewBox={`0 0 ${svgWidth} ${svgHeight}`}
          xmlns="http://www.w3.org/2000/svg"
        >
          {/* Stage column headers */}
          {columns.map((col, ci) => (
            <text
              key={`${col.label}-${ci}`}
              x={padX + ci * colStep + 2}
              y={headerY}
              className="dirEvoStageLbl"
            >
              {col.label}
            </text>
          ))}

          {/* Evolution curves */}
          {edges.map((e, idx) => {
            const mx = (e.x1 + e.x2) / 2;
            return (
              <path
                key={idx}
                d={`M${e.x1},${e.y1} C${mx},${e.y1} ${mx},${e.y2} ${e.x2},${e.y2}`}
                className={e.active ? "dirEvoEdge active" : "dirEvoEdge"}
              />
            );
          })}

          {/* Sub-study nodes */}
          {chrono.map((st) => {
            const p = positions.get(st.id);
            if (!p) return null;
            const evoMap = findMap(st);
            const titleZh = localizeStudyTitle(st, evoMap);
            const isSelected = st.id === activeStudyId;
            const isRunning =
              st.sota_score === "运行中" ||
              (Number(st.running_arms_count) > 0 && !shortMetric(st.sota_score));
            const metricTxt = shortMetric(st.sota_score);
            const subParts: string[] = [];
            if (metricTxt) subParts.push(metricTxt);
            if (evoMap) {
              subParts.push(
                evoMap.nodes_count
                  ? `思路图 ${evoMap.nodes_count} 节点`
                  : "含思路图",
              );
            } else if (Number(st.arms_count) > 0) {
              subParts.push(`${st.arms_count} 组实验`);
            }

            const toneClass = isRunning
              ? "run"
              : evoMap
                ? "map"
                : "done";

            return (
              <g
                key={st.id}
                className={`dirEvoNode ${toneClass} ${isSelected ? "selected" : ""}`}
                onClick={() => onSelect(st.id)}
              >
                <title>{`${titleZh}${metricTxt ? ` · ${metricTxt}` : ""}`}</title>
                <rect
                  x={p.x}
                  y={p.y}
                  width={nodeW}
                  height={nodeH}
                  rx={10}
                />
                <circle
                  cx={p.x + 14}
                  cy={p.y + 24}
                  r={4}
                  className={`dirEvoNodeDot ${toneClass}`}
                />
                <text
                  x={p.x + 24}
                  y={p.y + 28}
                  className="dirEvoNodeTitle"
                >
                  {truncateLabel(titleZh, 15.5)}
                </text>
                <text
                  x={p.x + 14}
                  y={p.y + 50}
                  className="dirEvoNodeSub"
                >
                  {truncateLabel(subParts.join(" · ") || "点击查看详情", 26)}
                </text>
              </g>
            );
          })}
        </svg>
      </div>
    </section>
  );
}
