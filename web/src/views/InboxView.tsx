import { useEffect, useMemo, useState } from "react";
import {
  Archive,
  BookOpen,
  CheckSquare,
  ExternalLink,
  LayoutGrid,
  List,
  Plus,
  Search,
  Send,
  Sparkles,
} from "lucide-react";
import { act, api, go, refresh, rows, selected, useData } from "../api/client";
import { formatShortTime } from "../api/time.mjs";
import {
  Badge,
  Button,
  CollectButton,
  EmptyState,
  FilterBar,
  Form,
  Modal,
  PaseoDispatchModal,
  SelectMenu,
  Tabs,
  useListKeyboard,
} from "../components/ui";

const sources = {
  "": "全部来源",
  feishu: "飞书",
  wechat: "微信",
  local_ai: "本机 AI 对话",
  github: "集群 / GitHub",
  recording: "录音妙记",
  manual: "手动",
};

const kindMeta: Record<string, { label: string; cls: string }> = {
  decision: { label: "关键决策", cls: "k-decision" },
  todo: { label: "待办推进", cls: "k-todo" },
  question: { label: "待确认问题", cls: "k-question" },
  event: { label: "日程会议", cls: "k-event" },
  digest: { label: "进展简报", cls: "k-digest" },
  announcement: { label: "团队公告", cls: "k-announcement" },
  resource: { label: "资料文档", cls: "k-resource" },
  topic: { label: "研发讨论", cls: "k-topic" },
  note: { label: "原始消息", cls: "k-note" },
};

const kindTabs: Record<string, string> = {
  "": "全部卡片",
  todo: "待办",
  decision: "决策",
  question: "问题",
  event: "日程",
  digest: "进展/简报",
  topic: "讨论",
  resource: "资料",
};

const triageOpts = {
  "": "全部状态",
  unread: "未处理",
  converted: "已转任务",
  archived: "已归档",
};

const prioOpts = {
  "": "全部优先级",
  P0: "P0 紧急",
  P1: "P1 重点",
  P2: "P2 常规",
  P3: "P3 背景",
};

function parseTags(raw: unknown): string[] {
  if (Array.isArray(raw)) return raw.map(String).filter(Boolean);
  if (typeof raw === "string" && raw.trim().startsWith("[")) {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.map(String).filter(Boolean) : [];
    } catch {
      return [];
    }
  }
  return [];
}

function parseMeta(raw: unknown): Record<string, any> {
  if (raw && typeof raw === "object") return raw as Record<string, any>;
  if (typeof raw === "string" && raw.trim().startsWith("{")) {
    try {
      return JSON.parse(raw);
    } catch {
      return {};
    }
  }
  return {};
}

function inferKind(r: any): string {
  if (r.kind && kindMeta[r.kind] && (r.kind !== "note" || !r.ai_organized)) {
    return r.kind;
  }
  const sk = String(r.source_key || "");
  if (sk.startsWith("contabo-auto:") || sk.startsWith("infohub:intact:")) return "digest";
  if (sk.startsWith("infohub:event:")) return "event";
  const t = String(r.topic || "");
  if (t.includes("决策")) return "decision";
  if (t.includes("待办")) return "todo";
  if (t.includes("问题")) return "question";
  if (t.includes("日程") || t.includes("会议")) return "event";
  if (t.includes("简报") || t.includes("集群") || t.includes("巡检")) return "digest";
  if (t.includes("资料") || t.includes("文档")) return "resource";
  if (sk.startsWith("infohub:unit:")) return "topic";
  return "note";
}

function isAiCard(r: any): boolean {
  if (Number(r.ai_organized) === 1) return true;
  const sk = String(r.source_key || "");
  return (
    sk.startsWith("infohub:unit:") ||
    sk.startsWith("infohub:intact:") ||
    sk.startsWith("infohub:event:") ||
    sk.startsWith("contabo-auto:") ||
    r.source === "recording"
  );
}

export default function InboxView() {
  const [source, setSource] = useState(""),
    [kind, setKind] = useState(""),
    [priority, setPriority] = useState(""),
    [aiOnly, setAiOnly] = useState(true),
    [viewMode, setViewMode] = useState<"cards" | "list">("cards"),
    [q, search] = useState(""),
    [qDebounced, setQDebounced] = useState(""),
    [triage, filter] = useState("unread"),
    [id, select] = useState(selected()),
    [add, modal] = useState(false),
    [paseoOpen, setPaseoOpen] = useState(false);

  useEffect(() => {
    const t = window.setTimeout(() => setQDebounced(q.trim()), 220);
    return () => clearTimeout(t);
  }, [q]);

  const rawItems = rows(
    "inbox?" +
      new URLSearchParams({
        source,
        q: qDebounced,
        triage_status: triage,
        ...(aiOnly ? { ai_organized: "1" } : {}),
        compact: "1",
        limit: aiOnly ? "220" : "250",
      }),
  );

  const items = useMemo(() => {
    const prioRank: Record<string, number> = { P0: 0, P1: 1, P2: 2, P3: 3 };
    return rawItems
      .map((r: any) => ({
        ...r,
        _kind: inferKind(r),
        _ai: isAiCard(r),
        _prio: r.priority || "P2",
        _tags: parseTags(r.tags_json),
        _meta: parseMeta(r.meta_json),
      }))
      .filter((r: any) => {
        if (aiOnly && !r._ai) return false;
        if (kind && r._kind !== kind) return false;
        if (priority && r._prio !== priority) return false;
        return true;
      })
      .sort((a: any, b: any) => {
        const pa = prioRank[a._prio] ?? 2;
        const pb = prioRank[b._prio] ?? 2;
        if (pa !== pb && (pa <= 1 || pb <= 1)) return pa - pb;
        return String(b.occurred_at || "").localeCompare(String(a.occurred_at || ""));
      });
  }, [rawItems, aiOnly, kind, priority]);

  const item = items.find((r: any) => r.id === id) || items[0];
  const fullItem = useData<any>(item?.id ? "inbox/" + item.id : "", null);
  const fullBody = (fullItem && fullItem.id === item?.id ? fullItem.body : item?.body) || "";
  const topics = [...new Set(items.map((r: any) => r.topic))];

  useListKeyboard({
    items,
    activeId: item?.id || "",
    onSelect: select,
    disabled: add || paseoOpen,
  });

  useEffect(() => {
    if (add || paseoOpen || !item) return;
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.metaKey || e.ctrlKey || e.altKey) {
        return;
      }
      const k = e.key.toLowerCase();
      if (k === "e") {
        e.preventDefault();
        void act(() => api("inbox/" + item.id, "PATCH", { triage_status: "archived" }));
      } else if (k === "t") {
        e.preventDefault();
        void act(async () => {
          const t = await api("inbox/" + item.id + "/convert-task", "POST", {
            priority: item._prio === "P3" ? "P2" : item._prio,
          });
          go("/tasks", t.id);
        });
      } else if (k === "p") {
        e.preventDefault();
        setPaseoOpen(true);
      } else if (k === "l") {
        e.preventDefault();
        void saveToLearn(item);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [add, paseoOpen, item]);

  const convertToTask = (target: any) =>
    act(async () => {
      const t = await api("inbox/" + target.id + "/convert-task", "POST", {
        priority: target._prio === "P3" ? "P2" : target._prio,
      });
      go("/tasks", t.id);
    });

  const saveToLearn = (target: any) =>
    act(async () => {
      const text = `${target.title || ""} ${target.digest || ""} ${target.channel || ""}`.toLowerCase();
      let category = "emerging";
      let gapFocus = "待归类学习";
      if (/\b(rl|ppo|grpo|sac|mbrl|bptt|td-?mpc|dreamer|mdp|bellman|reinforcement)\b|强化学习|策略优化/.test(text)) {
        category = "rl";
        gapFocus = "强化学习与策略优化";
      } else if (/\b(wbc|mpc|ik|kinematics|dynamics|mujoco|isaac|sim2real|locomotion|humanoid|torque|actuator|cad|pcb)\b|运控|运动控制|全身控制|硬件|灵巧手/.test(text)) {
        category = "control";
        gapFocus = "运控、仿真与硬件";
      } else if (/\b(diffusion|flow matching|transformer|linear algebra|probability|math|course|mit|lecture|textbook|paper)\b|基础|数学|教材|课程/.test(text)) {
        category = "foundation";
        gapFocus = "基础理论与课程";
      } else if (/\b(claude|codex|mcp|skill|harness|benchmark|eval|agent sdk|openclaw|tool)\b|工程|工具|框架/.test(text)) {
        category = "tool";
        gapFocus = "工程实践与工具";
      }
      const bodyText = (fullItem && fullItem.id === target.id ? fullItem.body : target.body) || "";
      const res = await api("learn/ingest", "POST", {
        items: [
          {
            source: target.source || "manual",
            source_key: `inbox:${target.id}`,
            title: target.title || "未命名学习项",
            summary: target.digest || bodyText.slice(0, 260),
            notes: bodyText,
            url: target.url || "",
            category,
            gap_focus: gapFocus,
            priority: target._prio === "P3" ? "P2" : target._prio || "P1",
            channel: target.channel || target.topic || "",
            sender: target.sender || "",
            occurred_at: target.occurred_at || "",
            tags: target._tags || [],
          },
        ],
      });
      const firstId = res?.ids?.[0] || "";
      go("/learn", firstId);
    });

  const archiveItem = (target: any) =>
    act(() =>
      api("inbox/" + target.id, "PATCH", {
        triage_status: "archived",
      }),
    );

  return (
    <>
      <FilterBar>
        <CollectButton name="infohub" label="刷新增量并 AI 整理" />
        <Tabs values={kindTabs} value={kind} onChange={setKind} />
        <SelectMenu
          label="来源"
          value={source}
          onChange={setSource}
          options={sources}
        />
        <SelectMenu
          label="优先级"
          value={priority}
          onChange={setPriority}
          options={prioOpts}
        />
        <SelectMenu
          label="状态"
          value={triage}
          onChange={filter}
          options={triageOpts}
        />
        <Button
          className={aiOnly ? "primary" : ""}
          onClick={() => setAiOnly((v) => !v)}
          title="仅显示 InfoHub / 云端 Agent 整理出的结构化信息卡片"
        >
          <Sparkles size={13} />
          {aiOnly ? "仅看信息卡片" : "含原始消息"}
        </Button>
        <div className="viewToggle" role="group" aria-label="视图切换">
          <button
            className={viewMode === "cards" ? "active" : ""}
            onClick={() => setViewMode("cards")}
            title="InfoHub 信息卡片墙"
          >
            <LayoutGrid size={13} />
          </button>
          <button
            className={viewMode === "list" ? "active" : ""}
            onClick={() => setViewMode("list")}
            title="按主题分组列表"
          >
            <List size={13} />
          </button>
        </div>
        <label className="search">
          <Search size={13} />
          <input
            placeholder="搜索信息卡片"
            value={q}
            onChange={(e) => search(e.target.value)}
          />
        </label>
        <Button onClick={() => modal(true)}>
          <Plus size={14} />
          手动录入
        </Button>
      </FilterBar>

      <div className={viewMode === "cards" ? "inboxDeckLayout" : "masterDetail"}>
        {viewMode === "cards" ? (
          <div className="infoCardGrid">
            {items.map((r: any) => {
              const km = kindMeta[r._kind] || kindMeta.note;
              const active = item?.id === r.id;
              const evCount = Number(r._meta?.evidence_count || 0);
              return (
                <article
                  key={r.id}
                  data-row-id={r.id}
                  className={`infoCard ${active ? "selected" : ""} prio-${r._prio}`}
                  onClick={() => select(r.id)}
                >
                  <div className="infoCardHead">
                    <span className={`prioDot dot-${r._prio}`} title={r._prio} />
                    <span className={`kindPill ${km.cls}`}>{km.label}</span>
                    {(r._prio === "P0" || r._prio === "P1") && (
                      <span className={`prioPill prio-${r._prio}`}>{r._prio}</span>
                    )}
                    {r._ai && (
                      <span className="aiChip" title="InfoHub / Agent 结构化整理">
                        <Sparkles size={10} /> AI
                      </span>
                    )}
                    <time className="cardTime" title={r.occurred_at}>
                      {formatShortTime(r.occurred_at)}
                    </time>
                  </div>
                  <h3 className="infoCardTitle">{r.title}</h3>
                  {r.digest && <p className="infoCardDigest">{r.digest}</p>}
                  <div className="infoCardMeta">
                    <span className="srcChip">
                      {sources[r.source as keyof typeof sources] || r.source} · {r.channel || r.topic}
                    </span>
                    {evCount > 1 && <span className="evChip">{evCount} 条原文</span>}
                    {r._tags.slice(0, 3).map((t: string) => (
                      <span className="tagChip" key={t}>
                        #{t}
                      </span>
                    ))}
                  </div>
                  <div
                    className="infoCardActions"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <button
                      className="cardActBtn"
                      onClick={() => convertToTask(r)}
                      title="转为待办任务"
                    >
                      <CheckSquare size={12} /> 转任务
                    </button>
                    <button
                      className="cardActBtn"
                      onClick={() => saveToLearn(r)}
                      title="收入学习待学清单"
                    >
                      <BookOpen size={12} /> 存学习
                    </button>
                    <button
                      className="cardActBtn"
                      onClick={() => {
                        select(r.id);
                        setPaseoOpen(true);
                      }}
                      title="派发给 Paseo Agent 处理"
                    >
                      <Send size={12} /> Paseo
                    </button>
                    <button
                      className="cardActBtn muted"
                      onClick={() => archiveItem(r)}
                      title="归档卡片"
                    >
                      <Archive size={12} /> 归档
                    </button>
                  </div>
                </article>
              );
            })}
            {!items.length && (
              <EmptyState>
                当前筛选下没有匹配的信息卡片（可切换「含原始消息」或调整类型）
              </EmptyState>
            )}
          </div>
        ) : (
          <div className="feed">
            {topics.map((t, idx) => {
              const topicItems = items.filter((r: any) => r.topic === t);
              return (
                <details key={t} open={idx < 5 || Boolean(q)}>
                  <summary>
                    {t} ({topicItems.length})
                  </summary>
                  {topicItems.map((r: any) => (
                    <button
                      className={"item " + (item?.id === r.id ? "selected" : "")}
                      key={r.id}
                      data-row-id={r.id}
                      onClick={() => select(r.id)}
                    >
                      <small>
                        {sources[r.source as keyof typeof sources]} · {r.sender} ·{" "}
                        <time title={r.occurred_at}>
                          {formatShortTime(r.occurred_at)}
                        </time>
                      </small>
                      <strong>{r.title}</strong>
                      <small>{r.digest}</small>
                    </button>
                  ))}
                </details>
              );
            })}
            {!items.length && <EmptyState>没有匹配的信息</EmptyState>}
          </div>
        )}

        {item && (
          <article className="inspector infoInspector">
            <div className="infoCardHead">
              <span className={`kindPill ${(kindMeta[item._kind] || kindMeta.note).cls}`}>
                {(kindMeta[item._kind] || kindMeta.note).label}
              </span>
              <span className={`prioPill prio-${item._prio}`}>{item._prio}</span>
              <Badge>{item.channel || item.topic}</Badge>
            </div>
            <h2>{item.title}</h2>
            <small>
              {sources[item.source as keyof typeof sources] || item.source} · {item.sender} ·{" "}
              <time title={item.occurred_at}>
                {formatShortTime(item.occurred_at)}
              </time>
              {item.ingested_at && (
                <>
                  {" · 收集于 "}
                  <time title={item.ingested_at}>
                    {formatShortTime(item.ingested_at)}
                  </time>
                </>
              )}
              {item._meta?.evidence_count > 0 && ` · 聚合 ${item._meta.evidence_count} 条原文`}
            </small>
            {item._tags.length > 0 && (
              <div className="infoCardMeta" style={{ marginTop: 8 }}>
                {item._tags.map((t: string) => (
                  <span className="tagChip" key={t}>
                    #{t}
                  </span>
                ))}
              </div>
            )}
            {item.digest && <blockquote>{item.digest}</blockquote>}
            <p className="infoBodyPre">{fullBody || "加载正文中…"}</p>
            {/^https?:\/\//.test(item.url) && (
              <a
                className="extLink"
                href={item.url}
                target="_blank"
                rel="noreferrer"
              >
                <span>打开原始消息</span>
                <ExternalLink size={12} />
              </a>
            )}
            <div className="actions">
              <Button className="primary" onClick={() => setPaseoOpen(true)}>
                派发到 Paseo
              </Button>
              <Button onClick={() => saveToLearn(item)}>
                <BookOpen size={13} /> 存入学习栏
              </Button>
              <Button onClick={() => convertToTask(item)}>转为待办任务</Button>
              <Button onClick={() => archiveItem(item)}>归档</Button>
            </div>
            <div className="triageShortcutBar">
              <span><kbd>j</kbd>/<kbd>k</kbd> 切换</span>
              <span><kbd>l</kbd> 存学习</span>
              <span><kbd>e</kbd> 归档</span>
              <span><kbd>t</kbd> 转任务</span>
              <span><kbd>p</kbd> 派发 Paseo</span>
            </div>
          </article>
        )}
      </div>

      {paseoOpen && item && (
        <PaseoDispatchModal
          initial={{
            title: item.title,
            prompt: `${item.title}\n\n${item.digest || ""}\n\n${fullBody || ""}`.trim(),
            inbox_id: item.id,
          }}
          close={() => setPaseoOpen(false)}
        />
      )}
      {add && (
        <Modal title="手动录入" close={() => modal(false)}>
          <Form
            fields={[
              ["title", "标题"],
              ["topic", "主题"],
              ["body", "正文", "long"],
              ["url", "来源链接"],
            ]}
            submit={async (v) => {
              await api("ingest", "POST", {
                items: [
                  {
                    ...v,
                    source: "manual",
                    kind: "note",
                    priority: "P1",
                    ai_organized: 1,
                    source_key: crypto.randomUUID(),
                  },
                ],
              });
              modal(false);
              refresh();
            }}
          />
        </Modal>
      )}
    </>
  );
}
