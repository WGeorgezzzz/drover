import {
  useEffect,
  useId,
  useRef,
  useState,
  type ReactNode,
  type ButtonHTMLAttributes,
} from "react";
import { Check, ChevronDown, Clock, Search, X, Inbox } from "lucide-react";
import {
  act,
  api,
  go,
  refresh,
  rows,
  useData,
  type Row,
} from "../../api/client";
import {
  formatAgeHint,
  formatCollectedSummary,
  formatFullBeijingTime,
} from "../../api/time.mjs";

export function Button({
  children,
  ...p
}: ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button {...p} className={"btn " + (p.className || "")}>
      {children}
    </button>
  );
}

export function Badge({
  children,
  tone = "",
  className = "",
  title,
}: {
  children: ReactNode;
  tone?: string;
  className?: string;
  title?: string;
}) {
  return (
    <span className={`badge ${tone} ${className}`.trim()} title={title}>
      {children}
    </span>
  );
}

export interface FreshnessDetail {
  label: string;
  at?: string;
  running?: boolean;
}

export interface PageFreshness {
  at?: string;
  gpu_at?: string;
  quota_at?: string;
  source?: string;
  running?: boolean;
  details?: FreshnessDetail[];
}

export interface HealthPayload {
  counts?: { unread_inbox?: number; tasks_ball_me?: number; to_learn?: number };
  collected_at?: Record<string, PageFreshness>;
}

export function CollectedTimeTag({
  at,
  prefix = "收集于",
  source,
  running = false,
  loading = false,
  details,
  className = "",
}: {
  at?: string;
  prefix?: string;
  source?: string;
  running?: boolean;
  loading?: boolean;
  details?: FreshnessDetail[];
  className?: string;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 60000);
    return () => window.clearInterval(id);
  }, []);

  const summary = formatCollectedSummary(at, now);
  const age = formatAgeHint(at, now);
  const tipLines: string[] = [];
  if (source) tipLines.push(`来源：${source}`);
  if (at) {
    tipLines.push(
      `最近收集：${formatFullBeijingTime(at)}${age ? `（${age}）` : ""}`,
    );
  } else if (loading) {
    tipLines.push("正在读取最近收集时间…");
  } else {
    tipLines.push(running ? "正在首次收集信息…" : "暂无收集记录");
  }
  if (Array.isArray(details) && details.length > 0) {
    for (const d of details) {
      const dAge = d.at ? formatAgeHint(d.at, now) : "";
      const dVal = d.running
        ? d.at
          ? `采集中（上次 ${formatFullBeijingTime(d.at)}）`
          : "采集中…"
        : d.at
          ? `${formatFullBeijingTime(d.at)}${dAge ? ` · ${dAge}` : ""}`
          : "暂无记录";
      tipLines.push(`· ${d.label}：${dVal}`);
    }
  }

  return (
    <span
      className={`collectedTag ${running ? "isRunning" : ""} ${!at && !running ? "isEmpty" : ""} ${className}`.trim()}
      title={tipLines.join("\n")}
    >
      <Clock size={11.5} className="collectedIcon" />
      <time dateTime={at || undefined}>
        {running
          ? at
            ? `采集中 · 上次 ${summary}`
            : "采集中…"
          : at
            ? `${prefix} ${summary}`
            : loading
              ? "读取时间…"
              : "尚未收集"}
      </time>
    </span>
  );
}

export function StatusDot({ status }: { status: string }) {
  return <i className={"dot " + status} title={status} />;
}

const statusLabels: Record<string, string> = {
  active: "进行中",
  running: "运行中",
  done: "已完成",
  paused: "已暂停",
  archived: "已归档",
  queued: "排队中",
  failed: "失败",
  discarded: "已弃用",
  needs_approval: "待审批",
  idle: "空闲",
  error: "异常",
  todo: "待处理",
  in_progress: "进行中",
  waiting: "等待中",
  cancelled: "已取消",
  online: "在线",
  offline: "离线",
  internal: "内部",
  external: "外部",
  research: "研究",
};

const statusTones: Record<string, string> = {
  active: "blue",
  running: "blue",
  in_progress: "blue",
  done: "green",
  online: "green",
  needs_approval: "amber",
  waiting: "amber",
  paused: "amber",
  failed: "red",
  error: "red",
  discarded: "muted",
  archived: "muted",
  cancelled: "muted",
  offline: "muted",
};

export function StatusBadge({
  status,
  label,
}: {
  status: string;
  label?: string;
}) {
  return (
    <span className={"statusBadge " + (statusTones[status] || "")}>
      <StatusDot status={status} />
      <span>{label || statusLabels[status] || status}</span>
    </span>
  );
}

export function EmptyState({ children }: { children: ReactNode }) {
  return (
    <div className="empty">
      <Inbox size={20} />
      {children}
    </div>
  );
}

export type SelectOption = { value: string; label: string };

export function toSelectOptions(
  opts: string[] | Record<string, string> | SelectOption[],
): SelectOption[] {
  if (Array.isArray(opts)) {
    if (!opts.length) return [];
    if (typeof opts[0] === "string")
      return (opts as string[]).map((v) => ({ value: v, label: statusLabels[v] || v }));
    return opts as SelectOption[];
  }
  return Object.entries(opts).map(([value, label]) => ({ value, label }));
}

export function SelectMenu({
  label,
  value,
  onChange,
  options: rawOptions,
  name,
  variant = "outline",
  placeholder = "请选择",
  align = "left",
  direction = "down",
  className = "",
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: string[] | Record<string, string> | SelectOption[];
  name?: string;
  variant?: "outline" | "ghost";
  placeholder?: string;
  align?: "left" | "right";
  direction?: "down" | "up";
  className?: string;
}) {
  const opts = toSelectOptions(rawOptions);
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(-1);
  const wrapRef = useRef<HTMLDivElement>(null);
  const listId = useId();
  const current = opts.find((o) => o.value === value);

  useEffect(() => {
    if (!open) return;
    const idx = opts.findIndex((o) => o.value === value);
    setHighlight(idx >= 0 ? idx : 0);
    const onPointer = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        setOpen(false);
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        setHighlight((h) => (opts.length ? (h + 1) % opts.length : -1));
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        setHighlight((h) =>
          opts.length ? (h - 1 + opts.length) % opts.length : -1,
        );
      } else if (e.key === "Enter" && highlight >= 0 && opts[highlight]) {
        e.preventDefault();
        onChange(opts[highlight].value);
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey, true);
    };
  }, [open, highlight, opts.length, value]);

  return (
    <div
      ref={wrapRef}
      className={`selectMenu select-${variant} ${direction} ${align} ${className}`.trim()}
    >
      {name && <input type="hidden" name={name} value={value} />}
      <button
        type="button"
        role="combobox"
        aria-label={label}
        aria-expanded={open}
        aria-haspopup="listbox"
        aria-controls={listId}
        data-value={value}
        className={"selectTrigger " + (open ? "open" : "")}
        onClick={() => setOpen((v) => !v)}
        onKeyDown={(e) => {
          if (!open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
            e.preventDefault();
            setOpen(true);
          }
        }}
      >
        <span className="selectLabel">{current?.label ?? placeholder}</span>
        <ChevronDown size={13} className="selectChevron" />
      </button>
      {open && (
        <div
          id={listId}
          role="listbox"
          aria-label={label}
          className="selectPopover"
        >
          {opts.map((o, i) => {
            const active = o.value === value;
            return (
              <button
                key={o.value + "::" + i}
                type="button"
                role="option"
                aria-selected={active}
                data-value={o.value}
                className={
                  "selectOption" +
                  (active ? " active" : "") +
                  (i === highlight ? " highlighted" : "")
                }
                onMouseEnter={() => setHighlight(i)}
                onClick={() => {
                  onChange(o.value);
                  setOpen(false);
                }}
              >
                <span className="selectOptionLabel">{o.label}</span>
                {active && <Check size={13} />}
              </button>
            );
          })}
          {!opts.length && <div className="selectEmpty">暂无选项</div>}
        </div>
      )}
    </div>
  );
}

export function useListKeyboard<T extends { id: string }>({
  items,
  activeId,
  onSelect,
  onOpen,
  onClose,
  disabled = false,
}: {
  items: T[];
  activeId: string;
  onSelect: (id: string) => void;
  onOpen?: (item: T) => void;
  onClose?: () => void;
  disabled?: boolean;
}) {
  useEffect(() => {
    if (disabled) return;
    const handler = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const target = e.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === "INPUT" ||
          target.tagName === "TEXTAREA" ||
          target.isContentEditable ||
          target.closest('[role="listbox"]'))
      ) {
        return;
      }
      if (document.querySelector("dialog[open]")) {
        if (e.key === "Escape" && onClose) onClose();
        return;
      }
      if (e.key === "Escape" && onClose) {
        onClose();
        return;
      }
      if (!items.length) return;
      const idx = items.findIndex((item) => item.id === activeId);
      if (e.key === "j" || e.key === "ArrowDown") {
        e.preventDefault();
        const next = items[idx < 0 ? 0 : Math.min(items.length - 1, idx + 1)];
        if (next) onSelect(next.id);
      } else if (e.key === "k" || e.key === "ArrowUp") {
        e.preventDefault();
        const prev = items[idx <= 0 ? 0 : idx - 1];
        if (prev) onSelect(prev.id);
      } else if (e.key === "Enter" && onOpen) {
        const cur = items[idx >= 0 ? idx : 0];
        if (cur && target?.tagName !== "BUTTON" && target?.tagName !== "A") {
          e.preventDefault();
          onOpen(cur);
        }
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [items, activeId, onSelect, onOpen, onClose, disabled]);
}

export function Overlay({
  title,
  children,
  close,
  modal = false,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
  modal?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null),
    id = useId();
  useEffect(() => {
    const d = ref.current;
    d?.showModal();
    return () => d?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-labelledby={id}
      className={modal ? "modal" : "drawer"}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
    >
      <section>
        <header>
          <h2 id={id}>{title}</h2>
          <Button aria-label="关闭" onClick={close}>
            <X size={15} />
          </Button>
        </header>
        <div className="dialogBody">{children}</div>
      </section>
    </dialog>
  );
}
export const Drawer = Overlay;
export function Modal(p: Parameters<typeof Overlay>[0]) {
  return <Overlay {...p} modal />;
}

export function DataTable({
  heads,
  data,
  render,
  choose,
  active,
  colClasses = [],
  className = "",
}: {
  heads: string[];
  data: Row[];
  className?: string;
  render: (r: Row) => ReactNode[];
  choose?: (r: Row) => void;
  active?: string;
  colClasses?: string[];
}) {
  return (
    <div className={"scroll" + (className ? " " + className : "")}>
      <table>
        <thead>
          <tr>
            {heads.map((h, i) => (
              <th key={i} className={colClasses[i] || ""}>
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.map((r) => (
            <tr
              key={r.id}
              data-row-id={r.id}
              className={r.id === active ? "selected" : ""}
              tabIndex={choose ? 0 : undefined}
              onClick={() => choose?.(r)}
              onKeyDown={(e) => {
                if (e.key === "Enter") choose?.(r);
              }}
            >
              {render(r).map((v, i) => (
                <td key={i} className={colClasses[i] || ""}>
                  {v}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {!data.length && <EmptyState>暂无记录</EmptyState>}
    </div>
  );
}

export function FilterBar({ children }: { children: ReactNode }) {
  return <div className="filters">{children}</div>;
}

export function Tabs({
  values,
  value,
  onChange,
}: {
  values: Record<string, string>;
  value: string;
  onChange: (s: string) => void;
}) {
  return (
    <div className="tabs">
      {Object.entries(values).map(([k, v]) => (
        <button
          aria-pressed={value === k}
          type="button"
          className={value === k ? "active" : ""}
          key={k}
          onClick={() => onChange(k)}
        >
          {v}
        </button>
      ))}
    </div>
  );
}

export type Field = [
  string,
  string,
  (string[] | Record<string, string> | "long" | "check" | "number")?,
];

function FormSelectField({
  fieldKey,
  label,
  opts,
  initialValue,
}: {
  fieldKey: string;
  label: string;
  opts: string[] | Record<string, string>;
  initialValue: string;
}) {
  const list = toSelectOptions(opts);
  const [val, setVal] = useState(
    initialValue !== undefined && initialValue !== ""
      ? initialValue
      : (list[0]?.value ?? ""),
  );
  return (
    <SelectMenu
      label={label}
      name={fieldKey}
      value={val}
      onChange={setVal}
      options={list}
      className="formSelect"
    />
  );
}

export function Form({
  fields,
  initial = {},
  submit,
  label = "保存",
}: {
  fields: Field[];
  initial?: Partial<Row>;
  submit: (v: Record<string, unknown>) => Promise<void>;
  label?: string;
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        const d = new FormData(e.currentTarget);
        const v: Record<string, unknown> = {};
        for (const [k, , opts] of fields) {
          const val = String(d.get(k) || "").trim();
          v[k] =
            opts === "check" ? d.has(k) : opts === "number" ? Number(val) : val;
        }
        setBusy(true);
        setError("");
        try {
          await submit(v);
        } catch (err) {
          setError(String(err));
        } finally {
          setBusy(false);
        }
      }}
    >
      {fields.map(([k, l, opts]) =>
        typeof opts === "object" ? (
          <div className="fieldGroup" key={k}>
            <span className="fieldLabel">{l}</span>
            <FormSelectField
              fieldKey={k}
              label={l}
              opts={opts}
              initialValue={String(initial[k] ?? "")}
            />
          </div>
        ) : (
          <label key={k}>
            {l}
            {opts === "check" ? (
              <input
                type="checkbox"
                name={k}
                defaultChecked={Number(initial[k]) === 1}
              />
            ) : opts === "long" ? (
              <textarea name={k} rows={4} defaultValue={initial[k]} />
            ) : (
              <input
                name={k}
                type={opts === "number" ? "number" : "text"}
                defaultValue={initial[k]}
                required={[
                  "title",
                  "arm_name",
                  "dataset_task",
                  "content",
                ].includes(k)}
              />
            )}
          </label>
        ),
      )}
      {error && <p role="alert">{error}</p>}
      <Button disabled={busy} className="primary">
        {label}
      </Button>
    </form>
  );
}

export function options(
  rs: Row[],
  col: string,
  blank = "未绑定",
): Record<string, string> {
  return Object.fromEntries([["", blank], ...rs.map((r) => [r.id, r[col]])]);
}

const PASEO_PROVIDERS: Record<string, string> = {
  antigravity: "Antigravity (agy acp)",
  codex: "Codex (GPT-6.2 Astra)",
  claude: "Claude Code",
};

export function PaseoDispatchModal({
  initial,
  close,
}: {
  initial: {
    title?: string;
    prompt?: string;
    cwd?: string;
    task_id?: string;
    inbox_id?: string;
    arm_id?: string;
  };
  close: () => void;
}) {
  const paseo = useData<{ workspace_root?: string; desktop_installed?: boolean } | null>(
    "paseo/status",
    null,
  );
  const [done, setDone] = useState<Row | null>(null);
  return (
    <Modal title="派发到 Paseo" close={close}>
      {done ? (
        <div className="paseoResult">
          <Badge tone="green">已派发至 Paseo</Badge>
          <p>
            <strong>{done.title}</strong>
          </p>
          <small>
            Agent ID: <code>{done.agent_id}</code> · Provider:{" "}
            <code>{done.provider}</code>
          </small>
          {done.cwd && (
            <small>
              服务器工作目录：<code>{done.cwd}</code>
            </small>
          )}
          {done.cwd_note && <small className="paseoCwdNote">{done.cwd_note}</small>}
          <pre>{done.cli_attach}</pre>
          <div className="actions">
            <Button
              className="primary"
              onClick={() => {
                close();
                go("/");
              }}
            >
              在工作台查看 (Paseo)
            </Button>
            {paseo?.desktop_installed && (
              <Button
                onClick={() =>
                  act(async () => {
                    await api("paseo/open", "POST", {});
                    close();
                  })
                }
              >
                打开独立桌面端
              </Button>
            )}
            <Button onClick={close}>完成</Button>
          </div>
        </div>
      ) : (
        <Form
          fields={[
            ["provider", "Paseo Agent", PASEO_PROVIDERS],
            ["model", "模型（留空使用默认）"],
            ["title", "会话标题"],
            ["cwd", "工作目录（服务器路径，留空用工作区根目录）"],
            ["worktree", "创建独立 Git Worktree", "check"],
            ["prompt", "任务指令", "long"],
          ]}
          initial={{
            provider: "antigravity",
            title: initial.title || "",
            cwd: initial.cwd || paseo?.workspace_root || "",
            prompt: initial.prompt || initial.title || "",
          }}
          label="在 Paseo 中启动"
          submit={async (v) => {
            const res = await api("paseo/dispatch", "POST", {
              ...v,
              task_id: initial.task_id || "",
              inbox_id: initial.inbox_id || "",
              arm_id: initial.arm_id || "",
            });
            setDone(res);
            refresh();
          }}
        />
      )}
    </Modal>
  );
}

export function CollectButton({
  name,
  allowed,
  label = "刷新采集",
}: {
  name?: string;
  allowed?: string[];
  label?: string;
}) {
  const plans = useData<string[]>("collectors", []),
    [busy, setBusy] = useState(false);
  const target = name || (allowed ? allowed.find((a) => plans.includes(a)) : undefined);
  const available = name
    ? plans.includes(name)
    : allowed
      ? allowed.some((a) => plans.includes(a))
      : plans.length > 0;
  return (
    <Button
      disabled={busy || !available}
      title={
        available
          ? `采集 ${target || plans.join(" / ")}`
          : name
            ? `未在 collectors.json 中配置 ${name} 采集源`
            : "未配置对应采集源（请在 collectors.json 中添加）"
      }
      onClick={() =>
        act(async () => {
          setBusy(true);
          try {
            const namesToRun = name
              ? [name]
              : allowed
                ? allowed.filter((a) => plans.includes(a))
                : [undefined];
            for (const n of namesToRun) {
              await api("collectors/refresh", "POST", n ? { name: n } : {});
            }
            refresh();
          } finally {
            setBusy(false);
          }
        })
      }
    >
      {busy ? "正在采集…" : label}
    </Button>
  );
}

export function CommandPalette({ close }: { close: () => void }) {
  const [q, set] = useState("");
  const rs = rows(q.trim() ? "search?q=" + encodeURIComponent(q) : "");
  return (
    <Modal title="搜索工作区" close={close}>
      <label className="search paletteSearch">
        <Search size={15} />
        <input
          autoFocus
          value={q}
          onChange={(e) => set(e.target.value)}
          placeholder="主线、任务、学习、信息或研究…"
        />
      </label>
      {!q && <CollectButton />}
      {q
        ? rs
            .filter((r) => r.kind !== "sessions")
            .map((r) => (
              <button
                className="item"
                key={r.kind + r.id}
                onClick={() => {
                  close();
                  go(
                    (
                      {
                        tasks: "/tasks",
                        tracks: "/board",
                        inbox_items: "/inbox",
                        learning_items: "/learn",
                        ablation_studies: "/research",
                      } as Record<string, string>
                    )[r.kind] || "/",
                    r.id,
                  );
                }}
              >
                {r.title}
              </button>
            ))
        : Object.entries({
            "/": "打开 Paseo 工作台",
            "/learn": "打开待学清单",
            "/tasks?new=1": "新建待办任务",
            "/fleet": "查看算力与模型额度",
          }).map(([p, l]) => (
            <button
              className="item"
              key={p}
              onClick={() => {
                close();
                go(p);
              }}
            >
              {l}
            </button>
          ))}
    </Modal>
  );
}
