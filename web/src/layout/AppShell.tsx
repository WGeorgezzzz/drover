import { lazy, Suspense, useEffect, useState } from "react";
import {
  BookOpen,
  ExternalLink,
  FlaskConical,
  Inbox,
  KanbanSquare,
  ListTodo,
  PanelLeftClose,
  PanelLeftOpen,
  PanelsTopLeft,
  RefreshCw,
  Search,
  Server,
  SunMoon,
} from "lucide-react";
import { act, api, go, refresh, refreshScoped, rows, token, useData, useLocation, type Row } from "../api/client";
import { extractColabSummary, formatCu } from "../api/colab";
import {
  Button,
  CollectedTimeTag,
  CommandPalette,
  Modal,
  StatusDot,
  type HealthPayload,
} from "../components/ui";
import { formatShortTime } from "../api/time.mjs";

const InboxView = lazy(() => import("../views/InboxView"));
const BoardView = lazy(() => import("../views/BoardView"));
const TasksView = lazy(() => import("../views/TasksView"));
const LearnView = lazy(() => import("../views/LearnView"));
const ResearchView = lazy(() => import("../views/ResearchView"));
const FleetView = lazy(() => import("../views/FleetView"));

const pages = [
  {
    url: "/",
    label: "工作台",
    title: "Paseo 工作台",
    icon: PanelsTopLeft,
  },
  {
    url: "/inbox",
    label: "信息",
    title: "信息汇总",
    icon: Inbox,
  },
  {
    url: "/board",
    label: "看板",
    title: "项目看板",
    icon: KanbanSquare,
  },
  {
    url: "/tasks",
    label: "任务",
    title: "任务与待办",
    icon: ListTodo,
  },
  {
    url: "/learn",
    label: "学习",
    title: "待学清单",
    icon: BookOpen,
  },
  {
    url: "/research",
    label: "研究",
    title: "研究进展",
    icon: FlaskConical,
  },
  {
    url: "/fleet",
    label: "算力",
    title: "算力与额度",
    icon: Server,
  },
];

export default function AppShell() {
  const loc = useLocation();
  const page = pages.find((p) => p.url === loc.pathname) || pages[0];
  const [dark, theme] = useState(localStorage.getItem("theme") === "dark"),
    [rail, collapse] = useState(localStorage.getItem("rail") === "1"),
    [live, connect] = useState(false),
    [palette, search] = useState(false),
    [error, show] = useState(""),
    [auth, login] = useState(false),
    // On phones the Paseo web app (~25 MB JS) is only loaded on demand.
    [isPhone] = useState(() => window.matchMedia("(max-width: 640px)").matches),
    [paseoMounted, setPaseoMounted] = useState(() => page.url === "/" && !isPhone);

  useEffect(() => {
    if (page.url === "/" && !paseoMounted && !isPhone) {
      setPaseoMounted(true);
    }
  }, [page.url, paseoMounted, isPhone]);

  const health = useData<HealthPayload | null>("health", null),
    paseo = useData<{
      available?: boolean;
      running?: boolean;
      desktop_installed?: boolean;
      ui_url?: string;
      updated_at?: string;
      agents?: Row[];
    } | null>("paseo/status", null),
    quotaRows = rows("quota"),
    hostRows = rows("hosts");
  const colabSummary = extractColabSummary(quotaRows, hostRows);

  useEffect(() => {
    document.title = page.title + " · Drover";
    document.documentElement.dataset.theme = dark ? "dark" : "light";
    localStorage.setItem("theme", dark ? "dark" : "light");
  }, [dark, page]);

  useEffect(() => {
    let closed = false,
      ws: WebSocket,
      retry = 0,
      timer = 0,
      openedOnce = false,
      pendingFull = false;
    const pendingPrefixes = new Set<string>();

    const prefixesForEvent = (raw: string): string[] | null | "ignore" => {
      try {
        const msg = JSON.parse(raw) as {
          type?: string;
          payload?: Record<string, unknown>;
        };
        const kind = String(msg?.type || "");
        if (!kind) return null;
        if (kind === "session.event") return "ignore";
        switch (kind) {
          case "host.updated":
            return ["hosts", "health"];
          case "quota.updated":
            return ["quota", "health"];
          case "inbox.updated":
            return ["inbox", "health"];
          case "learn.updated":
            return ["learn", "health"];
          case "task.updated":
            return ["tasks", "cockpit", "health"];
          case "track.updated":
            return ["tracks", "cockpit", "health"];
          case "ablation.updated":
            return ["ablation", "research", "health"];
          case "paseo.updated":
            return ["paseo", "research/live", "health"];
          case "session.updated":
          case "approval.created":
          case "approval.resolved":
          case "schedule.updated":
          case "workspace.updated":
            return ["sessions", "tasks", "health"];
          case "collectors.updated": {
            const name = String(msg?.payload?.name || "");
            if (name === "research" || name === "intact") {
              return ["ablation", "research", "collectors", "health"];
            }
            if (name === "gpu") {
              return ["hosts", "research/live", "collectors", "health"];
            }
            if (name === "quota") {
              return ["quota", "collectors", "health"];
            }
            if (name === "learn") {
              return ["learn", "collectors", "health"];
            }
            if (name === "infohub") {
              return ["inbox", "collectors", "health"];
            }
            if (name === "cockpit") {
              return ["tasks", "tracks", "cockpit", "collectors", "health"];
            }
            return ["collectors", "health"];
          }
          default:
            return null;
        }
      } catch {
        return null;
      }
    };

    const start = () => {
      ws = new WebSocket(
        (location.protocol === "https:" ? "wss://" : "ws://") +
          location.host +
          "/api/v1/ws" +
          (token() ? "?token=" + encodeURIComponent(token()) : ""),
      );
      ws.onopen = () => {
        connect(true);
        if (openedOnce) refresh();
        openedOnce = true;
      };
      ws.onmessage = (ev) => {
        const target = prefixesForEvent(String(ev.data || ""));
        if (target === "ignore") return;
        if (target === null) {
          pendingFull = true;
        } else {
          for (const p of target) pendingPrefixes.add(p);
        }
        if (!timer)
          timer = window.setTimeout(() => {
            timer = 0;
            const full = pendingFull;
            const batch = Array.from(pendingPrefixes);
            pendingFull = false;
            pendingPrefixes.clear();
            if (full) refresh();
            else refreshScoped(batch);
          }, 1000);
      };
      ws.onclose = () => {
        connect(false);
        if (!closed) retry = window.setTimeout(start, 1500);
      };
    };
    const key = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        search((v) => !v);
      }
    };
    const notice = (e: Event) => show((e as CustomEvent).detail);
    const ask = () => login(true);
    window.addEventListener("auth", ask);
    window.addEventListener("keydown", key);
    window.addEventListener("notice", notice);
    start();
    return () => {
      closed = true;
      clearTimeout(retry);
      clearTimeout(timer);
      ws.close();
      window.removeEventListener("keydown", key);
      window.removeEventListener("notice", notice);
      window.removeEventListener("auth", ask);
    };
  }, []);

  const unreadInboxCount = health?.counts?.unread_inbox ?? 0;
  const openTasksCount = health?.counts?.tasks_ball_me ?? 0;
  const toLearnCount = health?.counts?.to_learn ?? 0;
  const activePageIdx = Math.max(0, pages.findIndex((p) => p.url === page.url));
  const pageFreshness = health?.collected_at?.[page.url];
  const pageCollectedAt =
    page.url === "/"
      ? paseo?.updated_at || pageFreshness?.at || ""
      : pageFreshness?.at || "";

  return (
    <div className={"app" + (rail ? " collapsed" : "")}>
      <nav aria-label="主导航">
        <div className="brandRow">
          <img className="brand" src="/favicon.svg" alt="" />
          <strong>Drover</strong>
          <Button
            className="ghost iconOnly collapseBtn"
            aria-label="折叠导航"
            aria-expanded={!rail}
            title={rail ? "展开侧栏" : "收起侧栏"}
            onClick={() => {
              collapse(!rail);
              localStorage.setItem("rail", rail ? "0" : "1");
            }}
          >
            {rail ? <PanelLeftOpen size={15} /> : <PanelLeftClose size={15} />}
          </Button>
        </div>

        <div className="navLinks">
          <span
            className="navSlider"
            aria-hidden="true"
            style={{ transform: `translateY(${activePageIdx * 35}px)` }}
          />
          {pages.map(({ url, label, icon: Icon }) => (
            <a
              key={url}
              title={label}
              aria-label={label}
              aria-current={page.url === url ? "page" : undefined}
              href={url}
              onClick={(e) => {
                if (
                  e.button !== 0 ||
                  e.metaKey ||
                  e.ctrlKey ||
                  e.shiftKey ||
                  e.altKey
                ) {
                  return;
                }
                e.preventDefault();
                go(url);
              }}
            >
              <Icon size={16} strokeWidth={1.75} />
              <span>{label}</span>
              {url === "/inbox" && unreadInboxCount > 0 && (
                <sup>{unreadInboxCount}</sup>
              )}
              {url === "/tasks" && openTasksCount > 0 && (
                <sup>{openTasksCount}</sup>
              )}
              {url === "/learn" && toLearnCount > 0 && (
                <sup>{toLearnCount}</sup>
              )}
            </a>
          ))}
        </div>

        <div className="railBottom">
          <Button aria-label="全局搜索" onClick={() => search(true)}>
            <Search size={15} />
            <span>搜索</span>
          </Button>
          <Button aria-label="切换主题" onClick={() => theme(!dark)}>
            <SunMoon size={15} />
            <span>主题</span>
          </Button>
        </div>
      </nav>

      <main>
        <header className="appHead">
          <div className="headTitleGroup">
            <div className="headBreadcrumb">
              <span className="wordmark">Drover</span>
              <span className="slash">/</span>
              <h1>{page.title}</h1>
            </div>
            <CollectedTimeTag
              className="headCollected"
              at={pageCollectedAt}
              prefix={page.url === "/" ? "同步于" : "收集于"}
              source={pageFreshness?.source || (page.url === "/" ? "Paseo 状态同步" : undefined)}
              running={Boolean(pageFreshness?.running)}
              loading={health === null && (page.url !== "/" || paseo === null)}
              details={pageFreshness?.details}
            />
          </div>
          <div>
            <button className="searchKey" onClick={() => search(true)}>
              <Search size={13} />
              搜索 <kbd>Ctrl K</kbd>
            </button>
            {colabSummary.hasData && (
              <Button
                className="ghost paseoPill colabPill"
                title={colabSummary.tooltip + "\n点击前往「算力与额度」查看详情"}
                onClick={() => go("/fleet")}
              >
                <StatusDot
                  status={
                    colabSummary.totalBalance < 100
                      ? "offline"
                      : colabSummary.anyStale
                        ? "idle"
                        : "online"
                  }
                />
                <span>
                  Colab · {formatCu(colabSummary.totalBalance)} CU
                  {colabSummary.totalActive > 0
                    ? ` (${colabSummary.totalActive}运行)`
                    : ""}
                </span>
              </Button>
            )}
            {paseo?.available && (
              <Button
                className="ghost paseoPill"
                title={
                  paseo.desktop_installed
                    ? "打开独立 Paseo 桌面端"
                    : "刷新 Paseo 状态"
                }
                onClick={() =>
                  act(async () => {
                    if (paseo.desktop_installed) {
                      await api("paseo/open", "POST", {});
                    } else {
                      refresh();
                    }
                  })
                }
              >
                <StatusDot status={paseo.running ? "online" : "offline"} />
                <span>
                  Paseo
                  {paseo.running && Array.isArray(paseo.agents)
                    ? ` · ${paseo.agents.length}`
                    : ""}
                </span>
                {paseo.desktop_installed && <ExternalLink size={11} />}
              </Button>
            )}
            <span className="connection">
              <StatusDot status={live ? "online" : "offline"} />
              {live ? "已连接" : "重连中"}
            </span>
          </div>
        </header>
        {!paseoMounted && page.url === "/" && (
          <div className="view">
            <PhoneAgentList
              agents={paseo?.agents || []}
              running={Boolean(paseo?.running)}
              updatedAt={pageCollectedAt}
              load={() => setPaseoMounted(true)}
            />
          </div>
        )}
        {paseoMounted && (
          <div
            className="view agentView"
            style={{ display: page.url === "/" ? "flex" : "none" }}
          >
            {paseo === null || (paseo.running && paseo.ui_url) ? (
              <iframe
                className="paseoFrame"
                title="Paseo 工作台"
                src={paseo?.ui_url || "/_paseo/"}
                allow="microphone; clipboard-read; clipboard-write"
              />
            ) : (
              <div className="paseoOffline">
                <div className="paseoOfflineCard">
                  <h2>Paseo 工作台未就绪</h2>
                  <p>
                    {!paseo.available
                      ? "未检测到 paseo CLI，请先安装 @getpaseo/cli 与 Paseo 桌面端。"
                      : !paseo.running
                        ? "服务器上的 Paseo daemon 当前未运行，点击下方按钮可在后台启动并立即接入。"
                        : "未检测到 Paseo 桌面端静态前端资源（app-dist）。"}
                  </p>
                  <pre>paseo daemon run</pre>
                  <div className="actions">
                    {paseo.available && !paseo.running && (
                      <Button
                        className="primary"
                        onClick={() => act(() => api("paseo/start", "POST", {}))}
                      >
                        启动 Paseo 后台服务
                      </Button>
                    )}
                    {paseo.desktop_installed && (
                      <Button
                        onClick={() => act(() => api("paseo/open", "POST", {}))}
                      >
                        <ExternalLink size={13} />
                        打开独立桌面端
                      </Button>
                    )}
                    <Button onClick={refresh}>
                      <RefreshCw size={13} />
                      重新检测
                    </Button>
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
        {page.url !== "/" && (
          <div className="view" key={loc.pathname + loc.search}>
            <Suspense fallback={<div className="viewFallback">加载视图中…</div>}>
              {page.url === "/inbox" ? (
                <InboxView />
              ) : page.url === "/board" ? (
                <BoardView />
              ) : page.url === "/tasks" ? (
                <TasksView />
              ) : page.url === "/learn" ? (
                <LearnView />
              ) : page.url === "/research" ? (
                <ResearchView />
              ) : (
                <FleetView />
              )}
            </Suspense>
          </div>
        )}
      </main>

      {error && !auth && (
        <button className="toast" onClick={() => show("")} role="alert">
          {error} ×
        </button>
      )}
      {palette && <CommandPalette close={() => search(false)} />}
      {auth && (
        <Modal title="工作区访问令牌" close={() => login(false)}>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              sessionStorage.setItem(
                "drover-token",
                String(new FormData(e.currentTarget).get("token")),
              );
              location.reload();
            }}
          >
            <label>
              Bearer Token
              <input name="token" type="password" required autoFocus />
            </label>
            <Button className="primary">连接</Button>
          </form>
        </Modal>
      )}
    </div>
  );
}

function PhoneAgentList({
  agents,
  running,
  updatedAt,
  load,
}: {
  agents: Row[];
  running: boolean;
  updatedAt?: string;
  load: () => void;
}) {
  const sorted = [...agents].sort((a, b) =>
    String(b.created || "").localeCompare(String(a.created || "")),
  );
  return (
    <div className="phoneAgents">
      <div className="phoneAgentsHead">
        <div>
          <strong>Paseo Agent</strong>
          <small>
            {running ? `服务器 daemon 在线 · ${agents.length} 个会话` : "服务器 daemon 未运行"}
            {updatedAt ? ` · 同步于 ${formatShortTime(updatedAt)}` : ""}
          </small>
        </div>
        <Button className="primary" onClick={load} disabled={!running}>
          打开完整工作台
        </Button>
      </div>
      <p className="phoneAgentsHint">
        完整工作台需加载约 4 MB 并解析 25 MB 脚本，手机上首次约需数秒；日常查看与追问推荐 Paseo
        App（relay）或飞书机器人。
      </p>
      {sorted.length === 0 ? (
        <p className="phoneAgentsHint">暂无会话</p>
      ) : (
        <ul>
          {sorted.map((a) => (
            <li key={String(a.id)}>
              <StatusDot status={String(a.status) === "running" ? "online" : "offline"} />
              <div>
                <strong>{String(a.name || a.shortId || a.id)}</strong>
                <small>
                  {String(a.provider || "")} · {String(a.status || "")} ·{" "}
                  {String(a.cwd || "")}
                </small>
              </div>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
