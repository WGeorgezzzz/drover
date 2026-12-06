import { useEffect, useMemo, useRef, useState } from "react";
import {
  Archive,
  ArrowRightLeft,
  BookOpen,
  CheckCircle2,
  ExternalLink,
  GitFork,
  Layers,
  ListFilter,
  Play,
  Plus,
  Save,
  Search,
  Send,
  ShieldAlert,
  Sparkles,
  Trash2,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import { act, api, refresh, report, rows, selected, useData } from "../api/client";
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

const FALLBACK_CATEGORIES: CategoryStat[] = [
  { slug: "foundation", label: "基础与数学", description: "数学/优化/生成模型", tone: "blue", sort_order: 10, managed_by: "seed", active_blocks: 0, total_blocks: 0, learned_blocks: 0, entry_count: 0 },
  { slug: "rl", label: "强化学习", description: "RL/MBRL/BPTT", tone: "amber", sort_order: 20, managed_by: "seed", active_blocks: 0, total_blocks: 0, learned_blocks: 0, entry_count: 0 },
  { slug: "control", label: "运控与硬件", description: "WBC/灵巧手/Sim2Real/硬件", tone: "green", sort_order: 30, managed_by: "seed", active_blocks: 0, total_blocks: 0, learned_blocks: 0, entry_count: 0 },
  { slug: "emerging", label: "新兴前沿", description: "JEPA/WAM/Agentic/评测", tone: "purple", sort_order: 40, managed_by: "seed", active_blocks: 0, total_blocks: 0, learned_blocks: 0, entry_count: 0 },
  { slug: "tool", label: "工具与避坑", description: "Infra/效率/复现审计", tone: "slate", sort_order: 50, managed_by: "seed", active_blocks: 0, total_blocks: 0, learned_blocks: 0, entry_count: 0 },
];

const categoryToneOpts: Record<string, string> = {
  blue: "蓝色",
  amber: "琥珀",
  green: "翠绿",
  purple: "紫色",
  teal: "青绿",
  rose: "玫红",
  indigo: "靛蓝",
  slate: "石板灰",
};

function toneToClass(tone?: string, slug?: string): string {
  const t = String(tone || "").trim().toLowerCase();
  if (t && t in categoryToneOpts) return `cat-tone-${t}`;
  if (slug && ["foundation", "rl", "control", "emerging", "tool"].includes(slug)) {
    return `cat-${slug}`;
  }
  return "cat-tone-blue";
}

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
  wechat: "微信群 / 私聊",
  feishu: "飞书",
  zhihu: "知乎阅读历史",
  shanqiao: "山樵Q",
  manual: "手动 / 课程",
};

const kindMeta: Record<string, { label: string; cls: string }> = {
  paper: { label: "论文", cls: "kind-paper" },
  repo: { label: "开源", cls: "kind-repo" },
  blog: { label: "博客", cls: "kind-blog" },
  post: { label: "推文", cls: "kind-post" },
  video: { label: "视频", cls: "kind-video" },
  doc: { label: "文档", cls: "kind-doc" },
  article: { label: "网页", cls: "kind-article" },
};

const reviewTabs: Record<string, string> = {
  review_queue: "待审核 / 待确认",
  needs_review: "AI 建议人工确认",
  pending: "待 AI 审核",
  rejected: "已拒绝（可捞回）",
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

type ViewMode = "blocks" | "feed" | "review";

interface PersonStat {
  id?: string;
  name: string;
  aliases?: string[];
  pinned?: boolean;
  pinned_by?: string;
  note?: string;
  sort_order?: number;
  entry_count: number;
  block_count: number;
  avg_score: number;
  quality_index: number;
  latest_at?: string;
}

interface CategoryStat {
  slug: string;
  label: string;
  description?: string;
  tone?: string;
  sort_order?: number;
  managed_by?: string;
  active_blocks: number;
  total_blocks: number;
  learned_blocks?: number;
  entry_count: number;
  gap_focuses?: { name: string; count: number }[];
}

interface PeoplePayload {
  pinned: PersonStat[];
  recommended: PersonStat[];
  all: PersonStat[];
  categories?: CategoryStat[];
  block_counts?: Record<string, number> & {
    to_learn: number;
    learning: number;
    learned: number;
    archived: number;
    active: number;
  };
  entry_counts: {
    accepted: number;
    needs_review: number;
    pending: number;
    rejected: number;
  };
}

interface BlockDraft {
  text: string;
  dirty: boolean;
  version: number;
  baseNotes: string;
  baseUpdatedAt: string;
}

interface LearnMention {
  sender?: string;
  channel?: string;
  source?: string;
  shared_at?: string;
  comment?: string;
}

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

function parseMentions(raw: unknown): LearnMention[] {
  if (Array.isArray(raw)) return raw as LearnMention[];
  if (typeof raw === "string" && raw.trim().startsWith("[")) {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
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
  const [viewMode, setViewMode] = useState<ViewMode>("blocks"),
    [reviewSubTab, setReviewSubTab] = useState("review_queue"),
    [category, setCategory] = useState(""),
    [gapFocus, setGapFocus] = useState(""),
    [statusFilter, setStatusFilter] = useState("active"),
    [source, setSource] = useState(""),
    [priority, setPriority] = useState(""),
    [person, setPerson] = useState(""),
    [tagFilter, setTagFilter] = useState(""),
    [q, setQ] = useState(""),
    [qDebounced, setQDebounced] = useState(""),
    [id, select] = useState(selected()),
    [addOpen, setAddOpen] = useState(false),
    [peopleOpen, setPeopleOpen] = useState(false),
    [categoriesOpen, setCategoriesOpen] = useState(false),
    [newCatSlug, setNewCatSlug] = useState(""),
    [newCatLabel, setNewCatLabel] = useState(""),
    [newCatDesc, setNewCatDesc] = useState(""),
    [newCatTone, setNewCatTone] = useState("indigo"),
    [mergeFromCat, setMergeFromCat] = useState(""),
    [mergeToCat, setMergeToCat] = useState(""),
    [paseoTarget, setPaseoTarget] = useState<any>(null),
    [moveEntry, setMoveEntry] = useState<any>(null),
    [moveTargetBlock, setMoveTargetBlock] = useState(""),
    [moveBlockQuery, setMoveBlockQuery] = useState(""),
    [draftsByBlock, setDraftsByBlock] = useState<Record<string, BlockDraft>>({}),
    [noteSavingId, setNoteSavingId] = useState(""),
    [noteConflict, setNoteConflict] = useState<{ blockId: string; message: string } | null>(null),
    [blockLimit, setBlockLimit] = useState(200),
    [entryLimit, setEntryLimit] = useState(200),
    [busyIds, setBusyIds] = useState<Record<string, boolean>>({}),
    [expandedMentions, setExpandedMentions] = useState<Record<string, boolean>>({}),
    [explicitBlockId, setExplicitBlockId] = useState(""),
    [newPersonName, setNewPersonName] = useState(""),
    [newPersonAliases, setNewPersonAliases] = useState(""),
    [newPersonNote, setNewPersonNote] = useState("");
  const draftsRef = useRef<Record<string, BlockDraft>>({});
  draftsRef.current = draftsByBlock;

  useEffect(() => {
    const t = window.setTimeout(() => setQDebounced(q.trim()), 200);
    return () => clearTimeout(t);
  }, [q]);

  const peopleData = useData<PeoplePayload>("learn/people", {
    pinned: [],
    recommended: [],
    all: [],
    categories: FALLBACK_CATEGORIES,
    entry_counts: { accepted: 0, needs_review: 0, pending: 0, rejected: 0 },
  });

  const dynamicCategories = useMemo<CategoryStat[]>(() => {
    const raw = peopleData.categories;
    return Array.isArray(raw) && raw.length > 0 ? raw : FALLBACK_CATEGORIES;
  }, [peopleData.categories]);

  const categoryMeta = useMemo<Record<string, { label: string; cls: string; description: string; managed_by: string }>>(() => {
    const m: Record<string, { label: string; cls: string; description: string; managed_by: string }> = {};
    for (const c of dynamicCategories) {
      m[c.slug] = {
        label: c.label || c.slug,
        cls: toneToClass(c.tone, c.slug),
        description: c.description || "",
        managed_by: c.managed_by || "ai",
      };
    }
    return m;
  }, [dynamicCategories]);

  const getCategoryMeta = (slug?: string) => {
    const key = String(slug || "").trim() || "emerging";
    return categoryMeta[key] || { label: key, cls: toneToClass("", key), description: "", managed_by: "ai" };
  };

  const visibleCategories = useMemo(() => {
    const nonEmpty = dynamicCategories.filter((c) => c.active_blocks > 0 || c.total_blocks > 0 || c.slug === category);
    return nonEmpty.length > 0 ? nonEmpty : dynamicCategories;
  }, [dynamicCategories, category]);

  const categoryTabs = useMemo<Record<string, string>>(() => {
    const tabs: Record<string, string> = { "": "全部缺口" };
    for (const c of visibleCategories) {
      tabs[c.slug] = c.label || c.slug;
    }
    return tabs;
  }, [visibleCategories]);

  const categoryFormOpts = useMemo<Record<string, string>>(() => {
    const opts: Record<string, string> = {};
    for (const c of dynamicCategories) {
      opts[c.slug] = c.description ? `${c.label}（${c.description}）` : c.label;
    }
    return opts;
  }, [dynamicCategories]);

  const activeCategoryObj = useMemo(
    () => dynamicCategories.find((c) => c.slug === category) || null,
    [dynamicCategories, category],
  );

  const selectCategory = (nextCat: string) => {
    setCategory(nextCat);
    setGapFocus("");
  };

  const blockQueryStr = useMemo(() => {
    const params = new URLSearchParams({ limit: String(blockLimit) });
    if (qDebounced) params.set("q", qDebounced);
    if (category) params.set("category", category);
    if (gapFocus) params.set("gap_focus", gapFocus);
    if (source) params.set("source", source);
    if (priority) params.set("priority", priority);
    if (person) params.set("person", person);
    if (tagFilter) params.set("tag", tagFilter);
    if (statusFilter && statusFilter !== "active") params.set("status", statusFilter);
    return "learn?" + params.toString();
  }, [qDebounced, category, gapFocus, source, priority, person, tagFilter, statusFilter, blockLimit]);

  const entryQueryStr = useMemo(() => {
    const params = new URLSearchParams({ limit: String(entryLimit) });
    params.set("review_status", viewMode === "review" ? reviewSubTab : "accepted");
    if (qDebounced) params.set("q", qDebounced);
    if (source) params.set("source", source);
    if (person) params.set("person", person);
    if (tagFilter) params.set("tag", tagFilter);
    if (category && viewMode === "feed") params.set("category", category);
    return "learn/entries?" + params.toString();
  }, [viewMode, reviewSubTab, qDebounced, source, person, tagFilter, category, entryLimit]);

  const rawBlocks = rows(blockQueryStr);
  const allBlocks = rows("learn?limit=1000");
  const rawEntries = rows(viewMode === "blocks" ? "" : entryQueryStr);

  const stats = useMemo(() => {
    const bc = peopleData.block_counts;
    const s = {
      to_learn: bc?.to_learn ?? 0,
      learning: bc?.learning ?? 0,
      learned: bc?.learned ?? 0,
      foundation: bc?.foundation ?? 0,
      rl: bc?.rl ?? 0,
      control: bc?.control ?? 0,
      emerging: bc?.emerging ?? 0,
      tool: bc?.tool ?? 0,
      activeBlocks: bc?.active ?? 0,
    };
    const tagCounts: Record<string, number> = {};
    for (const r of allBlocks as any[]) {
      if (!bc) {
        const st = r.status || "to_learn";
        if (st === "to_learn") s.to_learn++;
        else if (st === "learning") s.learning++;
        else if (st === "learned") s.learned++;
        if (st === "to_learn" || st === "learning") {
          s.activeBlocks++;
          const cat = r.category || "emerging";
          if (cat in s) (s as any)[cat]++;
        }
      }
      const tags = Array.isArray(r.all_tags) ? r.all_tags : parseTags(r.tags_json);
      for (const tg of tags) {
        if (tg && !tg.endsWith("推荐") && tg !== "山樵Q") {
          tagCounts[tg] = (tagCounts[tg] || 0) + 1;
        }
      }
    }
    const topTags = Object.entries(tagCounts)
      .sort((a, b) => b[1] - a[1])
      .slice(0, 35);
    return { ...s, topTags };
  }, [allBlocks, peopleData.block_counts]);

  const personDropdownOpts = useMemo(() => {
    const opts: Record<string, string> = { "": "全部推荐人" };
    for (const p of peopleData.all || []) {
      const cnt = Math.max(p.block_count || 0, p.entry_count || 0);
      opts[p.name] = `${p.name} (${cnt})`;
    }
    return opts;
  }, [peopleData.all]);

  const tagDropdownOpts = useMemo(() => {
    const opts: Record<string, string> = { "": "全部主题标签" };
    for (const [tg, cnt] of stats.topTags) {
      opts[tg] = `#${tg} (${cnt})`;
    }
    return opts;
  }, [stats.topTags]);

  const items = useMemo(() => {
    const prioRank: Record<string, number> = { P0: 0, P1: 1, P2: 2 };
    const statusRank: Record<string, number> = { learning: 0, to_learn: 1, learned: 2, archived: 3 };
    return (rawBlocks as any[])
      .map((r: any) => ({
        ...r,
        _tags: Array.isArray(r.all_tags) && r.all_tags.length > 0 ? r.all_tags : parseTags(r.tags_json),
        _meta: parseMeta(r.meta_json),
        _cat: String(r.category || "emerging").trim() || "emerging",
        _prio: r.priority || "P1",
        _status: r.status || "to_learn",
        _contributors: Array.isArray(r.contributors) ? r.contributors : [],
        _entryCount: Number(r.entry_count || 0),
        _recentNew: Number(r.recent_new_count || 0),
      }))
      .filter((r: any) => {
        if (statusFilter === "active" && r._status !== "to_learn" && r._status !== "learning") {
          return false;
        }
        return true;
      })
      .sort((a: any, b: any) => {
        const sr = (statusRank[a._status] ?? 1) - (statusRank[b._status] ?? 1);
        if (sr !== 0) return sr;
        const pr = (prioRank[a._prio] ?? 1) - (prioRank[b._prio] ?? 1);
        if (pr !== 0) return pr;
        return String(b.latest_entry_at || b.occurred_at || "").localeCompare(
          String(a.latest_entry_at || a.occurred_at || ""),
        );
      });
  }, [rawBlocks, statusFilter]);

  const matchedInList = items.find((r: any) => r.id === id);
  const targetDetailId = explicitBlockId || matchedInList?.id || items[0]?.id || "";
  const fullItem = useData<any>(viewMode === "blocks" && targetDetailId ? "learn/" + targetDetailId : "", null);
  const item = matchedInList || (explicitBlockId ? null : items[0]);
  const activeItem =
    fullItem && fullItem.id === targetDetailId
      ? {
          ...(item || {}),
          ...fullItem,
          _tags: Array.isArray(fullItem.all_tags) ? fullItem.all_tags : parseTags(fullItem.tags_json),
          _meta: parseMeta(fullItem.meta_json),
          _cat: String(fullItem.category || "emerging").trim() || "emerging",
          _prio: fullItem.priority || "P1",
          _status: fullItem.status || "to_learn",
          _contributors: Array.isArray(fullItem.contributors) ? fullItem.contributors : item?._contributors || [],
        }
      : item;

  const blockEntries: any[] = useMemo(() => {
    return Array.isArray(activeItem?.entries) ? activeItem.entries : [];
  }, [activeItem]);

  // Per-block draft map: switching blocks or background refresh never loses unsaved edits,
  // and stale snapshots never overwrite a freshly saved note baseline.
  const activeBlockId = activeItem?.id || "";
  const activeDraftEntry = activeBlockId ? draftsByBlock[activeBlockId] : undefined;
  const noteDraft = activeDraftEntry ? activeDraftEntry.text : activeItem?.notes || "";
  const noteDirty = !!activeDraftEntry?.dirty;
  const noteSaving = !!activeBlockId && noteSavingId === activeBlockId;

  useEffect(() => {
    if (!activeItem?.id) return;
    const bid = activeItem.id;
    const srvNotes = activeItem.notes || "";
    const srvUpd = String(activeItem.updated_at || "");
    setDraftsByBlock((prev) => {
      const cur = prev[bid];
      if (!cur) {
        return {
          ...prev,
          [bid]: { text: srvNotes, dirty: false, version: 0, baseNotes: srvNotes, baseUpdatedAt: srvUpd },
        };
      }
      // Never revert dirty draft or downgrade to an older snapshot than already-saved baseline
      if (cur.dirty) return prev;
      if (cur.baseUpdatedAt && srvUpd && srvUpd < cur.baseUpdatedAt) return prev;
      if (cur.text === srvNotes && cur.baseUpdatedAt === srvUpd) return prev;
      return {
        ...prev,
        [bid]: { ...cur, text: srvNotes, baseNotes: srvNotes, baseUpdatedAt: srvUpd },
      };
    });
  }, [activeItem?.id, activeItem?.notes, activeItem?.updated_at]);

  useListKeyboard({
    items: viewMode === "blocks" ? items : [],
    activeId: item?.id || "",
    onSelect: (nextId) => {
      setExplicitBlockId("");
      select(nextId);
    },
    disabled: addOpen || !!paseoTarget || peopleOpen || !!moveEntry || viewMode !== "blocks",
  });

  // Never send full meta_json from frontend; let backend atomically merge user_edited
  const patchItem = (target: any, patch: Record<string, unknown>, markEdited = false) =>
    act(async () => {
      const payload: Record<string, unknown> = { ...patch };
      if (markEdited) {
        payload.mark_user_edited = true;
      }
      await api("learn/" + target.id, "PATCH", payload);
    });

  const saveNotes = async (target: any, forceOverwrite = false) => {
    const bid = target?.id;
    if (!bid || noteSavingId === bid) return;
    const snap = draftsRef.current[bid];
    if (!snap) return;
    const savedVersion = snap.version;
    const savedText = snap.text;
    setNoteSavingId(bid);
    setNoteConflict(null);
    try {
      const payload: Record<string, unknown> = {
        notes: savedText,
        mark_user_edited: true,
      };
      if (!forceOverwrite && snap.baseUpdatedAt) {
        payload.expected_updated_at = snap.baseUpdatedAt;
      }
      const res: any = await api("learn/" + bid, "PATCH", payload);
      const nextNotes = typeof res?.notes === "string" ? res.notes : savedText;
      const nextUpd = String(res?.updated_at || "");
      setDraftsByBlock((prev) => {
        const cur = prev[bid];
        if (!cur) return prev;
        if (cur.version === savedVersion) {
          return {
            ...prev,
            [bid]: {
              ...cur,
              text: nextNotes,
              dirty: false,
              baseNotes: nextNotes,
              baseUpdatedAt: nextUpd || cur.baseUpdatedAt,
            },
          };
        }
        // User continued typing while save was in flight: advance baseline only, keep dirty draft
        return {
          ...prev,
          [bid]: { ...cur, baseNotes: nextNotes, baseUpdatedAt: nextUpd || cur.baseUpdatedAt },
        };
      });
      refresh();
    } catch (e: any) {
      const msg = String(e instanceof Error ? e.message : e);
      if (msg.includes("conflict:")) {
        setNoteConflict({ blockId: bid, message: "该知识块已在另一处更新，已保留你的本地草稿。可选择覆盖保存或先放弃草稿刷新。" });
      }
      report(e);
    } finally {
      setNoteSavingId("");
    }
  };

  const withBusy = async (key: string, fn: () => Promise<void>) => {
    if (busyIds[key]) return;
    setBusyIds((prev) => ({ ...prev, [key]: true }));
    try {
      await fn();
    } catch (e) {
      report(e);
    } finally {
      setBusyIds((prev) => {
        const next = { ...prev };
        delete next[key];
        return next;
      });
    }
  };

  // Serialize ALL ownership mutations per entry.id (split / move / review)
  const splitEntryToBlock = (entry: any) =>
    withBusy(`entryOp:${entry.id}`, async () => {
      const res: any = await api(`learn/entries/${entry.id}/split`, "POST", {
        expected_block_id: entry.block_id || "",
        op_id: `${entry.block_id || "none"}:${entry.id}`,
      });
      refresh();
      if (res?.block?.id) {
        setViewMode("blocks");
        setExplicitBlockId(res.block.id);
        select(res.block.id);
      }
    });

  const updateEntry = (entry: any, patch: Record<string, unknown>) =>
    withBusy(`entryOp:${entry.id}`, async () => {
      await api(`learn/entries/${entry.id}`, "PATCH", {
        expected_block_id: entry.block_id || "",
        expected_review_status: entry.review_status || "",
        ...patch,
      });
      refresh();
    });

  const upsertPerson = (payload: Record<string, unknown>) =>
    act(async () => {
      await api("learn/people", "PUT", payload);
    });

  useEffect(() => {
    if (viewMode !== "blocks" || addOpen || !!paseoTarget || peopleOpen || moveEntry || !activeItem) return;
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
        setPaseoTarget(activeItem);
      } else if (k === "o" && isOpenableUrl(activeItem.url)) {
        e.preventDefault();
        window.open(activeItem.url, "_blank", "noopener,noreferrer");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [viewMode, addOpen, paseoTarget, peopleOpen, moveEntry, activeItem]);

  // Fallback extra URLs: trim BEFORE checking protocol, covered set, or migrated_extra_urls
  const legacyExtraUrls: Array<{ label: string; url: string }> = useMemo(() => {
    const raw = activeItem?._meta?.extra_urls;
    if (!Array.isArray(raw)) return [];
    const migratedMap =
      activeItem?._meta?.migrated_extra_urls && typeof activeItem._meta.migrated_extra_urls === "object"
        ? (activeItem._meta.migrated_extra_urls as Record<string, string>)
        : {};
    const trimmedMig = new Set(Object.keys(migratedMap).map((k) => k.trim()));
    const covered = new Set(blockEntries.map((e: any) => String(e.url || "").trim()));
    if (activeItem?.url) covered.add(String(activeItem.url).trim());
    const out: Array<{ label: string; url: string }> = [];
    for (const u of raw) {
      const urlStr = (typeof u === "string" ? u : String(u?.url || "")).trim();
      if (!/^https?:\/\//.test(urlStr) || covered.has(urlStr) || trimmedMig.has(urlStr)) continue;
      if (typeof u === "string") {
        try {
          out.push({ label: new URL(urlStr).hostname.replace(/^www\./, ""), url: urlStr });
        } catch {
          out.push({ label: "关联链接", url: urlStr });
        }
      } else {
        out.push({ label: String(u.label || "关联链接"), url: urlStr });
      }
    }
    return out;
  }, [activeItem, blockEntries]);

  const reviewQueueCount = (peopleData.entry_counts?.needs_review || 0) + (peopleData.entry_counts?.pending || 0);
  const pinnedPeople = peopleData.pinned || [];
  const recommendedPeople = peopleData.recommended || [];

  const blockSelectOptions = useMemo(() => {
    const opts: Record<string, string> = {};
    for (const b of allBlocks as any[]) {
      if (b.status === "archived") continue;
      const cm = getCategoryMeta(b.category).label;
      opts[b.id] = `[${cm}] ${String(b.title || "").slice(0, 48)}`;
    }
    return opts;
  }, [allBlocks, categoryMeta]);

  return (
    <>
      <div className="learnStatsBar">
        <div className="learnStatGroup">
          <div className="learnViewSwitch" role="tablist" aria-label="学习视图切换">
            <button
              className={`learnViewTab ${viewMode === "blocks" ? "active" : ""}`}
              onClick={() => setViewMode("blocks")}
              title="按主题聚合知识块，适合系统补缺口"
            >
              <Layers size={13} />
              知识块 <span className="numCol">{stats.activeBlocks}</span>
            </button>
            <button
              className={`learnViewTab ${viewMode === "feed" ? "active" : ""}`}
              onClick={() => setViewMode("feed")}
              title="按转发时间倒序单开浏览全部已审核通过的新文献"
            >
              <ListFilter size={13} />
              新进文献流 <span className="numCol">{peopleData.entry_counts?.accepted || 0}</span>
            </button>
            <button
              className={`learnViewTab ${viewMode === "review" ? "active" : ""}`}
              onClick={() => setViewMode("review")}
              title="查看 AI 待确认、待审核或已拒绝的候选链接，防止误杀"
            >
              <ShieldAlert size={13} />
              待审候选
              {reviewQueueCount > 0 && <span className="learnWarnBadge">{reviewQueueCount}</span>}
            </button>
          </div>

          {viewMode === "blocks" && (
            <>
              <button
                className={`learnStatPill ${statusFilter === "to_learn" ? "active" : ""}`}
                onClick={() => setStatusFilter(statusFilter === "to_learn" ? "active" : "to_learn")}
              >
                <span className="prioDot dot-P1" />
                待学习 <strong className="numCol">{stats.to_learn}</strong>
              </button>
              <button
                className={`learnStatPill ${statusFilter === "learning" ? "active" : ""}`}
                onClick={() => setStatusFilter(statusFilter === "learning" ? "active" : "learning")}
              >
                <span className="prioDot dot-P2" />
                学习中 <strong className="numCol">{stats.learning}</strong>
              </button>
              <button
                className={`learnStatPill ${statusFilter === "learned" ? "active" : ""}`}
                onClick={() => setStatusFilter(statusFilter === "learned" ? "active" : "learned")}
              >
                <span className="prioDot dot-done" />
                已掌握 <strong className="numCol">{stats.learned}</strong>
              </button>
            </>
          )}
        </div>

        {viewMode !== "review" && (
          <div className="learnStatGroup">
            <span className="learnStatHint">动态分类：</span>
            {visibleCategories.map((c) => (
              <button
                key={c.slug}
                className={`learnGapChip ${toneToClass(c.tone, c.slug)} ${category === c.slug ? "active" : ""}`}
                onClick={() => selectCategory(category === c.slug ? "" : c.slug)}
                title={c.description || `${c.label}：${c.active_blocks} 个待学/学习中知识块 · ${c.entry_count} 篇文献`}
              >
                {c.label} <span className="numCol">{c.active_blocks}</span>
              </button>
            ))}
            <button
              className="learnPersonManageBtn"
              onClick={() => setCategoriesOpen(true)}
              title="查看、调整或合并动态分类（AI 也会随新主题进入自动整理）"
            >
              <Sparkles size={11} />
              管理分类
            </button>
          </div>
        )}
      </div>

      {/* Data-driven person spotlight tabs (additive filter, never hides others by default) */}
      <div className="learnPeopleBar">
        <span className="learnPeopleLabel">
          <Users size={13} /> 人物分栏：
        </span>
        <button
          className={`learnPersonChip ${person === "" ? "active" : ""}`}
          onClick={() => setPerson("")}
        >
          全部人
        </button>
        {pinnedPeople.map((p) => {
          const cnt = viewMode === "blocks" ? p.block_count : p.entry_count;
          return (
            <button
              key={p.name}
              className={`learnPersonChip ${person === p.name ? "active" : ""}`}
              onClick={() => setPerson(person === p.name ? "" : p.name)}
              title={
                [
                  p.note,
                  `已采纳 ${p.entry_count} 篇 · 涉及 ${p.block_count} 个知识块 · 均分 ${p.avg_score}`,
                ]
                  .filter(Boolean)
                  .join(" | ")
              }
            >
              {p.pinned_by === "ai_suggested" && <Sparkles size={11} className="learnAiIcon" />}
              {p.name} <span className="numCol">{cnt}</span>
            </button>
          );
        })}
        {person && !pinnedPeople.some((p) => p.name === person) && (
          <button className="learnPersonChip active" onClick={() => setPerson("")}>
            {person} <X size={11} />
          </button>
        )}
        <button
          className="learnPersonManageBtn"
          onClick={() => setPeopleOpen(true)}
          title="管理人物分栏，查看 AI 推荐的高价值分享者或手动新增标签"
        >
          <UserPlus size={12} />
          管理分栏
          {recommendedPeople.length > 0 && (
            <span className="learnRecDot">+{recommendedPeople.length} 推荐</span>
          )}
        </button>
      </div>

      <FilterBar>
        <CollectButton name="learn" label="采集并审核" />
        {viewMode === "review" ? (
          <Tabs values={reviewTabs} value={reviewSubTab} onChange={setReviewSubTab} />
        ) : (
          <Tabs values={categoryTabs} value={category} onChange={selectCategory} />
        )}
        {viewMode === "blocks" && (
          <>
            <SelectMenu label="状态" value={statusFilter} onChange={setStatusFilter} options={statusOpts} />
            <SelectMenu label="优先级" value={priority} onChange={setPriority} options={prioOpts} />
          </>
        )}
        <SelectMenu label="推荐人" value={person} onChange={setPerson} options={personDropdownOpts} />
        <SelectMenu label="标签" value={tagFilter} onChange={setTagFilter} options={tagDropdownOpts} />
        <SelectMenu label="来源" value={source} onChange={setSource} options={sourceOpts} />
        <label className="search">
          <Search size={13} />
          <input
            placeholder={viewMode === "blocks" ? "搜索知识块或块内文献…" : "搜索文献标题、推荐人、群聊…"}
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
        </label>
        <Button className="primary" onClick={() => setAddOpen(true)}>
          <Plus size={14} />
          添加待学
        </Button>
      </FilterBar>

      {viewMode === "blocks" && activeCategoryObj && (activeCategoryObj.gap_focuses?.length || 0) > 1 && (
        <div className="learnSubTopicBar">
          <span className="learnStatHint">细分子方向：</span>
          <button
            className={`learnPersonChip ${gapFocus === "" ? "active" : ""}`}
            onClick={() => setGapFocus("")}
          >
            全部 ({activeCategoryObj.active_blocks})
          </button>
          {(activeCategoryObj.gap_focuses || []).map((gf) => (
            <button
              key={gf.name}
              className={`learnPersonChip ${gapFocus === gf.name ? "active" : ""}`}
              onClick={() => setGapFocus(gapFocus === gf.name ? "" : gf.name)}
            >
              {gf.name} <span className="numCol">{gf.count}</span>
            </button>
          ))}
        </div>
      )}

      {viewMode === "blocks" ? (
        <div className="inboxDeckLayout">
          <div className="infoCardGrid">
            {items.map((r: any) => {
              const cm = getCategoryMeta(r._cat);
              const st = statusLabel[r._status] || statusLabel.to_learn;
              const active = item?.id === r.id;
              const showTime = r.latest_entry_at || r.occurred_at;
              return (
                <article
                  key={r.id}
                  data-row-id={r.id}
                  className={`infoCard ${active ? "selected" : ""} prio-${r._prio} ${
                    r._status === "learned" ? "learnDoneCard" : ""
                  }`}
                  onClick={() => {
                    setExplicitBlockId("");
                    select(r.id);
                  }}
                >
                  <div className="infoCardHead">
                    <span className={`kindPill ${cm.cls}`}>{cm.label}</span>
                    {r.gap_focus && <span className="gapPill">{r.gap_focus}</span>}
                    {(r._prio === "P0" || r._prio === "P1") && (
                      <span className={`prioPill prio-${r._prio}`}>{r._prio}</span>
                    )}
                    <Badge tone={st.tone}>{st.label}</Badge>
                    {r._recentNew > 0 && (
                      <span className="learnNewPill" title="近 7 天新并入本块的文献数">
                        +{r._recentNew} 新
                      </span>
                    )}
                    <time className="cardTime" title={showTime}>
                      {formatShortTime(showTime)}
                    </time>
                  </div>
                  <h3 className="infoCardTitle">{r.title}</h3>
                  {r.summary && <p className="infoCardDigest">{r.summary}</p>}
                  <div className="infoCardMeta">
                    {r._entryCount > 0 && (
                      <span className="evChip">{r._entryCount} 篇文献</span>
                    )}
                    {r._contributors.length > 0 ? (
                      <span className="srcChip">
                        {r._contributors.slice(0, 4).join(" · ")}
                        {r._contributors.length > 4 ? ` +${r._contributors.length - 4}` : ""}
                      </span>
                    ) : (
                      <span className="srcChip">
                        {[sourceOpts[r.source] || r.source, r.channel, r.sender]
                          .map((s) => String(s || "").trim())
                          .filter(Boolean)
                          .join(" · ")}
                      </span>
                    )}
                    {r._tags.slice(0, 3).map((t: string) => (
                      <button
                        type="button"
                        className={`tagChip clickable ${tagFilter === t ? "active" : ""}`}
                        key={t}
                        onClick={(e) => {
                          e.stopPropagation();
                          setTagFilter(tagFilter === t ? "" : t);
                        }}
                      >
                        #{t}
                      </button>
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
                        setExplicitBlockId("");
                        select(r.id);
                        setPaseoTarget(r);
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
            {items.length >= blockLimit && (
              <div style={{ gridColumn: "1 / -1", textAlign: "center", padding: "8px 0" }}>
                <Button onClick={() => setBlockLimit((n) => n + 200)}>加载更多知识块</Button>
              </div>
            )}
            {!items.length && (
              <EmptyState>
                当前筛选下暂无知识块（可切换人物/标签/状态，或点击「采集并审核」拉取新文献）
              </EmptyState>
            )}
          </div>

          {activeItem && (
            <article className="inspector infoInspector">
              <div className="infoCardHead">
                <span className={`kindPill ${getCategoryMeta(activeItem._cat).cls}`}>
                  {getCategoryMeta(activeItem._cat).label}
                </span>
                {activeItem.gap_focus && <span className="gapPill">{activeItem.gap_focus}</span>}
                <span className={`prioPill prio-${activeItem._prio}`}>{activeItem._prio}</span>
                <Badge tone={(statusLabel[activeItem._status] || statusLabel.to_learn).tone}>
                  {(statusLabel[activeItem._status] || statusLabel.to_learn).label}
                </Badge>
              </div>

              <h2>{activeItem.title}</h2>
              <small>
                {activeItem._contributors?.length > 0
                  ? `贡献人：${activeItem._contributors.join("、")}`
                  : [sourceOpts[activeItem.source] || activeItem.source, activeItem.channel, activeItem.sender]
                      .filter(Boolean)
                      .join(" · ")}
                {" · 更新于 "}
                <time title={activeItem.latest_entry_at || activeItem.occurred_at}>
                  {formatShortTime(activeItem.latest_entry_at || activeItem.occurred_at)}
                </time>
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
                    <button
                      type="button"
                      className={`tagChip clickable ${tagFilter === t ? "active" : ""}`}
                      key={t}
                      onClick={() => setTagFilter(tagFilter === t ? "" : t)}
                    >
                      #{t}
                    </button>
                  ))}
                </div>
              )}

              {activeItem.summary && <blockquote>{activeItem.summary}</blockquote>}

              {/* Structured clustered entries with provenance & split/move */}
              <div className="learnEntriesSection">
                <div className="learnNoteHead">
                  <span>本块聚合文献（{blockEntries.length} 篇）</span>
                  {isOpenableUrl(activeItem.url) && blockEntries.length === 0 && (
                    <a className="extLink" href={activeItem.url} target="_blank" rel="noreferrer">
                      <span>{String(activeItem.url).startsWith("/learn-docs/") ? "打开互动图解" : "打开主链接"}</span>
                      <ExternalLink size={12} />
                    </a>
                  )}
                </div>

                {blockEntries.length > 0 && (
                  <div className="learnEntryList">
                    {blockEntries.map((ent: any) => {
                      const km = kindMeta[ent.kind] || kindMeta.article;
                      const mentions = parseMentions(ent.mentions_json);
                      const score = Number(ent.review_score || 0);
                      return (
                        <div key={ent.id} className="learnEntryRow">
                          <div className="learnEntryHead">
                            <span className={`learnKindTag ${km.cls}`}>{km.label}</span>
                            {score > 0 && <span className="learnScoreTag">{score}分</span>}
                            {isOpenableUrl(ent.url) ? (
                              <a
                                className="learnEntryTitle"
                                href={ent.url}
                                target="_blank"
                                rel="noreferrer"
                                title={ent.url}
                              >
                                {ent.title || ent.url}
                                <ExternalLink size={11} />
                              </a>
                            ) : (
                              <span className="learnEntryTitle">{ent.title}</span>
                            )}
                          </div>
                          {ent.summary && <p className="learnEntrySummary">{ent.summary}</p>}
                          <div className="learnEntryFoot">
                            <div className="learnMentions">
                              {mentions.length > 0 ? (
                                <>
                                  {(expandedMentions[ent.id] ? mentions : mentions.slice(0, 3)).map((m, i) => (
                                    <span key={i} className="learnMentionChip" title={m.comment || ""}>
                                      {m.sender || "群友"}
                                      {m.channel ? ` @ ${m.channel}` : ""}
                                      {m.shared_at ? ` · ${formatShortTime(m.shared_at)}` : ""}
                                    </span>
                                  ))}
                                  {mentions.length > 3 && (
                                    <button
                                      type="button"
                                      className="learnMentionChip clickable"
                                      onClick={() =>
                                        setExpandedMentions((prev) => ({ ...prev, [ent.id]: !prev[ent.id] }))
                                      }
                                    >
                                      {expandedMentions[ent.id] ? "收起" : `展开全部 ${mentions.length} 次转发`}
                                    </button>
                                  )}
                                </>
                              ) : (
                                <span className="learnMentionChip">
                                  {ent.sender || sourceOpts[ent.source] || ent.source}
                                  {ent.channel ? ` @ ${ent.channel}` : ""} · {formatShortTime(ent.occurred_at)}
                                </span>
                              )}
                            </div>
                            <div className="learnEntryActions">
                              {blockEntries.length > 1 && (
                                <button
                                  className="cardActBtn"
                                  disabled={!!busyIds[`entryOp:${ent.id}`]}
                                  onClick={() => void splitEntryToBlock(ent)}
                                  title="将此篇文献拆出成为独立知识块"
                                >
                                  <GitFork size={11} /> {busyIds[`entryOp:${ent.id}`] ? "处理中…" : "拆出单块"}
                                </button>
                              )}
                              <button
                                className="cardActBtn"
                                disabled={!!busyIds[`entryOp:${ent.id}`]}
                                onClick={() => {
                                  setMoveBlockQuery("");
                                  setMoveEntry(ent);
                                  setMoveTargetBlock(activeItem.id);
                                }}
                                title="将该文献移动到另一个知识块"
                              >
                                <ArrowRightLeft size={11} /> 移块
                              </button>
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}

                {legacyExtraUrls.length > 0 && (
                  <div className="learnLinkRow">
                    {legacyExtraUrls.map((u, idx) => (
                      <a key={idx} className="extLink" href={u.url} target="_blank" rel="noreferrer">
                        <span>{u.label || `附链 ${idx + 1}`}</span>
                        <ExternalLink size={12} />
                      </a>
                    ))}
                  </div>
                )}
              </div>

              <div className="learnNoteBox">
                <div className="learnNoteHead">
                  <span>背景 / 群友评价 / 学习笔记</span>
                  {noteDirty && (
                    <div style={{ display: "inline-flex", gap: 6 }}>
                      {noteConflict?.blockId === activeItem.id && (
                        <Button
                          className="ghost"
                          onClick={() => {
                            setNoteConflict(null);
                            setDraftsByBlock((prev) => {
                              const next = { ...prev };
                              delete next[activeItem.id];
                              return next;
                            });
                            refresh();
                          }}
                        >
                          放弃草稿刷新
                        </Button>
                      )}
                      <Button
                        className="primary"
                        disabled={noteSaving}
                        onClick={() => void saveNotes(activeItem, noteConflict?.blockId === activeItem.id)}
                      >
                        <Save size={12} />{" "}
                        {noteSaving
                          ? "保存中…"
                          : noteConflict?.blockId === activeItem.id
                            ? "覆盖保存"
                            : "保存笔记"}
                      </Button>
                    </div>
                  )}
                </div>
                {noteConflict && noteConflict.blockId === activeItem.id && (
                  <p className="learnReviewReason" style={{ color: "#d97706" }}>
                    {noteConflict.message}
                  </p>
                )}
                <textarea
                  rows={6}
                  value={noteDraft}
                  placeholder="记录核心原理、公式直觉、与当前项目的对照、或踩坑总结…"
                  onChange={(e) => {
                    const val = e.target.value;
                    const bid = activeItem.id;
                    setDraftsByBlock((prev) => {
                      const cur = prev[bid] || {
                        text: activeItem.notes || "",
                        dirty: false,
                        version: 0,
                        baseNotes: activeItem.notes || "",
                        baseUpdatedAt: String(activeItem.updated_at || ""),
                      };
                      return {
                        ...prev,
                        [bid]: { ...cur, text: val, dirty: true, version: cur.version + 1 },
                      };
                    });
                  }}
                />
              </div>

              <div className="actions">
                <Button className="primary" onClick={() => setPaseoTarget(activeItem)}>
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
                    if (confirm(`确定删除知识块「${activeItem.title}」吗？块内文献将保留在文献流中。`)) {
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
      ) : (
        /* Feed View (all accepted entries) & Review Queue View (needs_review / pending / rejected) */
        <div className="learnFeedGrid">
          {(rawEntries as any[]).map((ent: any) => {
            const km = kindMeta[ent.kind] || kindMeta.article;
            const mentions = parseMentions(ent.mentions_json);
            const tags = parseTags(ent.tags_json);
            const score = Number(ent.review_score || 0);
            const cm = ent.block_category ? getCategoryMeta(ent.block_category) : null;
            return (
              <article key={ent.id} className="infoCard learnFeedCard">
                <div className="infoCardHead">
                  <span className={`learnKindTag ${km.cls}`}>{km.label}</span>
                  {score > 0 && <span className="learnScoreTag">AI {score}分</span>}
                  {cm && <span className={`kindPill ${cm.cls}`}>{cm.label}</span>}
                  {viewMode === "review" && (
                    <Badge
                      tone={
                        ent.review_status === "rejected"
                          ? "neutral"
                          : ent.review_status === "needs_review"
                            ? "amber"
                            : "blue"
                      }
                    >
                      {ent.review_status === "rejected"
                        ? "已拒绝"
                        : ent.review_status === "needs_review"
                          ? "待确认"
                          : "待 AI 审核"}
                    </Badge>
                  )}
                  <time className="cardTime" title={ent.occurred_at}>
                    {formatShortTime(ent.occurred_at)}
                  </time>
                </div>

                <h3 className="infoCardTitle">
                  {isOpenableUrl(ent.url) ? (
                    <a href={ent.url} target="_blank" rel="noreferrer" className="learnFeedLink">
                      {ent.title || ent.url}
                      <ExternalLink size={12} />
                    </a>
                  ) : (
                    ent.title || ent.url
                  )}
                </h3>

                {ent.summary && <p className="infoCardDigest">{ent.summary}</p>}
                {ent.review_reason && (
                  <p className="learnReviewReason">审核理由：{ent.review_reason}</p>
                )}

                {ent.block_id && ent.block_title && (
                  <div className="learnBlockRefRow">
                    <span>归属知识块：</span>
                    <button
                      className="learnBlockRefBtn"
                      onClick={() => {
                        setViewMode("blocks");
                        setStatusFilter("");
                        setSource("");
                        setCategory("");
                        setPriority("");
                        setPerson("");
                        setTagFilter("");
                        setQ("");
                        setExplicitBlockId(ent.block_id);
                        select(ent.block_id);
                      }}
                    >
                      <Layers size={11} />
                      {ent.block_title}
                    </button>
                  </div>
                )}

                <div className="infoCardMeta">
                  {mentions.length > 0 ? (
                    <>
                      {(expandedMentions[`feed:${ent.id}`] ? mentions : mentions.slice(0, 3)).map((m, i) => (
                        <span key={i} className="srcChip" title={m.comment || ""}>
                          {m.sender || "群友"}
                          {m.channel ? ` · ${m.channel}` : ""}
                        </span>
                      ))}
                      {mentions.length > 3 && (
                        <button
                          type="button"
                          className="tagChip clickable"
                          onClick={() =>
                            setExpandedMentions((prev) => ({
                              ...prev,
                              [`feed:${ent.id}`]: !prev[`feed:${ent.id}`],
                            }))
                          }
                        >
                          {expandedMentions[`feed:${ent.id}`] ? "收起" : `+${mentions.length - 3} 条转发`}
                        </button>
                      )}
                    </>
                  ) : (
                    <span className="srcChip">
                      {[ent.sender, ent.channel, sourceOpts[ent.source] || ent.source].filter(Boolean).join(" · ")}
                    </span>
                  )}
                  {tags.slice(0, 4).map((t) => (
                    <button
                      key={t}
                      type="button"
                      className={`tagChip clickable ${tagFilter === t ? "active" : ""}`}
                      onClick={() => setTagFilter(tagFilter === t ? "" : t)}
                    >
                      #{t}
                    </button>
                  ))}
                </div>

                <div className="infoCardActions">
                  {isOpenableUrl(ent.url) && (
                    <a className="cardActBtn" href={ent.url} target="_blank" rel="noreferrer">
                      <ExternalLink size={12} /> 原文
                    </a>
                  )}
                  {viewMode === "feed" ? (
                    <>
                      {Number(ent.block_entry_count || 0) > 1 && (
                        <button
                          className="cardActBtn"
                          disabled={!!busyIds[`entryOp:${ent.id}`]}
                          onClick={() => void splitEntryToBlock(ent)}
                          title="拆出成为独立知识块"
                        >
                          <GitFork size={12} /> {busyIds[`entryOp:${ent.id}`] ? "处理中…" : "拆出新块"}
                        </button>
                      )}
                      <button
                        className="cardActBtn"
                        disabled={!!busyIds[`entryOp:${ent.id}`]}
                        onClick={() => {
                          setMoveBlockQuery("");
                          setMoveEntry(ent);
                          setMoveTargetBlock(ent.block_id || "");
                        }}
                      >
                        <ArrowRightLeft size={12} /> 改绑知识块
                      </button>
                    </>
                  ) : (
                    <>
                      <button
                        className="cardActBtn primary"
                        disabled={!!busyIds[`entryOp:${ent.id}`]}
                        onClick={() =>
                          void updateEntry(ent, { review_status: "accepted", create_block: true })
                        }
                      >
                        <CheckCircle2 size={12} /> 纳入并新建块
                      </button>
                      <button
                        className="cardActBtn"
                        disabled={!!busyIds[`entryOp:${ent.id}`]}
                        onClick={() => {
                          setMoveBlockQuery("");
                          setMoveEntry(ent);
                          setMoveTargetBlock(Object.keys(blockSelectOptions)[0] || "");
                        }}
                      >
                        <Layers size={12} /> 并入已有块
                      </button>
                      {ent.review_status !== "rejected" && (
                        <button
                          className="cardActBtn muted"
                          disabled={!!busyIds[`entryOp:${ent.id}`]}
                          onClick={() =>
                            void updateEntry(ent, {
                              review_status: "rejected",
                              review_reason: "人工标记为无需纳入",
                            })
                          }
                        >
                          <X size={12} /> 拒绝
                        </button>
                      )}
                    </>
                  )}
                </div>
              </article>
            );
          })}
          {(rawEntries as any[]).length >= entryLimit && (
            <div style={{ gridColumn: "1 / -1", textAlign: "center", padding: "8px 0" }}>
              <Button onClick={() => setEntryLimit((n) => n + 200)}>加载更多文献</Button>
            </div>
          )}
          {!(rawEntries as any[]).length && (
            <EmptyState>
              {viewMode === "review"
                ? person || tagFilter || source || qDebounced
                  ? "当前筛选条件下暂无匹配候选（可清空人物/标签/搜索筛选查看全部）。"
                  : reviewQueueCount === 0 && reviewSubTab !== "rejected"
                    ? "当前待审队列为空，所有候选链接均已处理完毕。"
                    : "当前子列表暂无记录。"
                : "当前筛选下暂无文献记录，可清空人物/标签筛选或点击「采集并审核」。"}
            </EmptyState>
          )}
        </div>
      )}

      {paseoTarget && (
        <PaseoDispatchModal
          initial={{
            title: `精读学习 · ${paseoTarget.title}`,
            prompt: [
              `请帮我精读并拆解这项学习资料，面向我的知识缺口做中文速通讲义：`,
              `标题：${paseoTarget.title}`,
              paseoTarget.gap_focus ? `缺口方向：${paseoTarget.gap_focus}` : "",
              paseoTarget.url ? `主链接：${paseoTarget.url}` : "",
              paseoTarget.id === activeItem?.id && blockEntries.length > 0
                ? `块内聚合文献：\n${blockEntries
                    .map((e: any, i: number) => `${i + 1}. ${e.title} (${e.url})`)
                    .join("\n")}`
                : "",
              paseoTarget.summary ? `核心看点：${paseoTarget.summary}` : "",
              (draftsByBlock[paseoTarget.id]?.text ?? paseoTarget.notes)
                ? `已有背景/笔记：\n${draftsByBlock[paseoTarget.id]?.text ?? paseoTarget.notes}`
                : "",
              `\n请输出：1) 核心直觉与关键公式/机制；2) 相比主流基线的真正差异与局限；3) 能直接复用到我们 INTACT / WAM / RP1 / RPW 项目的具体启发。`,
            ]
              .filter(Boolean)
              .join("\n"),
          }}
          close={() => setPaseoTarget(null)}
        />
      )}

      {moveEntry && (
        <Modal
          title={moveEntry.review_status === "accepted" ? "将文献移至其他知识块" : "纳入并归并到知识块"}
          close={() => setMoveEntry(null)}
        >
          <div className="learnModalBody">
            <p className="learnModalDesc">
              文献：<strong>{moveEntry.title || moveEntry.url}</strong>
            </p>
            <label className="learnModalField">
              <span>快速检索目标知识块</span>
              <input
                placeholder="输入关键词筛选知识块…"
                value={moveBlockQuery}
                onChange={(e) => setMoveBlockQuery(e.target.value)}
                style={{ padding: "6px 9px", borderRadius: 7, border: "1px solid var(--line)", background: "var(--canvas)", color: "var(--text)" }}
              />
            </label>
            <label className="learnModalField">
              <span>选择目标知识块</span>
              <select
                value={moveTargetBlock}
                onChange={(e) => setMoveTargetBlock(e.target.value)}
              >
                <option value="">-- 请选择知识块 --</option>
                {Object.entries(blockSelectOptions)
                  .filter(([, label]) => !moveBlockQuery.trim() || label.toLowerCase().includes(moveBlockQuery.trim().toLowerCase()))
                  .map(([bid, label]) => (
                    <option key={bid} value={bid}>
                      {label}
                    </option>
                  ))}
              </select>
            </label>
            <div className="actions">
              <Button
                className="primary"
                disabled={!moveTargetBlock || !!busyIds[`entryOp:${moveEntry.id}`]}
                onClick={() => {
                  void withBusy(`entryOp:${moveEntry.id}`, async () => {
                    await api(`learn/entries/${moveEntry.id}`, "PATCH", {
                      expected_block_id: moveEntry.block_id || "",
                      expected_review_status: moveEntry.review_status || "",
                      block_id: moveTargetBlock,
                      review_status: "accepted",
                    });
                    refresh();
                    setMoveEntry(null);
                  });
                }}
              >
                {busyIds[`entryOp:${moveEntry.id}`] ? "提交中…" : "确认归并"}
              </Button>
              <Button onClick={() => setMoveEntry(null)}>取消</Button>
            </div>
          </div>
        </Modal>
      )}

      {peopleOpen && (
        <Modal title="人物分栏管理（快捷筛选，不限制采集范围）" close={() => setPeopleOpen(false)}>
          <div className="learnModalBody">
            <p className="learnModalDesc">
              所有人转发的链接都会自动进入 AI 审核；这里决定把哪些高价值分享者放在顶部作为快捷人物分栏，同时配置别名归一化（如微信昵称/群名片合并）。
            </p>

            {recommendedPeople.length > 0 && (
              <div className="learnPeopleGroup">
                <h4>
                  <Sparkles size={13} /> AI 推荐加入分栏的高价值分享者
                </h4>
                <div className="learnPeopleList">
                  {recommendedPeople.map((p) => (
                    <div key={p.name} className="learnPeopleItem">
                      <div>
                        <strong>{p.name}</strong>
                        <small>
                          已采纳 {p.entry_count} 篇 · 涉及 {p.block_count} 块 · 均分 {p.avg_score}
                        </small>
                      </div>
                      <Button
                        className="primary"
                        onClick={() =>
                          upsertPerson({
                            name: p.name,
                            pinned: true,
                            pinned_by: "ai_suggested",
                            note: p.note || `AI 推荐：采纳 ${p.entry_count} 篇，均分 ${p.avg_score}`,
                          })
                        }
                      >
                        <Plus size={12} /> 加入分栏
                      </Button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="learnPeopleGroup">
              <h4>当前顶部人物分栏（{pinnedPeople.length}）</h4>
              <div className="learnPeopleList">
                {pinnedPeople.map((p) => (
                  <div key={p.name} className="learnPeopleItem">
                    <div>
                      <strong>{p.name}</strong>
                      <small>
                        {p.block_count} 块 / {p.entry_count} 篇
                        {p.aliases?.length ? ` · 别名：${p.aliases.join(", ")}` : ""}
                        {p.note ? ` · ${p.note}` : ""}
                      </small>
                    </div>
                    <Button
                      className="ghost"
                      onClick={() =>
                        upsertPerson({
                          name: p.name,
                          aliases: p.aliases || [],
                          pinned: false,
                          note: p.note || "",
                          sort_order: p.sort_order ?? 100,
                        })
                      }
                    >
                      移出分栏
                    </Button>
                  </div>
                ))}
              </div>
            </div>

            <div className="learnPeopleGroup">
              <h4>手动新增人物分栏 / 别名</h4>
              <div className="learnAddPersonForm">
                <input
                  placeholder="规范姓名（如：庄子文、Karpathy）"
                  value={newPersonName}
                  onChange={(e) => setNewPersonName(e.target.value)}
                />
                <input
                  placeholder="别名（逗号分隔，可选，如：微信昵称、群名片）"
                  value={newPersonAliases}
                  onChange={(e) => setNewPersonAliases(e.target.value)}
                />
                <input
                  placeholder="备注 / 擅长方向（可选）"
                  value={newPersonNote}
                  onChange={(e) => setNewPersonNote(e.target.value)}
                />
                <Button
                  className="primary"
                  disabled={!newPersonName.trim() || !!busyIds["add-person"]}
                  onClick={() => {
                    const aliases = newPersonAliases
                      .split(/[,，、]/)
                      .map((s) => s.trim())
                      .filter(Boolean);
                    const noteTrim = newPersonNote.trim();
                    // Only send aliases/note when explicitly provided so re-pinning an existing
                    // person NEVER wipes their existing aliases or notes!
                    const payload: Record<string, unknown> = {
                      name: newPersonName.trim(),
                      pinned: true,
                      pinned_by: "user",
                    };
                    if (aliases.length > 0) payload.aliases = aliases;
                    if (noteTrim) payload.note = noteTrim;
                    void withBusy("add-person", async () => {
                      await api("learn/people", "PUT", payload);
                      refresh();
                      setNewPersonName("");
                      setNewPersonAliases("");
                      setNewPersonNote("");
                    });
                  }}
                >
                  <Plus size={12} /> {busyIds["add-person"] ? "保存中…" : "添加并置顶到分栏"}
                </Button>
              </div>
            </div>
          </div>
        </Modal>
      )}

      {categoriesOpen && (
        <Modal title="动态分类管理（AI 随新主题自动演进整理）" close={() => setCategoriesOpen(false)}>
          <div className="learnModalBody">
            <p className="learnModalDesc">
              学习分栏不再写死固定 5 类：每次新资料进入或触发自动整理时，AI 会按实际沉淀出的主题动态扩充、细分、归并分类并清理碎片知识块；你也可以在此随时微调或合并分类。
            </p>

            <div className="learnPeopleGroup">
              <h4>当前全部分类（{dynamicCategories.length}）</h4>
              <div className="learnPeopleList">
                {dynamicCategories.map((c) => (
                  <div key={c.slug} className="learnPeopleItem">
                    <div>
                      <span className={`kindPill ${toneToClass(c.tone, c.slug)}`} style={{ marginRight: 6 }}>
                        {c.label}
                      </span>
                      <small>
                        <code>{c.slug}</code> · {c.active_blocks} 待学/学习中 · {c.total_blocks} 总块 · {c.entry_count} 篇文献
                        {c.description ? ` · ${c.description}` : ""}
                      </small>
                    </div>
                    {c.total_blocks === 0 && (
                      <Button
                        className="ghost"
                        onClick={() =>
                          void withBusy("del-cat-" + c.slug, async () => {
                            await api("learn/categories/" + encodeURIComponent(c.slug), "DELETE");
                            if (category === c.slug) selectCategory("");
                            refresh();
                          })
                        }
                      >
                        删除空类
                      </Button>
                    )}
                  </div>
                ))}
              </div>
            </div>

            {dynamicCategories.length >= 2 && (
              <div className="learnPeopleGroup">
                <h4>合并两个分类</h4>
                <div className="learnAddPersonForm">
                  <SelectMenu
                    label="源分类（将被并入并移除）"
                    value={mergeFromCat}
                    onChange={setMergeFromCat}
                    options={{ "": "选择源分类", ...categoryFormOpts }}
                  />
                  <SelectMenu
                    label="目标分类（保留）"
                    value={mergeToCat}
                    onChange={setMergeToCat}
                    options={{ "": "选择目标分类", ...categoryFormOpts }}
                  />
                  <Button
                    className="ghost"
                    disabled={!mergeFromCat || !mergeToCat || mergeFromCat === mergeToCat || !!busyIds["merge-cat"]}
                    onClick={() =>
                      void withBusy("merge-cat", async () => {
                        await api("learn/categories/merge", "POST", {
                          from_slug: mergeFromCat,
                          to_slug: mergeToCat,
                        });
                        if (category === mergeFromCat) selectCategory(mergeToCat);
                        setMergeFromCat("");
                        setMergeToCat("");
                        refresh();
                      })
                    }
                  >
                    <ArrowRightLeft size={12} /> {busyIds["merge-cat"] ? "合并中…" : "合并分类"}
                  </Button>
                </div>
              </div>
            )}

            <div className="learnPeopleGroup">
              <h4>手动新增 / 更新分类</h4>
              <div className="learnAddPersonForm">
                <input
                  placeholder="英文 slug（如：optics / sim_real2sim / hardware）"
                  value={newCatSlug}
                  onChange={(e) => setNewCatSlug(e.target.value)}
                />
                <input
                  placeholder="中文分栏名（如：光学与光子学、仿真与Real2Sim）"
                  value={newCatLabel}
                  onChange={(e) => setNewCatLabel(e.target.value)}
                />
                <input
                  placeholder="一句话涵盖范围（供 AI 归类参考，可选）"
                  value={newCatDesc}
                  onChange={(e) => setNewCatDesc(e.target.value)}
                />
                <SelectMenu label="色标" value={newCatTone} onChange={setNewCatTone} options={categoryToneOpts} />
                <Button
                  className="primary"
                  disabled={!newCatSlug.trim() || !newCatLabel.trim() || !!busyIds["add-cat"]}
                  onClick={() =>
                    void withBusy("add-cat", async () => {
                      await api("learn/categories", "PUT", {
                        slug: newCatSlug.trim(),
                        label: newCatLabel.trim(),
                        description: newCatDesc.trim(),
                        tone: newCatTone,
                        managed_by: "user",
                      });
                      setNewCatSlug("");
                      setNewCatLabel("");
                      setNewCatDesc("");
                      refresh();
                    })
                  }
                >
                  <Plus size={12} /> {busyIds["add-cat"] ? "保存中…" : "保存分类"}
                </Button>
              </div>
            </div>
          </div>
        </Modal>
      )}

      {addOpen && (
        <Modal title="添加待学习资料" close={() => setAddOpen(false)}>
          <Form
            fields={[
              ["title", "标题"],
              ["url", "链接（arXiv / GitHub / 课程 / 博客 / 网页）"],
              ["category", "补缺口分类", categoryFormOpts],
              ["gap_focus", "细化主题（如 RL骨架 / 控制论 / Real2Sim）"],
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
              await api("learn/entries/ingest", "POST", {
                entries: [
                  {
                    source_key: `manual:${keySeed}`,
                    review_status: "accepted",
                    review_score: 90,
                    review_reason: "手动添加",
                    title: v.title,
                    summary: v.summary,
                    url: v.url,
                    source: "manual",
                    channel: v.channel || "手动添加",
                    sender: v.sender || "用户指定",
                    raw_text: v.notes || "",
                    new_block: {
                      category: v.category || "foundation",
                      gap_focus: v.gap_focus || "",
                      priority: v.priority || "P1",
                      title: v.title,
                      summary: v.summary,
                      notes: v.notes || "",
                    },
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
