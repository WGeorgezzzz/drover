import { useState } from "react";
import { ExternalLink, Search } from "lucide-react";
import {
  api,
  go,
  parseRows,
  refresh,
  report,
  rows,
  selected,
  type Row,
} from "../api/client";
import { formatShortTime } from "../api/time.mjs";
import {
  Badge,
  Button,
  CollectButton,
  DataTable,
  Drawer,
  FilterBar,
  Form,
  Modal,
  PaseoDispatchModal,
  Tabs,
  useListKeyboard,
  type Field,
} from "../components/ui";

interface TrackMeta {
  kind?: "internal" | "external";
  feishu_domain?: string;
  feishu_status?: string;
  feishu_priority?: string;
  last_active?: string;
  relation_types?: string[];
  stage?: string;
  ball?: string;
  contacts?: string;
  scene_target?: string;
}

function parseMeta(raw?: string): TrackMeta {
  if (!raw) return {};
  try {
    return JSON.parse(raw) as TrackMeta;
  } catch {
    return {};
  }
}

function daysDiffFromToday(ymd?: string): number | null {
  if (!ymd || !/^\d{4}-\d{2}-\d{2}/.test(ymd)) return null;
  const d = new Date(ymd.slice(0, 10) + "T00:00:00");
  if (Number.isNaN(d.getTime())) return null;
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.round((d.getTime() - today.getTime()) / 86400000);
}

function statusTone(label: string): string {
  if (label.includes("受阻") || label.includes("风险")) return "red";
  if (label.includes("待核实") || label.includes("等对方")) return "amber";
  if (label.includes("冲刺") || label.includes("活跃")) return "blue";
  if (label.includes("正常") || label.includes("完成")) return "green";
  return "";
}

function ballTone(ball: string): string {
  if (ball === "我") return "red";
  if (ball.includes("双方") || ball.includes("共同")) return "blue";
  if (ball.includes("同事")) return "amber";
  return "";
}

function prioTone(prio: string): string {
  if (prio.startsWith("P0")) return "red";
  if (prio.startsWith("P1")) return "amber";
  return "";
}

const internalFields: Field[] = [
  ["title", "主线名称"],
  ["domain", "赛道"],
  ["status", "状态", ["active", "paused", "done", "archived"]],
  ["priority", "优先级", ["P0", "P1", "P2"]],
  ["owner", "负责人"],
  ["summary_metric", "最新进展与实测指标", "long"],
  ["blocker", "核心卡点与依赖", "long"],
  ["ddl", "硬节点 / DDL"],
  ["repo_path", "工作目录"],
];

const externalFields: Field[] = [
  ["title", "主体名称"],
  ["status", "状态", ["active", "paused", "done", "archived"]],
  ["priority", "优先级", ["P0", "P1", "P2"]],
  ["owner", "我方对接"],
  ["summary_metric", "最新进展与判断", "long"],
  ["blocker", "核心场景与目标", "long"],
  ["ddl", "下次跟进日"],
];

const states: Record<string, string> = {
  active: "进行中",
  paused: "受阻 / 等待",
  done: "已完成",
  archived: "已终止 / 归档",
};

export default function BoardView() {
  const tracks = rows("tracks"),
    tasks = rows("tasks"),
    studies = rows("ablation/studies");

  const internalTracks = tracks.filter(
    (r) =>
      String(r.id).startsWith("fs-int-") ||
      (!String(r.id).startsWith("fs-ext-") && !String(r.domain).startsWith("对外")),
  );
  const externalTracks = tracks.filter(
    (r) =>
      String(r.id).startsWith("fs-ext-") || String(r.domain).startsWith("对外"),
  );

  const [id, select] = useState(selected()),
    [cursor, setCursor] = useState(selected()),
    [tab, setTab] = useState<"internal" | "external">("internal"),
    [riskFilter, setRiskFilter] = useState(""),
    [groupBy, setGroupBy] = useState("grouped"),
    [q, setQ] = useState(""),
    [create, modal] = useState(false),
    [paseoOpen, setPaseoOpen] = useState(false);

  const activeSet = tab === "external" && externalTracks.length > 0 ? externalTracks : internalTracks;

  // Top risk counters across ALL tracks
  const p0Active = internalTracks.filter(
    (r) => r.priority === "P0" && r.status !== "archived" && r.status !== "done",
  ).length;
  const blockedCount = tracks.filter((r) => {
    const m = parseMeta(r.meta_json);
    const lbl = m.feishu_status || m.stage || "";
    return lbl.includes("受阻") || lbl.includes("风险") || lbl.includes("待核实");
  }).length;
  const urgentDdlCount = tracks.filter((r) => {
    if (r.status === "archived" || r.status === "done") return false;
    const diff = daysDiffFromToday(r.ddl);
    return diff !== null && diff <= 3;
  }).length;
  const extBallMeCount = externalTracks.filter((r) => {
    const m = parseMeta(r.meta_json);
    return m.ball === "我" || m.ball === "双方并行";
  }).length;

  const list = activeSet.filter((r) => {
    const m = parseMeta(r.meta_json);
    if (riskFilter === "p0" && r.priority !== "P0") return false;
    if (riskFilter === "blocked") {
      const lbl = m.feishu_status || m.stage || "";
      if (!lbl.includes("受阻") && !lbl.includes("风险") && !lbl.includes("待核实")) {
        return false;
      }
    }
    if (riskFilter === "ddl") {
      const diff = daysDiffFromToday(r.ddl);
      if (diff === null || diff > 3 || r.status === "archived" || r.status === "done") {
        return false;
      }
    }
    if (riskFilter === "ball_me") {
      if (m.ball !== "我" && m.ball !== "双方并行") return false;
    }
    if (q.trim()) {
      const needle = q.trim().toLowerCase();
      const hay =
        `${r.title} ${r.domain} ${r.owner} ${r.summary_metric} ${r.blocker} ${m.contacts || ""} ${m.stage || ""} ${m.feishu_status || ""}`.toLowerCase();
      if (!hay.includes(needle)) return false;
    }
    return true;
  });

  const row = tracks.find((r) => r.id === id);
  const rowMeta = row ? parseMeta(row.meta_json) : {};
  const isRowExternal = row
    ? String(row.id).startsWith("fs-ext-") || String(row.domain).startsWith("对外")
    : false;

  useListKeyboard({
    items: list,
    activeId: cursor || id,
    onSelect: setCursor,
    onOpen: (r) => select(r.id),
    onClose: () => select(""),
    disabled: create || paseoOpen,
  });

  const save = async (v: Record<string, unknown>) => {
    await api("tracks" + (create ? "" : "/" + id), create ? "POST" : "PATCH", v);
    if (!create && (id.startsWith("fs-int-") || id.startsWith("fs-ext-"))) {
      report("已保存并同步回写飞书总控台 Base");
    }
    modal(false);
    select("");
    refresh();
  };

  const groupKeyFor = (r: Row): string => {
    const m = parseMeta(r.meta_json);
    if (tab === "external") {
      return m.stage || states[r.status] || "其他";
    }
    if (r.status === "archived") return "已终止 / 归档";
    return m.feishu_domain || r.domain.replace(/^内部\s*·\s*/, "") || "未分组";
  };

  const groups: [string, Row[]][] = [];
  const gMap = new Map<string, Row[]>();
  for (const r of list) {
    const k = groupKeyFor(r);
    if (!gMap.has(k)) {
      const arr: Row[] = [];
      gMap.set(k, arr);
      groups.push([k, arr]);
    }
    gMap.get(k)!.push(r);
  }

  const renderDDL = (r: Row) => {
    const diff = daysDiffFromToday(r.ddl);
    const m = parseMeta(r.meta_json);
    const actDiff = daysDiffFromToday(m.last_active);
    const staleDays = actDiff !== null && actDiff < 0 ? -actDiff : null;
    return (
      <div className="metricStack">
        {r.ddl ? (
          <code
            className={
              "nowrap" +
              (diff !== null && diff < 0 && r.status !== "archived" && r.status !== "done"
                ? " ddlOverdue"
                : diff !== null && diff <= 3 && r.status !== "archived" && r.status !== "done"
                  ? " ddlSoon"
                  : "")
            }
          >
            {r.ddl.slice(5)}
            {diff !== null && r.status !== "archived" && r.status !== "done"
              ? diff < 0
                ? ` (逾${-diff}天)`
                : diff === 0
                  ? " (今日)"
                  : diff <= 7
                    ? ` (${diff}天后)`
                    : ""
              : ""}
          </code>
        ) : (
          <code className="nowrap">—</code>
        )}
        {m.last_active && (
          <small className={staleDays && staleDays >= 7 ? "warn" : ""}>
            活跃 {m.last_active.slice(5)}
            {staleDays && staleDays >= 7 ? ` · 停滞${staleDays}天` : ""}
          </small>
        )}
      </div>
    );
  };

  const renderInternalTable = (items: Row[]) => (
    <DataTable
      heads={[
        "优先级",
        "主线名称 / 负责人",
        "当前状态",
        "最新进展与实测指标",
        "核心卡点与跨部门依赖",
        "DDL / 活跃",
        "待办",
      ]}
      colClasses={["nowrap", "", "nowrap", "", "", "numCol", "numCol"]}
      className="tblTracks"
      data={items}
      active={cursor || id}
      choose={(r) => {
        setCursor(r.id);
        select(r.id);
      }}
      render={(r) => {
        const m = parseMeta(r.meta_json);
        const stLabel = m.feishu_status || states[r.status] || r.status;
        return [
          <Badge tone={prioTone(r.priority)}>{r.priority}</Badge>,
          <>
            <strong>{r.title}</strong>
            <small className="clamp1" title={r.owner}>
              {r.owner}
            </small>
          </>,
          <Badge tone={statusTone(stLabel)}>{stLabel}</Badge>,
          <span className="clamp2" title={r.summary_metric}>
            {r.summary_metric || "—"}
          </span>,
          <span className="clamp2" title={r.blocker}>
            {r.blocker || "—"}
          </span>,
          renderDDL(r),
          <code className="nowrap">{r.open_tasks_count || 0}</code>,
        ];
      }}
    />
  );

  const renderExternalTable = (items: Row[]) => (
    <DataTable
      heads={[
        "优先级",
        "主体名称 / 关系类型",
        "推进阶段",
        "球权",
        "最新进展与判断",
        "核心场景与对方关键人",
        "跟进 / 活跃",
      ]}
      colClasses={["nowrap", "", "nowrap", "nowrap", "", "", "numCol"]}
      className="tblPartners"
      data={items}
      active={cursor || id}
      choose={(r) => {
        setCursor(r.id);
        select(r.id);
      }}
      render={(r) => {
        const m = parseMeta(r.meta_json);
        const stage = m.stage || states[r.status] || "推进中";
        const ball = m.ball || "—";
        const rels =
          m.relation_types && m.relation_types.length
            ? m.relation_types.join(" · ")
            : r.domain.replace(/^对外\s*·\s*/, "");
        return [
          <Badge tone={prioTone(r.priority)}>{r.priority}</Badge>,
          <>
            <strong>{r.title}</strong>
            <small className="clamp1">{rels}</small>
          </>,
          <Badge tone={statusTone(stage)}>{stage}</Badge>,
          <Badge tone={ballTone(ball)}>{ball}</Badge>,
          <span className="clamp2" title={r.summary_metric}>
            {r.summary_metric || "—"}
          </span>,
          <>
            <span className="clamp1" title={r.blocker}>
              {r.blocker || "—"}
            </span>
            {m.contacts && (
              <small className="clamp1" title={m.contacts}>
                关键人：{m.contacts}
              </small>
            )}
          </>,
          renderDDL(r),
        ];
      }}
    />
  );

  return (
    <>
      {/* Top Risk KPI Strip */}
      <div className="kpiRow">
        <button
          type="button"
          className={"kpiCard" + (riskFilter === "p0" ? " active" : "")}
          onClick={() => {
            setTab("internal");
            setRiskFilter(riskFilter === "p0" ? "" : "p0");
          }}
        >
          <small>内部 P0 冲刺主线</small>
          <strong className="kpiRed">{p0Active}</strong>
        </button>
        <button
          type="button"
          className={"kpiCard" + (riskFilter === "blocked" ? " active" : "")}
          onClick={() =>
            setRiskFilter(riskFilter === "blocked" ? "" : "blocked")
          }
        >
          <small>受阻 / 风险 / 待核实</small>
          <strong className="kpiAmber">{blockedCount}</strong>
        </button>
        <button
          type="button"
          className={"kpiCard" + (riskFilter === "ddl" ? " active" : "")}
          onClick={() => setRiskFilter(riskFilter === "ddl" ? "" : "ddl")}
        >
          <small>已逾期 / 3 天内 DDL</small>
          <strong className="kpiRed">{urgentDdlCount}</strong>
        </button>
        <button
          type="button"
          className={"kpiCard" + (riskFilter === "ball_me" ? " active" : "")}
          onClick={() => {
            setTab("external");
            setRiskFilter(riskFilter === "ball_me" ? "" : "ball_me");
          }}
        >
          <small>对外球在我 / 双方并行</small>
          <strong className="kpiBlue">{extBallMeCount}</strong>
        </button>
      </div>

      <FilterBar>
        <Tabs
          values={
            externalTracks.length > 0
              ? {
                  internal: `内部研发主线 (${internalTracks.length})`,
                  external: `对外合作台账 (${externalTracks.length})`,
                }
              : { internal: `全部主线 (${tracks.length})` }
          }
          value={tab}
          onChange={(v) => {
            setTab(v as "internal" | "external");
            setRiskFilter("");
          }}
        />
        <Tabs
          values={{ grouped: "分组视图", flat: "扁平全表", kanban: "分栏看板" }}
          value={groupBy}
          onChange={setGroupBy}
        />
        {riskFilter && (
          <Button className="ghost" onClick={() => setRiskFilter("")}>
            清除筛选 ×
          </Button>
        )}
        <label className="search">
          <Search size={13} />
          <input
            placeholder="搜索主线 / 客户 / 关键人 / 卡点"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </label>
        <div className="actions" style={{ margin: 0, marginLeft: "auto" }}>
          <CollectButton name="cockpit" label="刷新增量总控台" />
          <Button onClick={() => modal(true)}>＋ 新建主线</Button>
        </div>
      </FilterBar>

      {groupBy === "kanban" ? (
        <div className="kanban">
          {Object.entries(states).map(([k, l]) => (
            <section key={k}>
              <h3>
                {l} ({list.filter((r) => r.status === k).length})
              </h3>
              {list
                .filter((r) => r.status === k)
                .map((r) => {
                  const m = parseMeta(r.meta_json);
                  return (
                    <button
                      className="item"
                      key={r.id}
                      onClick={() => select(r.id)}
                    >
                      <div className="inline">
                        <Badge tone={prioTone(r.priority)}>{r.priority}</Badge>
                        {m.ball && <Badge tone={ballTone(m.ball)}>{m.ball}</Badge>}
                      </div>
                      <strong>{r.title}</strong>
                      <small className="clamp2">{r.summary_metric}</small>
                      <small>{r.ddl || m.feishu_domain || r.domain}</small>
                    </button>
                  );
                })}
            </section>
          ))}
        </div>
      ) : groupBy === "grouped" && groups.length > 1 ? (
        <div className="boardGroups">
          {groups.map(([gName, items]) => (
            <details key={gName} className="boardGroup" open={gName !== "已终止 / 归档" && gName !== "暂缓/归档"}>
              <summary>
                <strong>{gName}</strong>
                <Badge>{items.length}</Badge>
              </summary>
              {tab === "external"
                ? renderExternalTable(items)
                : renderInternalTable(items)}
            </details>
          ))}
        </div>
      ) : tab === "external" ? (
        renderExternalTable(list)
      ) : (
        renderInternalTable(list)
      )}

      {create && (
        <Modal title="新建主线" close={() => modal(false)}>
          <Form fields={internalFields} submit={save} />
        </Modal>
      )}
      {row && !create && (
        <Drawer title={row.title} close={() => select("")}>
          <div className="drawerSummary">
            <div className="inline">
              <Badge tone={prioTone(row.priority)}>
                {rowMeta.feishu_priority || row.priority}
              </Badge>
              <Badge
                tone={statusTone(
                  rowMeta.feishu_status || rowMeta.stage || states[row.status] || "",
                )}
              >
                {rowMeta.feishu_status || rowMeta.stage || states[row.status]}
              </Badge>
              {rowMeta.ball && (
                <Badge tone={ballTone(rowMeta.ball)}>球：{rowMeta.ball}</Badge>
              )}
              {row.ddl && <code>DDL {row.ddl}</code>}
              {rowMeta.last_active && (
                <small>最近活跃 {rowMeta.last_active}</small>
              )}
              {row.updated_at && (
                <small title={row.updated_at}>
                  收集于 {formatShortTime(row.updated_at)}
                </small>
              )}
            </div>
            {rowMeta.contacts && (
              <p>
                <strong>对方关键人：</strong>
                {rowMeta.contacts}
              </p>
            )}
            <p>
              <strong>{isRowExternal ? "我方对接：" : "负责人："}</strong>
              {row.owner}
            </p>
            {(String(row.id).startsWith("fs-int-") ||
              String(row.id).startsWith("fs-ext-")) && (
              <small className="syncHint">
                修改并点击下方「保存」将自动实时回写至飞书总控台 Base 对应记录
              </small>
            )}
          </div>
          <div className="actions">
            <Button className="primary" onClick={() => setPaseoOpen(true)}>
              派发到 Paseo
            </Button>
            {parseRows(row.links_json)
              .filter((l) => /^https?:\/\//.test(String(l.url || "")))
              .slice(0, 3)
              .map((l, idx) => (
                <a
                  key={idx}
                  className="extLink"
                  href={String(l.url)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <span>{String(l.label || "查看链接")}</span>
                  <ExternalLink size={12} />
                </a>
              ))}
          </div>
          <Form
            key={id}
            initial={row}
            fields={isRowExternal ? externalFields : internalFields}
            submit={save}
          />
          {(
            [
              [tasks, "关联任务", "/tasks", "title"],
              [studies, "关联研究", "/research", "dataset_task"],
            ] as [Row[], string, string, string][]
          ).map(([rs, l, p, k]) => {
            const matched = rs.filter((r) => r.track_id === id);
            if (!matched.length) return null;
            return (
              <section key={l}>
                <h3>
                  {l} ({matched.length})
                </h3>
                {matched.map((r) => (
                  <button
                    className="item"
                    key={r.id}
                    onClick={() => go(p, r.id)}
                  >
                    {r[k]}
                  </button>
                ))}
              </section>
            );
          })}
        </Drawer>
      )}
      {row && paseoOpen && (
        <PaseoDispatchModal
          initial={{
            title: row.title,
            cwd: row.repo_path || "",
            prompt: `主线：${row.title}\n最新进展：${row.summary_metric || ""}\n核心卡点：${row.blocker || ""}`,
          }}
          close={() => setPaseoOpen(false)}
        />
      )}
    </>
  );
}
