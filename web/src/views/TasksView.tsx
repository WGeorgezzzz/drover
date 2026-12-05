import { openFor } from "../api/filters.mjs";
import { formatShortTime } from "../api/time.mjs";
import { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  ExternalLink,
  Flame,
  Pin,
} from "lucide-react";
import {
  act,
  api,
  go,
  refresh,
  report,
  rows,
  selected,
  useData,
  type Row,
} from "../api/client";
import {
  Badge,
  Button,
  CollectButton,
  DataTable,
  Drawer,
  FilterBar,
  Form,
  PaseoDispatchModal,
  SelectMenu,
  Tabs,
  options,
  useListKeyboard,
  type Field,
} from "../components/ui";

interface TaskMeta {
  feishu_status?: string;
  feishu_priority?: string;
  feishu_ball?: string;
  last_active?: string;
}

interface CockpitOverview {
  available?: boolean;
  updated_at?: string;
  headline?: string;
  counts_line?: string;
  urgent_ddls?: string[];
  recent_progress?: string[];
  links?: Array<{ label: string; url: string }>;
}

function parseMeta(raw?: string): TaskMeta {
  if (!raw) return {};
  try {
    return JSON.parse(raw) as TaskMeta;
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

const owners = { me: "我", agent: "Agent", other: "他人" };

export default function TasksView() {
  const tasks = rows("tasks"),
    tracks = rows("tracks"),
    overview = useData<CockpitOverview>("cockpit/overview", {});

  const [id, select] = useState(selected()),
    [cursor, setCursor] = useState(selected()),
    [bucketFilter, setBucketFilter] = useState(""),
    [priority, setP] = useState(""),
    [category, setCategory] = useState(""),
    [viewMode, setViewMode] = useState("buckets"),
    [briefOpen, setBriefOpen] = useState(true),
    [title, input] = useState(""),
    [paseoOpen, setPaseoOpen] = useState(false);

  const isOpen = (r: Row) => !["done", "cancelled"].includes(r.status);
  const isOverdueOrToday = (r: Row) => {
    const diff = daysDiffFromToday(r.due_date);
    return diff !== null && diff <= 0;
  };
  const isVerifyOrStale = (r: Row) => {
    const m = parseMeta(r.meta_json);
    if (m.feishu_status === "待核实") return true;
    const actDiff = daysDiffFromToday(m.last_active);
    return (
      r.ball_owner === "other" && actDiff !== null && -actDiff >= 7
    );
  };

  // Compute daily cockpit buckets (matching latest_delta.md exactly)
  const openTasks = tasks.filter(isOpen);
  const overdueMe = openTasks.filter(
    (r) => r.ball_owner === "me" && isOverdueOrToday(r),
  );
  const overdueOther = openTasks.filter(
    (r) => r.ball_owner === "other" && isOverdueOrToday(r),
  );
  const verifyStale = openTasks.filter(isVerifyOrStale);

  const visible = tasks.filter((r) => {
    if (priority && r.priority !== priority) return false;
    if (category && r.category !== category) return false;
    if (!bucketFilter) return true;
    if (bucketFilter === "overdue_me") {
      return isOpen(r) && r.ball_owner === "me" && isOverdueOrToday(r);
    }
    if (bucketFilter === "overdue_other") {
      return isOpen(r) && r.ball_owner === "other" && isOverdueOrToday(r);
    }
    if (bucketFilter === "verify_stale") {
      return isOpen(r) && isVerifyOrStale(r);
    }
    if (bucketFilter === "done") return r.status === "done";
    return openFor(r, bucketFilter);
  });

  const row = tasks.find((r) => r.id === id);

  useListKeyboard({
    items: visible,
    activeId: cursor || id,
    onSelect: setCursor,
    onOpen: (r) => select(r.id),
    onClose: () => select(""),
    disabled: paseoOpen,
  });

  const fields: Field[] = [
    ["title", "任务名称"],
    ["track_id", "关联主线", options(tracks, "title")],
    ["status", "状态", ["todo", "in_progress", "waiting", "done", "cancelled"]],
    ["priority", "优先级", ["P0", "P1", "P2"]],
    ["ball_owner", "责任方", owners],
    ["assignee", "负责人"],
    ["category", "类别", ["internal", "external", "research"]],
    ["next_step", "下一步", "long"],
    ["due_date", "到期日期"],
    ["source_ref", "来源"],
    ["source_url", "来源链接"],
  ];

  const toggleDone = (r: Row) =>
    act(async () => {
      const next = r.status === "done" ? "todo" : "done";
      await api("tasks/" + r.id, "PATCH", { status: next });
      if (String(r.id).startsWith("fs-act-")) {
        report(
          next === "done"
            ? "已标记完成并同步回写飞书总控台 Base"
            : "已恢复未完成并同步回写飞书总控台 Base",
        );
      }
    });

  const renderTaskTable = (items: Row[]) => (
    <DataTable
      heads={[
        "状态",
        "优先级",
        "任务 / 下一步",
        "关联主线 / 负责人",
        "球权",
        "到期 / 停滞",
        "来源",
      ]}
      className="tblTasks"
      colClasses={[
        "nowrap",
        "nowrap",
        "",
        "",
        "nowrap",
        "numCol",
        "nowrap",
      ]}
      data={items}
      active={cursor || id}
      choose={(r) => {
        setCursor(r.id);
        select(r.id);
      }}
      render={(r) => {
        const m = parseMeta(r.meta_json);
        const diff = daysDiffFromToday(r.due_date);
        const actDiff = daysDiffFromToday(m.last_active);
        const staleDays = actDiff !== null && actDiff < 0 ? -actDiff : null;
        const ballLabel =
          m.feishu_ball || owners[r.ball_owner as keyof typeof owners] || "我";
        return [
          <input
            type="checkbox"
            aria-label="完成任务"
            checked={r.status === "done"}
            onClick={(e) => e.stopPropagation()}
            onChange={() => toggleDone(r)}
          />,
          <Badge tone={r.priority === "P0" ? "red" : r.priority === "P1" ? "amber" : ""}>
            {r.priority}
          </Badge>,
          <div className="taskText">
            <strong>{r.title}</strong>
            <small className="clamp1" title={r.next_step}>
              {r.next_step}
            </small>
          </div>,
          <>
            <span className="clamp1" title={r.track_title}>
              {r.track_title || "—"}
            </span>
            {r.assignee && (
              <small className="clamp1" title={r.assignee}>
                {r.assignee}
              </small>
            )}
          </>,
          <Badge
            tone={
              r.ball_owner === "me"
                ? "red"
                : r.ball_owner === "agent"
                  ? "blue"
                  : "amber"
            }
          >
            {ballLabel}
          </Badge>,
          <div className="metricStack">
            <code
              className={
                "nowrap" +
                (isOpen(r) && diff !== null && diff < 0
                  ? " ddlOverdue"
                  : isOpen(r) && diff === 0
                    ? " ddlSoon"
                    : "")
              }
            >
              {r.due_date ? r.due_date.slice(5) : "—"}
              {isOpen(r) && diff !== null
                ? diff < 0
                  ? ` (逾${-diff}天)`
                  : diff === 0
                    ? " (今日)"
                    : ""
                : ""}
            </code>
            {m.feishu_status === "待核实" ? (
              <small className="warn">待核实</small>
            ) : (
              staleDays &&
              staleDays >= 7 &&
              isOpen(r) && <small className="warn">停滞{staleDays}天</small>
            )}
          </div>,
          typeof r.source_ref === "string" &&
          r.source_ref.startsWith("paseo:") ? (
            <Badge tone="blue">Paseo</Badge>
          ) : r.source_type === "feishu" ? (
            <Badge>飞书</Badge>
          ) : r.source_type === "research" ? (
            <Badge tone="blue">科研</Badge>
          ) : r.source_type === "manual" ? (
            <Badge>自建</Badge>
          ) : (
            "—"
          ),
        ];
      }}
    />
  );

  // Build daily patrol buckets for visible tasks
  const seenIds = new Set<string>();
  const take = (pred: (r: Row) => boolean) => {
    const out: Row[] = [];
    for (const r of visible) {
      if (!seenIds.has(r.id) && pred(r)) {
        seenIds.add(r.id);
        out.push(r);
      }
    }
    return out;
  };
  const bOverdueMe = take(
    (r) => isOpen(r) && r.ball_owner === "me" && isOverdueOrToday(r),
  );
  const bOverdueOther = take(
    (r) => isOpen(r) && r.ball_owner === "other" && isOverdueOrToday(r),
  );
  const bVerify = take((r) => isOpen(r) && isVerifyOrStale(r));
  const bActive = take(isOpen);
  const bDone = take((r) => !isOpen(r));

  const buckets: Array<{
    key: string;
    label: string;
    tone: string;
    items: Row[];
    defaultOpen: boolean;
  }> = [
    {
      key: "overdue_me",
      label: "🔥 今日到期 / 已逾期（球在我手里 / 共同推进）",
      tone: "red",
      items: bOverdueMe,
      defaultOpen: true,
    },
    {
      key: "overdue_other",
      label: "⏳ 到期待催办（球在同事 / 对方）",
      tone: "amber",
      items: bOverdueOther,
      defaultOpen: true,
    },
    {
      key: "verify",
      label: "❓ 待核实清理 & ⚠️ 超 7 天未动",
      tone: "amber",
      items: bVerify,
      defaultOpen: true,
    },
    {
      key: "active",
      label: "📋 正常推进 & Agent 执行中",
      tone: "blue",
      items: bActive,
      defaultOpen: true,
    },
    {
      key: "done",
      label: "✅ 已完成 / 已搁置",
      tone: "",
      items: bDone,
      defaultOpen: bucketFilter === "done",
    },
  ];

  return (
    <>
      {/* Daily Cockpit KPI Row */}
      <div className="kpiRow">
        <button
          type="button"
          className={"kpiCard" + (bucketFilter === "" ? " active" : "")}
          onClick={() => setBucketFilter("")}
        >
          <small>未闭环推进事项</small>
          <strong>{openTasks.length}</strong>
        </button>
        <button
          type="button"
          className={"kpiCard" + (bucketFilter === "overdue_me" ? " active" : "")}
          onClick={() =>
            setBucketFilter(bucketFilter === "overdue_me" ? "" : "overdue_me")
          }
        >
          <small>🔥 我方逾期 / 今日到期</small>
          <strong className="kpiRed">{overdueMe.length}</strong>
        </button>
        <button
          type="button"
          className={
            "kpiCard" + (bucketFilter === "overdue_other" ? " active" : "")
          }
          onClick={() =>
            setBucketFilter(
              bucketFilter === "overdue_other" ? "" : "overdue_other",
            )
          }
        >
          <small>⏳ 到期待催办（同事/对方）</small>
          <strong className="kpiAmber">{overdueOther.length}</strong>
        </button>
        <button
          type="button"
          className={
            "kpiCard" + (bucketFilter === "verify_stale" ? " active" : "")
          }
          onClick={() =>
            setBucketFilter(
              bucketFilter === "verify_stale" ? "" : "verify_stale",
            )
          }
        >
          <small>❓ 待核实 / 超 7 天未动</small>
          <strong className="kpiAmber">{verifyStale.length}</strong>
        </button>
      </div>

      {/* Collapsible Daily Patrol Brief (from latest_daily_summary.md) */}
      {overview.available && (
        <section className="cockpitBrief">
          <div className="cockpitBriefHead">
            <button
              type="button"
              className="foldToggle"
              onClick={() => setBriefOpen((v) => !v)}
            >
              {briefOpen ? (
                <ChevronDown size={14} />
              ) : (
                <ChevronRight size={14} />
              )}
              <strong>{overview.headline || "每日总控台巡检简报"}</strong>
              {overview.updated_at && (
                <small>更新于 {formatShortTime(overview.updated_at)}</small>
              )}
            </button>
            <div className="inline">
              {(overview.links || []).map((l, i) => (
                <a
                  key={i}
                  className="extLink"
                  href={l.url}
                  target="_blank"
                  rel="noreferrer"
                >
                  <span>{l.label}</span>
                  <ExternalLink size={11} />
                </a>
              ))}
            </div>
          </div>
          {briefOpen && (
            <>
              <div className="cockpitBriefGrid">
                <div className="briefCol">
                  <h4>
                    <Flame size={13} /> 紧迫 DDL / 今日必办
                  </h4>
                  {(overview.urgent_ddls || []).length > 0 ? (
                    <ul>
                      {(overview.urgent_ddls || []).map((line, i) => (
                        <li key={i}>{line}</li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mutedText briefEmpty">
                      本次巡检未单列紧迫 DDL，逾期与今日到期事项见下方分组。
                    </p>
                  )}
                </div>
                <div className="briefCol">
                  <h4>
                    <Pin size={13} /> 最新进展 / 增量
                  </h4>
                  {(overview.recent_progress || []).length > 0 ? (
                    <ul>
                      {(overview.recent_progress || []).map((line, i) => (
                        <li key={i}>{line}</li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mutedText briefEmpty">暂无新增进展摘要。</p>
                  )}
                </div>
              </div>
              {overview.counts_line && (
                <p className="mutedText" style={{ margin: "8px 0 0", fontSize: 12 }}>
                  {overview.counts_line}
                </p>
              )}
            </>
          )}
        </section>
      )}

      <FilterBar>
        <Tabs
          value={bucketFilter}
          onChange={setBucketFilter}
          values={{
            "": "全部",
            me: "待我处理",
            agent: "Agent 执行中",
            other: "等待他人",
            done: "已完成",
          }}
        />
        <Tabs
          value={viewMode}
          onChange={setViewMode}
          values={{ buckets: "巡检分桶", flat: "平铺列表" }}
        />
        <SelectMenu
          label="优先级"
          value={priority}
          onChange={setP}
          options={{ "": "全部优先级", P0: "P0", P1: "P1", P2: "P2" }}
        />
        <SelectMenu
          label="类别"
          value={category}
          onChange={setCategory}
          options={{
            "": "全部类别",
            internal: "内部研发",
            external: "对外合作",
            research: "科研实验",
          }}
        />
        <div className="actions" style={{ margin: 0, marginLeft: "auto" }}>
          <CollectButton name="cockpit" label="刷新增量飞书待办" />
        </div>
      </FilterBar>

      <form
        className="quick"
        onSubmit={(e) => {
          e.preventDefault();
          if (title.trim())
            void act(async () => {
              await api("tasks", "POST", { title: title.trim() });
              input("");
            });
        }}
      >
        <input
          autoFocus={location.search.includes("new=1")}
          aria-label="新任务名称"
          placeholder="输入任务名称…"
          value={title}
          onChange={(e) => input(e.target.value)}
        />
        <Button disabled={!title.trim()}>＋ 快速新建任务</Button>
      </form>

      {viewMode === "buckets" && !bucketFilter ? (
        <div className="boardGroups">
          {buckets
            .filter((b) => b.items.length > 0)
            .map((b) => (
              <details
                key={b.key}
                className="boardGroup"
                open={b.defaultOpen}
              >
                <summary>
                  <strong>{b.label}</strong>
                  <Badge tone={b.tone}>{b.items.length}</Badge>
                </summary>
                {renderTaskTable(b.items)}
              </details>
            ))}
        </div>
      ) : (
        renderTaskTable(visible)
      )}

      {row && (
        <Drawer title={row.title} close={() => select("")}>
          {row.updated_at && (
            <small title={row.updated_at} style={{ marginBottom: 6, display: "block" }}>
              记录收集于 {formatShortTime(row.updated_at)}
            </small>
          )}
          {String(row.id).startsWith("fs-act-") && (
            <small className="syncHint" style={{ marginBottom: 8, display: "block" }}>
              此事项关联飞书总控台 Base：勾选完成或保存修改将自动实时回写至飞书原记录
            </small>
          )}
          <div className="actions">
            <Button className="primary" onClick={() => setPaseoOpen(true)}>
              派发到 Paseo
            </Button>
            {typeof row.source_ref === "string" &&
              row.source_ref.startsWith("paseo:") && (
                <Button onClick={() => go("/")}>打开 Paseo 工作台</Button>
              )}
            {/^https?:\/\//.test(row.source_url) && (
              <a
                className="extLink"
                href={row.source_url}
                target="_blank"
                rel="noreferrer"
              >
                查看来源
              </a>
            )}
          </div>
          <Form
            key={row.id}
            fields={fields}
            initial={row}
            submit={async (v) => {
              await api("tasks/" + id, "PATCH", v);
              if (String(id).startsWith("fs-act-")) {
                report("已保存并同步回写飞书总控台 Base");
              }
              select("");
              refresh();
            }}
          />
        </Drawer>
      )}
      {row && paseoOpen && (
        <PaseoDispatchModal
          initial={{
            title: row.title,
            prompt: `${row.title}\n${row.next_step || ""}`.trim(),
            task_id: row.id,
          }}
          close={() => setPaseoOpen(false)}
        />
      )}
    </>
  );
}
