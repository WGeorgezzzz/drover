import { useEffect, useState } from "react";
// SQLite rows contain scalar columns. Embedded JSON arrays are decoded at their point of use.
export interface Row {
  id: string;
  [column: string]: string;
}
export interface Session extends RowBase {
  messages: Row[];
  queue: Row[];
  approvals: Row[];
  side_chats: Row[];
}
type RowBase = Record<
  | "id"
  | "title"
  | "provider"
  | "model"
  | "host_id"
  | "cwd"
  | "worktree_path"
  | "worktree_branch"
  | "permission_mode"
  | "last_error"
  | "status"
  | "queue_paused",
  string
>;
export const token = () => sessionStorage.getItem("drover-token") || "";
export const artifact = (path: string, host_id = "") =>
  "/api/v1/artifacts/stream?" +
  new URLSearchParams({
    path,
    host_id,
    ...(token() ? { token: token() } : {}),
  });
export async function api<T = Row>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const isGet = method.toUpperCase() === "GET";
  const retryDelays = isGet ? [700, 1800] : [];
  let lastErr: unknown;
  for (let attempt = 0; attempt <= retryDelays.length; attempt++) {
    try {
      const r = await fetch("/api/v1/" + path, {
        method,
        headers: {
          "Content-Type": "application/json",
          ...(token() ? { Authorization: "Bearer " + token() } : {}),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (
        isGet &&
        attempt < retryDelays.length &&
        (r.status === 502 || r.status === 503 || r.status === 504)
      ) {
        await new Promise((res) => setTimeout(res, retryDelays[attempt]));
        continue;
      }
      const v = await r.json();
      if (!v.ok) {
        if (r.status === 401) window.dispatchEvent(new Event("auth"));
        throw Error(v.error?.message || r.statusText);
      }
      return v.data;
    } catch (e) {
      lastErr = e;
      const retryable =
        isGet &&
        attempt < retryDelays.length &&
        (e instanceof TypeError || e instanceof SyntaxError);
      if (!retryable) throw e;
      await new Promise((res) => setTimeout(res, retryDelays[attempt]));
    }
  }
  throw lastErr;
}
export const refresh = () =>
  window.dispatchEvent(
    new CustomEvent("sync", { detail: { prefixes: null } }),
  );
export const refreshScoped = (prefixes?: string[]) =>
  window.dispatchEvent(
    new CustomEvent("sync", {
      detail: { prefixes: prefixes && prefixes.length ? prefixes : null },
    }),
  );
export const report = (err: unknown) =>
  window.dispatchEvent(
    new CustomEvent("notice", {
      detail: String(err instanceof Error ? err.message : err),
    }),
  );
export async function act(fn: () => Promise<unknown>) {
  try {
    await fn();
    refresh();
  } catch (e) {
    report(e);
  }
}
const dataCache = new Map<string, unknown>();
const inflight = new Map<string, Promise<unknown>>();

function fetchCached<T>(path: string): Promise<T> {
  const existing = inflight.get(path);
  if (existing) return existing as Promise<T>;
  const req = api<T>(path)
    .then((v) => {
      dataCache.set(path, v);
      return v;
    })
    .finally(() => {
      inflight.delete(path);
    });
  inflight.set(path, req);
  return req;
}

function matchesPrefix(path: string, prefix: string): boolean {
  return (
    path === prefix ||
    path.startsWith(prefix + "/") ||
    path.startsWith(prefix + "?")
  );
}

export interface DataState<T> {
  data: T;
  loaded: boolean;
  loading: boolean;
}

export function useDataState<T>(path: string, initial: T): DataState<T> {
  const [state, setState] = useState<DataState<T>>(() => {
    const cached = Boolean(path && dataCache.has(path));
    return {
      data: cached ? (dataCache.get(path) as T) : initial,
      loaded: !path || cached,
      loading: Boolean(path && !cached),
    };
  });
  useEffect(() => {
    let alive = true,
      active = false,
      again = false;
    const load = async () => {
      if (active) {
        again = true;
        return;
      }
      active = true;
      if (alive) {
        setState((prev) => (prev.loading ? prev : { ...prev, loading: true }));
      }
      do {
        again = false;
        try {
          const v = await fetchCached<T>(path);
          if (alive) setState({ data: v, loaded: true, loading: false });
        } catch (e) {
          if (alive) {
            setState((prev) => ({ ...prev, loaded: true, loading: false }));
            report(e);
          }
        }
      } while (again && alive);
      active = false;
    };
    const cached = Boolean(path && dataCache.has(path));
    setState({
      data: cached ? (dataCache.get(path) as T) : initial,
      loaded: !path || cached,
      loading: Boolean(path && !cached),
    });
    const onSync = (ev: Event) => {
      const prefixes = (ev as CustomEvent<{ prefixes?: string[] | null }>)
        .detail?.prefixes;
      if (
        Array.isArray(prefixes) &&
        prefixes.length > 0 &&
        !prefixes.some((p) => matchesPrefix(path, p))
      ) {
        return;
      }
      void load();
    };
    if (path) {
      void load();
      window.addEventListener("sync", onSync);
    }
    return () => {
      alive = false;
      window.removeEventListener("sync", onSync);
    };
  }, [path]);
  return state;
}

export function useData<T>(path: string, initial: T): T {
  return useDataState<T>(path, initial).data;
}
export const rows = (path: string) => useData<Row[]>(path, []);
export function parseRows(json: string): Row[] {
  try {
    return JSON.parse(json || "[]");
  } catch {
    return [];
  }
}
export function go(path: string, id = "") {
  const next = path + (id ? "?id=" + encodeURIComponent(id) : "");
  if (window.location.pathname + window.location.search !== next) {
    window.history.pushState(null, "", next);
  }
  window.dispatchEvent(new Event("drover:nav"));
}
export function useLocation() {
  const [loc, setLoc] = useState(() => ({
    pathname: window.location.pathname,
    search: window.location.search,
  }));
  useEffect(() => {
    const syncLoc = () =>
      setLoc({
        pathname: window.location.pathname,
        search: window.location.search,
      });
    window.addEventListener("popstate", syncLoc);
    window.addEventListener("drover:nav", syncLoc);
    return () => {
      window.removeEventListener("popstate", syncLoc);
      window.removeEventListener("drover:nav", syncLoc);
    };
  }, []);
  return loc;
}
export const selected = () =>
  new URLSearchParams(location.search).get("id") || "";
