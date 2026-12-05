import { useEffect, useMemo, useState } from "react";
import {
  Archive,
  BookMarked,
  BookOpen,
  CheckCircle2,
  ExternalLink,
  Play,
  Plus,
  Save,
  Search,
  Send,
  Sparkles,
  Trash2,
} from "lucide-react";
import { act, api, refresh, rows, selected, useData } from "../api/client";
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

const categoryMeta: Record<string, { label: string; cls: string }> = {
  foundation: { label: "基础与数学", cls: "cat-foundation" },
  rl: { label: "强化学习", cls: "cat-rl" },
  control: { label: "运控与硬件", cls: "cat-control" },
  emerging: { label: "新兴前沿", cls: "cat-emerging" },
  tool: { label: "工具与避坑", cls: "cat-tool" },
};

const categoryTabs: Record<string, string> = {
  "": "全部缺口",
  foundation: "基础与数学",
  rl: "强化学习",
  control: "运控与硬件",
  emerging: "新兴前沿",
  tool: "工具与避坑",
};

const categoryFormOpts: Record<string, string> = {
  foundation: "基础与数学（数学/优化/生成模型）",
  rl: "强化学习（RL/MBRL/BPTT）",
  control: "运控与硬件（WBC/控制论/Sim2Real/制造）",
  emerging: "新兴前沿（JEPA/WAM/Agentic/RSI）",
  tool: "工具与避坑（Infra/效率/安全）",
};

const statusOpts: Record<string, string> = {
  active: "待学 + 学习中",
  to_learn: "待学习",
  learning: "学习中",
  learned: "已掌握",
  archived: "已归档",
  "": "全部状态",
};

const itemStatusOpts: Record<string, string> = {
  to_learn: "待学习",
  learning: "学习中",
  learned: "已掌握",
  archived: "已归档",
};

const statusLabel: Record<string, { label: string; tone: "neutral" | "blue" | "green" | "amber" }> = {
  to_learn: { label: "待学习", tone: "amber" },
  learning: { label: "学习中", tone: "blue" },
  learned: { label: "已掌握", tone: "green" },
  archived: { label: "已归档", tone: "neutral" },
};

const sourceOpts: Record<string, string> = {
  "": "全部来源",
  shanqiao: "山樵Q",
  wechat: "微信群 / 私聊",
  feishu: "飞书",
  local_ai: "本机 AI 对话",
  manual: "手动 / 课程",
};

const prioOpts: Record<string, string> = {
  "": "全部优先级",
  P0: "P0 优先补课",
  P1: "P1 重点学习",
  P2: "P2 备查视野",
};

const itemPrioOpts: Record<string, string> = {
  P0: "P0 优先补课",
  P1: "P1 重点学习",
  P2: "P2 备查视野",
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

function isOpenableUrl(u: unknown): boolean {
  const s = String(u || "").trim();
  return /^https?:\/\//.test(s) || s.startsWith("/learn-docs/");
}

function nextStatus(cur: string): string {
  if (cur === "to_learn") return "learning";
  if (cur === "learning") return "learned";
  return "to_learn";
}

export default function LearnView() {
  const [category, setCategory] = useState(""),
    [statusFilter, setStatusFilter] = useState("active"),
    [source, setSource] = useState(""),
    [priority, setPriority] = useState(""),
    [spotlight, setSpotlight] = useState<"" | "xly" | "shanqiao">(""),
    [q, setQ] = useState(""),
    [qDebounced, setQDebounced] = useState(""),
    [id, select] = useState(selected()),
    [addOpen, setAddOpen] = useState(false),
    [paseoOpen, setPaseoOpen] = useState(false),
    [noteDraft, setNoteDraft] = useState(""),
    [noteDirty, setNoteDirty] = useState(false);

  useEffect(() => {
    const t = window.setTimeout(() => setQDebounced(q.trim()), 200);
    return () => clearTimeout(t);
  }, [q]);

  const queryStr = useMemo(() => {
    const params = new URLSearchParams({ limit: "600" });
    if (qDebounced) params.set("q", qDebounced);
    if (category) params.set("category", category);
    if (source) params.set("source", source);
    if (priority) params.set("priority", priority);
    if (statusFilter && statusFilter !== "active") params.set("status", statusFilter);
    return "learn?" + params.toString();
  }, [qDebounced, category, source, priority, statusFilter]);

  const rawItems = rows(queryStr);
  // Separate lightweight fetch for global gap stats
  const allActive = rows("learn?limit=800");

  const stats = useMemo(() => {
    const s = {
      to_learn: 0,
      learning: 0,
      learned: 0,
      foundation: 0,
      rl: 0,
      control: 0,
      emerging: 0,
      tool: 0,
      xly: 0,
      shanqiao: 0,
    };
    for (const r of allActive) {
      const st = r.status || "to_learn";
      if (st === "to_learn") s.to_learn++;
      else if (st === "learning") s.learning++;
      else if (st === "learned") s.learned++;
      if (st === "to_learn" || st === "learning") {
        const cat = r.category || "emerging";
        if (cat in s) (s as any)[cat]++;
      }
      if (String(r.sender || "").includes("徐灵昀") || String(r.tags_json || "").includes("徐灵昀")) {
        s.xly++;
      }
      if (r.source === "shanqiao" || String(r.channel || "").includes("山樵Q")) {
        s.shanqiao++;
      }
    }
    return s;
  }, [allActive]);

  const items = useMemo(() => {
    const prioRank: Record<string, number> = { P0: 0, P1: 1, P2: 2 };
    const statusRank: Record<string, number> = { learning: 0, to_learn: 1, learned: 2, archived: 3 };
    return rawItems
      .map((r: any) => ({
        ...r,
        _tags: parseTags(r.tags_json),
        _meta: parseMeta(r.meta_json),
        _cat: categoryMeta[r.category] ? r.category : "emerging",
        _prio: r.priority || "P1",
        _status: r.status || "to_learn",
      }))
      .filter((r: any) => {
        if (statusFilter === "active" && r._status !== "to_learn" && r._status !== "learning") {
          return false;
        }
        if (spotlight === "xly") {
          const isXly =
            String(r.sender || "").includes("徐灵昀") ||
            r._tags.some((t: string) => t.includes("徐灵昀"));
          if (!isXly) return false;
        } else if (spotlight === "shanqiao") {
          if (r.source !== "shanqiao" && !String(r.channel || "").includes("山樵Q")) {
            return false;
          }
        }
        return true;
      })
      .sort((a: any, b: any) => {
        const sr = (statusRank[a._status] ?? 1) - (statusRank[b._status] ?? 1);
        if (sr !== 0) return sr;
        const pr = (prioRank[a._prio] ?? 1) - (prioRank[b._prio] ?? 1);
        if (pr !== 0) return pr;
        return String(b.occurred_at || "").localeCompare(String(a.occurred_at || ""));
      });
  }, [rawItems, statusFilter, spotlight]);

  const item = items.find((r: any) => r.id === id) || items[0];
  const fullItem = useData<any>(item?.id ? "learn/" + item.id : "", null);
  const activeItem = fullItem && fullItem.id === item?.id ? { ...item, ...fullItem } : item;

  useEffect(() => {
    setNoteDraft(activeItem?.notes || "");
    setNoteDirty(false);
  }, [activeItem?.id, activeItem?.notes]);

  useListKeyboard({
    items,
    activeId: item?.id || "",
    onSelect: select,
    disabled: addOpen || paseoOpen,
  });

  const patchItem = (target: any, patch: Record<string, unknown>, markEdited = false) =>
    act(async () => {
      const payload: Record<string, unknown> = { ...patch };
      if (markEdited) {
        const meta = { ...parseMeta(target.meta_json), user_edited: true };
        payload.meta_json = JSON.stringify(meta);
      }
      await api("learn/" + target.id, "PATCH", payload);
    });

  useEffect(() => {
    if (addOpen || paseoOpen || !activeItem) return;
    const onKey = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName || "";
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.metaKey || e.ctrlKey || e.altKey) {
        return;
      }
      const k = e.key.toLowerCase();
      if (k === "s") {
        e.preventDefault();
        void patchItem(activeItem, { status: nextStatus(activeItem._status) }, true);
      } else if (k === "e") {
        e.preventDefault();
        void patchItem(activeItem, { status: "archived" }, true);
      } else if (k === "p") {
        e.preventDefault();
        setPaseoOpen(true);
      } else if (k === "o" && isOpenableUrl(activeItem.url)) {
        e.preventDefault();
        window.open(activeItem.url, "_blank", "noopener,noreferrer");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [addOpen, paseoOpen, activeItem]);

  const extraUrls: Array<{ label: string; url: string }> = useMemo(() => {
    const raw = activeItem?._meta?.extra_urls;
    if (!Array.isArray(raw)) return [];
    const out: Array<{ label: string; url: string }> = [];
    for (const u of raw) {
      if (typeof u === "string" && /^https?:\/\//.test(u)) {
        try {
          const parsed = new URL(u);
          out.push({ label: parsed.hostname.replace(/^www\./, ""), url: u });
        } catch {
          out.push({ label: "关联链接", url: u });
        }
      } else if (u && typeof u === "object" && /^https?:\/\//.test(String(u.url || ""))) {
        out.push({ label: String(u.label || "关联链接"), url: String(u.url) });
      }
    }
    return out;
  }, [activeItem]);

  return (
    <>
      <div className="learnStatsBar">
        <div className="learnStatGroup">
          <button
            className={`learnStatPill ${statusFilter === "to_learn" ? "active" : ""}`}
            onClick={() => setStatusFilter("to_learn")}
          >
            <span className="prioDot dot-P1" />
            待学习 <strong className="numCol">{stats.to_learn}</strong>
          </button>
          <button
            className={`learnStatPill ${statusFilter === "learning" ? "active" : ""}`}
            onClick={() => setStatusFilter("learning")}
          >
            <span className="prioDot dot-P2" />
            学习中 <strong className="numCol">{stats.learning}</strong>
          </button>
          <button
            className={`learnStatPill ${statusFilter === "learned" ? "active" : ""}`}
            onClick={() => setStatusFilter("learned")}
          >
            <span className="prioDot dot-done" />
            已掌握 <strong className="numCol">{stats.learned}</strong>
          </button>
        </div>
        <div className="learnStatGroup">
          <span className="learnStatHint">待补缺口：</span>
          {(["foundation", "rl", "control", "emerging", "tool"] as const).map((k) => (
            <button
              key={k}
              className={`learnGapChip ${categoryMeta[k].cls} ${category === k ? "active" : ""}`}
              onClick={() => setCategory(category === k ? "" : k)}
            >
              {categoryMeta[k].label} <span className="numCol">{(stats as any)[k]}</span>
            </button>
          ))}
        </div>
      </div>

      <FilterBar>
        <CollectButton name="learn" label="采集新资料" />
        <Tabs values={categoryTabs} value={category} onChange={setCategory} />
        <Button
          className={spotlight === "xly" ? "primary" : ""}
          onClick={() => setSpotlight((v) => (v === "xly" ? "" : "xly"))}
          title="仅看徐灵昀推荐的课程、论文与技术洞见"
        >
          <Sparkles size={13} />
          徐灵昀 ({stats.xly})
        </Button>
        <Button
          className={spotlight === "shanqiao" ? "primary" : ""}
          onClick={() => setSpotlight((v) => (v === "shanqiao" ? "" : "shanqiao"))}
          title="仅看发给山樵Q的收藏与笔记"
        >
          <BookMarked size={13} />
          山樵Q ({stats.shanqiao})
        </Button>
        <SelectMenu
          label="状态"
          value={statusFilter}
          onChange={setStatusFilter}
          options={statusOpts}
        />
        <SelectMenu
          label="来源"
          value={source}
          onChange={setSource}
          options={sourceOpts}
        />
        <SelectMenu
          label="优先级"
          value={priority}
          onChange={setPriority}
          options={prioOpts}
        />
        <label className="search">
          <Search size={13} />
          <input
            placeholder="搜索待学资料…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </label>
        <Button className="primary" onClick={() => setAddOpen(true)}>
          <Plus size={14} />
          添加待学
        </Button>
      </FilterBar>

      <div className="inboxDeckLayout">
        <div className="infoCardGrid">
          {items.map((r: any) => {
            const cm = categoryMeta[r._cat] || categoryMeta.emerging;
            const st = statusLabel[r._status] || statusLabel.to_learn;
            const active = item?.id === r.id;
            const mentions = Number(r._meta?.mention_count || 0);
            return (
              <article
                key={r.id}
                data-row-id={r.id}
                className={`infoCard ${active ? "selected" : ""} prio-${r._prio} ${
                  r._status === "learned" ? "learnDoneCard" : ""
                }`}
                onClick={() => select(r.id)}
              >
                <div className="infoCardHead">
                  <span className={`kindPill ${cm.cls}`}>{cm.label}</span>
                  {r.gap_focus && <span className="gapPill">{r.gap_focus}</span>}
                  {(r._prio === "P0" || r._prio === "P1") && (
                    <span className={`prioPill prio-${r._prio}`}>{r._prio}</span>
                  )}
                  <Badge tone={st.tone}>{st.label}</Badge>
                  <time className="cardTime" title={r.occurred_at}>
                    {formatShortTime(r.occurred_at)}
                  </time>
                </div>
                <h3 className="infoCardTitle">{r.title}</h3>
                {r.summary && <p className="infoCardDigest">{r.summary}</p>}
                <div className="infoCardMeta">
                  <span className="srcChip">
                    {[
                      ...new Set(
                        [sourceOpts[r.source] || r.source, r.channel, r.sender]
                          .map((s) => String(s || "").trim())
                          .filter(Boolean),
                      ),
                    ].join(" · ")}
                  </span>
                  {mentions > 1 && <span className="evChip">{mentions} 次提及</span>}
                  {r._tags.slice(0, 3).map((t: string) => (
                    <span className="tagChip" key={t}>
                      #{t}
                    </span>
                  ))}
                </div>
                <div className="infoCardActions" onClick={(e) => e.stopPropagation()}>
                  {r._status === "to_learn" ? (
                    <button
                      className="cardActBtn"
                      onClick={() => patchItem(r, { status: "learning" }, true)}
                      title="标记为学习中"
                    >
                      <Play size={12} /> 开始学
                    </button>
                  ) : r._status === "learning" ? (
                    <button
                      className="cardActBtn"
                      onClick={() => patchItem(r, { status: "learned" }, true)}
                      title="标记为已掌握"
                    >
                      <CheckCircle2 size={12} /> 已掌握
                    </button>
                  ) : (
                    <button
                      className="cardActBtn"
                      onClick={() => patchItem(r, { status: "to_learn" }, true)}
                      title="重新放回待学习"
                    >
                      <BookOpen size={12} /> 重学
                    </button>
                  )}
                  <button
                    className="cardActBtn"
                    onClick={() => {
                      select(r.id);
                      setPaseoOpen(true);
                    }}
                    title="派发给 Paseo Agent 做精读拆解"
                  >
                    <Send size={12} /> Paseo 精读
                  </button>
                  {isOpenableUrl(r.url) && (
                    <a
                      className="cardActBtn"
                      href={r.url}
                      target="_blank"
                      rel="noreferrer"
                      title={String(r.url).startsWith("/learn-docs/") ? "在新标签页打开互动图解 HTML" : "打开原文链接"}
                    >
                      <ExternalLink size={12} /> {String(r.url).startsWith("/learn-docs/") ? "打开图解" : "原文"}
                    </a>
                  )}
                  {r._status !== "archived" && (
                    <button
                      className="cardActBtn muted"
                      onClick={() => patchItem(r, { status: "archived" }, true)}
                      title="归档"
                    >
                      <Archive size={12} /> 归档
                    </button>
                  )}
                </div>
              </article>
            );
          })}
          {!items.length && (
            <EmptyState>
              当前筛选下暂无待学习资料（可切换状态/分类，或点击「采集新资料」/「添加待学」）
            </EmptyState>
          )}
        </div>

        {activeItem && (
          <article className="inspector infoInspector">
            <div className="infoCardHead">
              <span className={`kindPill ${(categoryMeta[activeItem._cat] || categoryMeta.emerging).cls}`}>
                {(categoryMeta[activeItem._cat] || categoryMeta.emerging).label}
              </span>
              {activeItem.gap_focus && <span className="gapPill">{activeItem.gap_focus}</span>}
              <span className={`prioPill prio-${activeItem._prio}`}>{activeItem._prio}</span>
              <Badge tone={(statusLabel[activeItem._status] || statusLabel.to_learn).tone}>
                {(statusLabel[activeItem._status] || statusLabel.to_learn).label}
              </Badge>
            </div>

            <h2>{activeItem.title}</h2>
            <small>
              {sourceOpts[activeItem.source] || activeItem.source}
              {activeItem.channel ? ` · ${activeItem.channel}` : ""}
              {activeItem.sender ? ` · 推荐人：${activeItem.sender}` : ""} ·{" "}
              <time title={activeItem.occurred_at}>
                {formatShortTime(activeItem.occurred_at)}
              </time>
              {activeItem.ingested_at && (
                <>
                  {" · 收集于 "}
                  <time title={activeItem.ingested_at}>
                    {formatShortTime(activeItem.ingested_at)}
                  </time>
                </>
              )}
            </small>

            <div className="learnQuickControls">
              <SelectMenu
                label="学习状态"
                value={activeItem._status}
                onChange={(v) => patchItem(activeItem, { status: v }, true)}
                options={itemStatusOpts}
              />
              <SelectMenu
                label="优先级"
                value={activeItem._prio}
                onChange={(v) => patchItem(activeItem, { priority: v }, true)}
                options={itemPrioOpts}
              />
              <SelectMenu
                label="缺口分类"
                value={activeItem._cat}
                onChange={(v) => patchItem(activeItem, { category: v }, true)}
                options={categoryFormOpts}
              />
            </div>

            {activeItem._tags.length > 0 && (
              <div className="infoCardMeta" style={{ marginTop: 8 }}>
                {activeItem._tags.map((t: string) => (
                  <span className="tagChip" key={t}>
                    #{t}
                  </span>
                ))}
              </div>
            )}

            {activeItem.summary && <blockquote>{activeItem.summary}</blockquote>}

            {(isOpenableUrl(activeItem.url) || extraUrls.length > 0) && (
              <div className="learnLinkRow">
                {isOpenableUrl(activeItem.url) && (
                  <a
                    className="extLink"
                    href={activeItem.url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <span>{String(activeItem.url).startsWith("/learn-docs/") ? "打开互动图解 HTML 页面" : "打开主链接"}</span>
                    <ExternalLink size={12} />
                  </a>
                )}
                {extraUrls.map((u, idx) => (
                  <a
                    key={idx}
                    className="extLink"
                    href={u.url}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <span>{u.label || `附链 ${idx + 1}`}</span>
                    <ExternalLink size={12} />
                  </a>
                ))}
              </div>
            )}

            <div className="learnNoteBox">
              <div className="learnNoteHead">
                <span>背景 / 群友评价 / 学习笔记</span>
                {noteDirty && (
                  <Button
                    className="primary"
                    onClick={() =>
                      patchItem(activeItem, { notes: noteDraft }, true).then(() =>
                        setNoteDirty(false),
                      )
                    }
                  >
                    <Save size={12} /> 保存笔记
                  </Button>
                )}
              </div>
              <textarea
                rows={7}
                value={noteDraft}
                placeholder="记录核心原理、公式直觉、与当前项目的对照、或踩坑总结…"
                onChange={(e) => {
                  setNoteDraft(e.target.value);
                  setNoteDirty(true);
                }}
              />
            </div>

            <div className="actions">
              <Button className="primary" onClick={() => setPaseoOpen(true)}>
                <Send size={13} /> 派发 Paseo 精读拆解
              </Button>
              {activeItem._status !== "learned" && (
                <Button onClick={() => patchItem(activeItem, { status: "learned" }, true)}>
                  <CheckCircle2 size={13} /> 标为已掌握
                </Button>
              )}
              <Button
                className="ghost"
                onClick={() => {
                  if (confirm(`确定删除「${activeItem.title}」吗？`)) {
                    void act(() => api("learn/" + activeItem.id, "DELETE"));
                  }
                }}
              >
                <Trash2 size={13} /> 删除
              </Button>
            </div>

            <div className="triageShortcutBar">
              <span><kbd>j</kbd>/<kbd>k</kbd> 切换</span>
              <span><kbd>s</kbd> 推进状态</span>
              <span><kbd>o</kbd> 打开链接</span>
              <span><kbd>p</kbd> 派发 Paseo</span>
              <span><kbd>e</kbd> 归档</span>
            </div>
          </article>
        )}
      </div>

      {paseoOpen && activeItem && (
        <PaseoDispatchModal
          initial={{
            title: `精读学习 · ${activeItem.title}`,
            prompt: [
              `请帮我精读并拆解这项学习资料，面向我的知识缺口做中文速通讲义：`,
              `标题：${activeItem.title}`,
              activeItem.gap_focus ? `缺口方向：${activeItem.gap_focus}` : "",
              activeItem.url ? `链接：${activeItem.url}` : "",
              activeItem.summary ? `核心看点：${activeItem.summary}` : "",
              noteDraft ? `已有背景/笔记：\n${noteDraft}` : "",
              `\n请输出：1) 核心直觉与关键公式/机制；2) 相比主流基线的真正差异与局限；3) 能直接复用到我们 INTACT / WAM / RP1 / RPW 项目的具体启发。`,
            ]
              .filter(Boolean)
              .join("\n"),
          }}
          close={() => setPaseoOpen(false)}
        />
      )}

      {addOpen && (
        <Modal title="添加待学习资料" close={() => setAddOpen(false)}>
          <Form
            fields={[
              ["title", "标题"],
              ["url", "链接（arXiv / GitHub / 课程 / 文章）"],
              ["category", "补缺口分类", categoryFormOpts],
              ["gap_focus", "细化主题（如 RL骨架 / 控制论 / 制造万物）"],
              ["priority", "优先级", itemPrioOpts],
              ["sender", "推荐人 / 来源人物（可选）"],
              ["channel", "来源群 / 渠道（可选）"],
              ["summary", "一句话核心看点"],
              ["notes", "详细背景 / 学习目标", "long"],
            ]}
            initial={{ category: category || "foundation", priority: "P1", source: "manual" }}
            label="加入待学清单"
            submit={async (v) => {
              const keySeed = String(v.url || v.title || crypto.randomUUID()).trim();
              await api("learn/ingest", "POST", {
                items: [
                  {
                    ...v,
                    source: "manual",
                    status: "to_learn",
                    source_key: `manual:${keySeed}`,
                    meta_json: JSON.stringify({ curated: true, user_edited: true }),
                  },
                ],
              });
              setAddOpen(false);
              refresh();
            }}
          />
        </Modal>
      )}
    </>
  );
}
