import { useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  Cpu,
  LayoutGrid,
  List,
  Plus,
  RefreshCw,
  Shield,
} from "lucide-react";
import { act, api, parseRows, refresh, rows, useData, type Row } from "../api/client";
import { extractColabSummary, formatCu } from "../api/colab";
import {
  formatRelativeReset,
  formatShortTime,
  gpuLoadTier,
} from "../api/time.mjs";
import {
  CollectButton,
  CollectedTimeTag,
  Badge,
  Button,
  FilterBar,
  Form,
  Modal,
  PaseoDispatchModal,
  StatusDot,
  type HealthPayload,
} from "../components/ui";

const TIER_ORDER = ["5090", "5090D", "Pro6000D", "4090-48", "4090", "Colab", "H200", "H20", "local"];

function tierRank(t: string) {
  const i = TIER_ORDER.indexOf(t);
  return i >= 0 ? i : 99;
}

function naturalCompare(a: string, b: string) {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: "base" });
}

const LOW_VRAM_FREE_MAX_RATIO = 0.10;
const LOW_VRAM_FREE_MAX_MB = 4800;
const LOW_VRAM_FREE_MAX_UTIL = 10;

interface GpuOwner {
  user: string;
  vram_mb: number;
}

function getGpuOwners(g: Row): GpuOwner[] {
  if (Array.isArray(g.owners)) {
    return (g.owners as Row[])
      .map((o) => ({
        user: String(o?.user || "").trim(),
        vram_mb: Number(o?.vram_mb) || 0,
      }))
      .filter((o) => o.user);
  }
  const pu = String(g.primary_user || "").trim();
  return pu ? [{ user: pu, vram_mb: Number(g.vram_used_mb) || 0 }] : [];
}

function isPureFreeGpu(g: Row) {
  const used = Number(g.vram_used_mb) || 0;
  return getGpuOwners(g).length === 0 && used < 1024;
}

function isLowVramFreeGpu(g: Row) {
  const used = Number(g.vram_used_mb) || 0;
  const total = Math.max(1, Number(g.vram_total_mb) || 1);
  const util = Number(g.util_pct) || 0;
  return (
    !isPureFreeGpu(g) &&
    used / total < LOW_VRAM_FREE_MAX_RATIO &&
    used <= LOW_VRAM_FREE_MAX_MB &&
    util < LOW_VRAM_FREE_MAX_UTIL
  );
}

function isFreeGpu(g: Row) {
  return isPureFreeGpu(g) || isLowVramFreeGpu(g);
}

const QUOTA_LABELS: Record<string, string> = {
  claude: "Claude Code (中转额度)",
  codex: "Codex (GPT-6.2 Astra)",
  agy: "Antigravity (agy)",
  colab: "Google Colab (Compute Units)",
  sub2api: "个人中转站 (sub2api)",
};

export default function FleetView() {
  const hosts = rows("hosts"),
    quota = rows("quota"),
    health = useData<HealthPayload | null>("health", null),
    [id, set] = useState(""),
    [tierFilter, setTierFilter] = useState(""),
    [ownerFilter, setOwnerFilter] = useState(""),
    [onlyFree, setOnlyFree] = useState(false),
    [compact, setCompact] = useState(true),
    [expanded, setExpanded] = useState<Record<string, boolean>>({}),
    [quotaModal, setQuotaModal] = useState(false);

  const allowedHosts = hosts.filter((h) => h.policy !== "restricted");
  const onlineHosts = allowedHosts.filter((h) => h.status === "online");
  const fleetFreshness = health?.collected_at?.["/fleet"];
  const latestHostSeen = hosts.reduce(
    (best, h) =>
      h.last_seen_at && (!best || String(h.last_seen_at) > best)
        ? String(h.last_seen_at)
        : best,
    "",
  );
  const latestQuotaCap = quota.reduce(
    (best, q) =>
      q.captured_at && (!best || String(q.captured_at) > best)
        ? String(q.captured_at)
        : best,
    "",
  );
  const gpuCollectedAt = fleetFreshness?.gpu_at || latestHostSeen;
  const quotaCollectedAt = fleetFreshness?.quota_at || latestQuotaCap;
  const colabSummary = extractColabSummary(quota, hosts);
  const colabByLabel = new Map(colabSummary.accounts.map((a) => [a.label, a]));
  let totalGpus = 0,
    freeGpus = 0,
    pureFreeGpus = 0,
    lowVramFreeGpus = 0;
  const hostMeta = new Map<string, { gpus: Row[]; free: number; owners: Set<string> }>();
  const ownerStats = new Map<
    string,
    { user: string; total: number; heavy: number; low: number; tiers: Record<string, number> }
  >();
  for (const h of hosts) {
    const gpus = parseRows(h.gpus_json);
    const free = gpus.filter(isFreeGpu).length;
    const hostOwners = new Set<string>();
    const tierKey = String(h.gpu_tier || "other");
    for (const g of gpus) {
      const owners = getGpuOwners(g);
      for (const o of owners) hostOwners.add(o.user);
      if (h.policy !== "restricted" && h.status === "online") {
        const isPure = isPureFreeGpu(g);
        const isLow = isLowVramFreeGpu(g);
        if (isPure) pureFreeGpus += 1;
        else if (isLow) lowVramFreeGpus += 1;
        if (owners.length > 0) {
          for (const o of owners) {
            const rec = ownerStats.get(o.user) || {
              user: o.user,
              total: 0,
              heavy: 0,
              low: 0,
              tiers: {},
            };
            rec.total += 1;
            if (isLow) rec.low += 1;
            else rec.heavy += 1;
            rec.tiers[tierKey] = (rec.tiers[tierKey] || 0) + 1;
            ownerStats.set(o.user, rec);
          }
        }
      }
    }
    hostMeta.set(h.id, { gpus, free, owners: hostOwners });
    if (h.policy !== "restricted" && h.status === "online") {
      totalGpus += gpus.length;
      freeGpus += free;
    }
  }
  const rankedOwners = [...ownerStats.values()].sort(
    (a, b) => b.total - a.total || b.heavy - a.heavy || a.user.localeCompare(b.user),
  );

  const allTiers = [...new Set(hosts.map((h) => h.gpu_tier || "other"))].sort(
    (a, b) => tierRank(a) - tierRank(b) || naturalCompare(a, b),
  );
  const tierItems: [string, string][] = [
    ["", "全部"],
    ...allTiers.map((t): [string, string] => [t, t === "local" ? "服务器" : t]),
  ];

  const visibleHosts = hosts.filter((h) => {
    if (tierFilter && (h.gpu_tier || "other") !== tierFilter) return false;
    if (ownerFilter) {
      if (h.policy === "restricted" || h.status !== "online") return false;
      if (!hostMeta.get(h.id)?.owners.has(ownerFilter)) return false;
    }
    if (onlyFree) {
      if (h.policy === "restricted" || h.status !== "online") return false;
      return (hostMeta.get(h.id)?.free || 0) > 0;
    }
    return true;
  });

  const visibleTiers = [
    ...new Set(visibleHosts.map((h) => h.gpu_tier || "other")),
  ].sort((a, b) => tierRank(a) - tierRank(b) || naturalCompare(a, b));

  const sortHosts = (list: Row[]) =>
    [...list].sort((a, b) => {
      const pa = a.policy === "restricted" ? 1 : 0;
      const pb = b.policy === "restricted" ? 1 : 0;
      if (pa !== pb) return pa - pb;
      return naturalCompare(a.ssh_alias || a.name, b.ssh_alias || b.name);
    });

  const toggleExpand = (hid: string) =>
    setExpanded((prev) => ({ ...prev, [hid]: !prev[hid] }));

  return (
    <>
      <p className="policy">
        <Shield size={14} /> WAM 组策略已启用：日常自动调度使用 5090-12..15 / 5090D-1..6 / 4090 / 4090-48 / Pro6000D / Colab（优先占真空卡；他人低载显存 &lt;10%、≤4.8GB 且利用率 &lt;10% 可兜底视为空卡）；H200 / H20、其他组 5090-16..19 及非 1–6 的 5090D 禁止派发与自动轮询。
      </p>
      <FilterBar>
        <div className="tabs" role="tablist">
          {tierItems.map(([k, l]) => (
            <button
              key={k || "all"}
              type="button"
              role="tab"
              aria-selected={tierFilter === k}
              className={tierFilter === k ? "selected" : ""}
              onClick={() => setTierFilter(k)}
            >
              {l}
            </button>
          ))}
        </div>
        <Button
          className={onlyFree ? "primary" : ""}
          onClick={() => setOnlyFree((v) => !v)}
        >
          {onlyFree ? "仅看空闲卡 · 开" : "仅看空闲卡"}
        </Button>
        <Button
          title={compact ? "切换到逐卡明细列表" : "切换到紧凑双列网格"}
          onClick={() => setCompact((v) => !v)}
        >
          {compact ? <List size={13} /> : <LayoutGrid size={13} />}
          {compact ? "展开明细" : "紧凑网格"}
        </Button>
        <span className="fleetSummary nowrap" title={`纯物理真空卡 ${pureFreeGpus} 张 + 他人低载兜底卡 ${lowVramFreeGpus} 张`}>
          在线 <code>{onlineHosts.length}</code> /{" "}
          <code>{allowedHosts.length}</code> 台 · 可用空卡{" "}
          <code>{freeGpus}</code> / <code>{totalGpus}</code>（真空{" "}
          <code>{pureFreeGpus}</code> + 低载{" "}
          <code>{lowVramFreeGpus}</code>）
          {colabSummary.hasData && (
            <span title={colabSummary.tooltip}>
              {" "}
              · Colab 余额 <code>{formatCu(colabSummary.totalBalance)} CU</code>
            </span>
          )}
        </span>
        <div className="actions" style={{ margin: 0, marginLeft: "auto" }}>
          <CollectedTimeTag
            className="sectionCollected"
            at={gpuCollectedAt}
            prefix="算力收集"
            source="GPU 算力采集"
          />
          <CollectButton name="gpu" label="采集算力" />
          <Button onClick={refresh}>
            <RefreshCw size={13} />
            刷新
          </Button>
        </div>
      </FilterBar>
      {rankedOwners.length > 0 && (
        <section className="ownerSummaryPanel" aria-label="按人占卡汇总">
          <div className="ownerSummaryHead">
            <strong>按人占卡汇总</strong>
            <small>
              共 {rankedOwners.length} 位用户占用在线 GPU（点击用户名可筛选并高亮对应机器与卡；重 = ≥10% 显存/利用率或 &gt;4.8GB，低 = &lt;10% 显存且 &lt;10% 利用率可兜底）
            </small>
            {ownerFilter && (
              <Button className="ghost" onClick={() => setOwnerFilter("")}>
                清除筛选：{ownerFilter}
              </Button>
            )}
          </div>
          <div className="ownerChipGrid">
            {rankedOwners.map((o) => {
              const tierSummary = Object.entries(o.tiers)
                .sort((a, b) => tierRank(a[0]) - tierRank(b[0]) || b[1] - a[1])
                .map(([tk, cnt]) => `${tk} ×${cnt}`)
                .join(" · ");
              const active = ownerFilter === o.user;
              return (
                <button
                  key={o.user}
                  type="button"
                  className={
                    "ownerChip" +
                    (active ? " active" : "") +
                    (o.user === "wqz" ? " self" : "")
                  }
                  title={`${o.user}：共 ${o.total} 张（重度 ${o.heavy} · 低显存 ${o.low}）｜${tierSummary}`}
                  onClick={() => setOwnerFilter(active ? "" : o.user)}
                >
                  <span className="ownerName">{o.user}</span>
                  <code className="ownerTotal">{o.total}</code>
                  <small className="ownerSplit">
                    重{o.heavy}
                    {o.low > 0 ? `·低${o.low}` : ""}
                  </small>
                </button>
              );
            })}
          </div>
        </section>
      )}
      {visibleTiers.map((t) => {
        const group = sortHosts(
          visibleHosts.filter((h) => (h.gpu_tier || "other") === t),
        );
        const groupOnline = group.filter(
          (h) => h.policy !== "restricted" && h.status === "online",
        ).length;
        const groupFree = group.reduce(
          (acc, h) =>
            acc + (h.status === "online" ? hostMeta.get(h.id)?.free || 0 : 0),
          0,
        );
        return (
          <section className="fleetGroup" key={t}>
            <h3>
              <Cpu size={14} />
              <span>{t === "local" ? "服务器" : t}</span>
              <small className="nowrap">
                {t === "Colab" && colabSummary.hasData
                  ? `${groupOnline}/${group.length} 在线 · 合计余额 ${formatCu(colabSummary.totalBalance)} CU · ${colabSummary.totalRate.toFixed(2)}/hr · ${colabSummary.totalActive} 活跃会话`
                  : `${groupOnline}/${group.length} 在线 · ${groupFree} 空闲卡`}
              </small>
            </h3>
            <div className={compact ? "hostGrid" : "hostRows"}>
              {group.map((h) => {
                const meta = hostMeta.get(h.id) || { gpus: [], free: 0 };
                const modelLabel = meta.gpus[0]?.name
                  ? String(meta.gpus[0].name)
                  : "";
                const activeArkJobs = meta.gpus.flatMap((g) =>
                  Array.isArray(g.jobs) ? (g.jobs as string[]) : [],
                );
                const showDetails = !compact || !!expanded[h.id];
                return (
                  <div
                    className={
                      "hostCard" +
                      (showDetails ? " detailed" : "") +
                      (h.policy === "restricted"
                        ? " restricted"
                        : h.status === "offline"
                          ? " offline"
                          : "")
                    }
                    key={h.id}
                  >
                    <div className="hostCardHead">
                      <div className="hostCardTitle">
                        <strong>
                          <StatusDot status={h.status} />
                          <span>{h.name}</span>
                        </strong>
                        <small className="clamp1">
                          {h.gpu_tier === "Colab" && h.endpoint
                            ? h.endpoint
                            : modelLabel || h.ssh_alias || h.os}
                          {h.last_seen_at &&
                            ` · ${formatShortTime(h.last_seen_at)}`}
                        </small>
                      </div>
                      <div className="hostCardActions">
                        {h.gpu_tier === "Colab" && (() => {
                          const cb = colabByLabel.get(String(h.name || ""));
                          if (!cb) return null;
                          return (
                            <>
                              <Badge
                                tone={cb.balance < 100 ? "red" : "green"}
                                title={cb.rawText}
                              >
                                {formatCu(cb.balance)} CU
                              </Badge>
                              {cb.rate > 0 && (
                                <Badge tone="blue">
                                  {cb.rate.toFixed(2)}/hr
                                </Badge>
                              )}
                            </>
                          );
                        })()}
                        {activeArkJobs.length > 0 && (
                          <Badge tone="blue" title={activeArkJobs.join(", ")}>
                            {activeArkJobs[0].slice(0, 22)}
                          </Badge>
                        )}
                        {meta.gpus.length > 0 && (
                          <Badge tone={meta.free > 0 ? "green" : ""}>
                            {meta.free}/{meta.gpus.length} 空闲
                          </Badge>
                        )}
                        {compact && meta.gpus.length > 0 && (
                          <Button
                            className="ghost iconOnly"
                            title={showDetails ? "收起明细" : "展开逐卡明细"}
                            onClick={() => toggleExpand(h.id)}
                          >
                            {showDetails ? (
                              <ChevronDown size={14} />
                            ) : (
                              <ChevronRight size={14} />
                            )}
                          </Button>
                        )}
                        <Button
                          disabled={h.policy === "restricted"}
                          onClick={() => set(h.id)}
                        >
                          {h.policy === "restricted" ? "策略禁用" : "启动会话"}
                        </Button>
                      </div>
                    </div>
                    {meta.gpus.length > 0 ? (
                      showDetails ? (
                        <div className="gpuList">
                          {meta.gpus.map((g) => {
                            const used = Number(g.vram_used_mb) || 0;
                            const total = Number(g.vram_total_mb) || 1;
                            const vramPct = Math.min(100, (used / total) * 100);
                            const tier = gpuLoadTier(
                              Number(g.util_pct),
                              used,
                              total,
                            );
                            return (
                              <div className="gpu" key={String(g.index)}>
                                <span className="gpuName" title={String(g.name)}>
                                  GPU {String(g.index)} · {String(g.name)}
                                </span>
                                <div
                                  className={"meter " + tier}
                                  aria-label={`GPU ${g.index} 显存占用`}
                                >
                                  <span
                                    style={{ width: `${vramPct.toFixed(1)}%` }}
                                  />
                                </div>
                                <code className={"gpuStat " + tier}>
                                  {(used / 1024).toFixed(1)} /{" "}
                                  {(total / 1024).toFixed(1)} GB ·{" "}
                                  {String(g.util_pct)}%
                                </code>
                                <small className="clamp1 gpuMeta">
                                  {(() => {
                                    const owners = getGpuOwners(g);
                                    const ownerTxt = owners
                                      .map((o) =>
                                        o.vram_mb > 0
                                          ? `${o.user}(${(o.vram_mb / 1024).toFixed(1)}G)`
                                          : o.user,
                                      )
                                      .join(", ");
                                    const jobTxt =
                                      Array.isArray(g.jobs) && g.jobs.length
                                        ? (g.jobs as string[]).join(", ")
                                        : "";
                                    const parts = [
                                      ownerTxt || "空闲",
                                      jobTxt,
                                      g.temp_c ? `${g.temp_c}°C` : "",
                                    ].filter(Boolean);
                                    return parts.join(" · ");
                                  })()}
                                </small>
                              </div>
                            );
                          })}
                        </div>
                      ) : (
                        <button
                          type="button"
                          className="gpuStrip"
                          title="点击展开每张 GPU 显存与利用率明细"
                          onClick={() => toggleExpand(h.id)}
                        >
                          {meta.gpus.map((g) => {
                            const used = Number(g.vram_used_mb) || 0;
                            const total = Number(g.vram_total_mb) || 1;
                            const vramPct = Math.min(100, (used / total) * 100);
                            const tier = gpuLoadTier(
                              Number(g.util_pct),
                              used,
                              total,
                            );
                            const free = isFreeGpu(g);
                            const owners = getGpuOwners(g);
                            const primaryUser = owners[0]?.user || "";
                            const ownerBadge = primaryUser
                              ? owners.length > 1
                                ? `${primaryUser}+${owners.length - 1}`
                                : primaryUser
                              : "空";
                            const ownerTip = owners.length
                              ? ` · 占用: ${owners.map((o) => `${o.user}${o.vram_mb > 0 ? `(${(o.vram_mb / 1024).toFixed(1)}G)` : ""}`).join(", ")}`
                              : " · 空闲";
                            const ownerMatch =
                              !!ownerFilter &&
                              owners.some((o) => o.user === ownerFilter);
                            return (
                              <span
                                key={String(g.index)}
                                className={
                                  "gpuCell " +
                                  (free ? "free" : tier) +
                                  (ownerMatch ? " ownerMatch" : "")
                                }
                                title={`GPU ${g.index} (${g.name}): ${(used / 1024).toFixed(1)}/${(total / 1024).toFixed(1)} GB · ${g.util_pct}%${g.temp_c ? ` · ${g.temp_c}°C` : ""}${ownerTip}`}
                              >
                                <i
                                  style={{
                                    width: `${Math.max(6, vramPct).toFixed(0)}%`,
                                  }}
                                />
                                <em>
                                  {g.index} · {Math.round(vramPct)}%
                                </em>
                                <b className={primaryUser ? "ownerTag" : "ownerTag isEmpty"}>
                                  {ownerBadge}
                                </b>
                              </span>
                            );
                          })}
                        </button>
                      )
                    ) : (
                      <small className="hostEmpty">
                        {h.policy === "restricted"
                          ? "非 WAM 组主机，策略已硬拦截"
                          : h.gpu_tier === "Colab"
                            ? "按需弹性算力（当前 0 活跃会话，随时可用）"
                            : h.mode === "local" && h.status === "online"
                              ? "控制面服务器（无 GPU，在线正常）"
                              : h.status === "offline"
                                ? "离线或 SSH 暂不可达"
                                : "尚未采集 GPU 指标，点击上方「采集算力」同步"}
                      </small>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        );
      })}
      <div className="subhead">
        <div className="inline">
          <h2>模型订阅与中转额度</h2>
          <CollectedTimeTag
            className="sectionCollected"
            at={quotaCollectedAt}
            prefix="额度收集"
            source="模型额度采集"
          />
        </div>
        <div className="actions" style={{ margin: 0 }}>
          <Button onClick={() => setQuotaModal(true)}>
            <Plus size={13} />
            录入额度
          </Button>
          <CollectButton name="quota" label="采集额度" />
          <Button onClick={refresh}>
            <RefreshCw size={13} />
            手动刷新
          </Button>
        </div>
      </div>
      <div className="quotas">
        {quota.map((q) => {
          const isColab = String(q.provider || "").toLowerCase() === "colab";
          const pct = Math.min(100, Math.max(0, +q.used_pct || 0));
          const barPct = isColab ? Math.max(0, 100 - pct) : pct;
          const qTier = isColab
            ? barPct <= 10
              ? "hot"
              : barPct <= 25
                ? "warn"
                : "brand"
            : pct >= 90
              ? "hot"
              : pct >= 75
                ? "warn"
                : "brand";
          return (
            <section key={q.id}>
              <div className="quotaHead">
                <h3>{q.account_label}</h3>
                <Badge tone={+q.stale ? "amber" : "green"}>
                  {+q.stale ? "数据已过期" : "最近更新"}
                </Badge>
              </div>
              <p>
                {isColab ? (
                  <>
                    <code>
                      {(() => {
                        const cb = colabByLabel.get(String(q.account_label || ""));
                        return cb ? `${formatCu(cb.balance)} CU` : `${q.used_pct}%`;
                      })()}
                    </code>{" "}
                    · {q.remaining_text}
                  </>
                ) : (
                  <>
                    <code>{q.used_pct}%</code> · {q.remaining_text}
                  </>
                )}
              </p>
              <div className={"meter " + qTier}>
                <span style={{ width: `${barPct}%` }} />
              </div>
              <small title={q.captured_at}>
                {q.window_label} · 更新于 {formatShortTime(q.captured_at)}
              </small>
              {q.reset_at && (
                <small title={q.reset_at}>
                  {formatRelativeReset(q.reset_at)}
                </small>
              )}
            </section>
          );
        })}
      </div>
      {id && (() => {
        const h = hosts.find((x) => x.id === id);
        return (
          <PaseoDispatchModal
            initial={{
              title: h ? `${h.name} 算力任务` : "算力任务",
              prompt: h
                ? `目标主机：${h.name}${h.ssh_alias ? ` (SSH: ${h.ssh_alias})` : ""}\n请在该主机上检查 GPU 资源并执行：`
                : "",
            }}
            close={() => set("")}
          />
        );
      })()}
      {quotaModal && (
        <Modal title="录入 / 更新模型额度" close={() => setQuotaModal(false)}>
          <Form
            fields={[
              ["provider", "Provider", QUOTA_LABELS],
              ["used_pct", "已用百分比 (0-100)", "number"],
              ["window_label", "窗口说明"],
              ["remaining_text", "剩余说明"],
            ]}
            initial={{
              provider: "agy",
              used_pct: "20",
              window_label: "Gemini / Claude 配额",
              remaining_text: "剩余 80%",
            }}
            label="保存额度快照"
            submit={async (v) => {
              const prov = String(v.provider || "agy");
              const pct = Math.max(0, Math.min(100, Number(v.used_pct) || 0));
              await act(() =>
                api("quota/snapshot", "POST", {
                  provider: prov,
                  account_label: QUOTA_LABELS[prov] || prov,
                  used_pct: pct,
                  window_label: v.window_label || "手动校准",
                  remaining_text: v.remaining_text || `剩余 ${100 - pct}%`,
                  captured_at: new Date().toISOString(),
                }),
              );
              setQuotaModal(false);
            }}
          />
        </Modal>
      )}
    </>
  );
}
