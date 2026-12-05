import type { Row } from "./client";

export interface ColabAccountBalance {
  id: string;
  label: string;
  shortLabel: string;
  balance: number;
  rate: number;
  active: number;
  stale: boolean;
  capturedAt: string;
  rawText: string;
}

export interface ColabBalanceSummary {
  accounts: ColabAccountBalance[];
  totalBalance: number;
  totalRate: number;
  totalActive: number;
  hasData: boolean;
  anyStale: boolean;
  tooltip: string;
}

function parseNumber(raw: string | undefined): number | null {
  if (!raw) return null;
  const v = Number(raw.replace(/,/g, ""));
  return Number.isFinite(v) ? v : null;
}

function parseBalanceFromText(text: string): {
  balance: number | null;
  rate: number;
  active: number;
} {
  const s = String(text || "");
  const balMatch = s.match(/(?:剩余|余额)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*CU/i);
  const rateMatch = s.match(/([0-9]+(?:\.[0-9]+)?)\s*\/\s*hr/i);
  const actMatch = s.match(/(\d+)\s*活跃/);
  return {
    balance: parseNumber(balMatch?.[1]),
    rate: parseNumber(rateMatch?.[1]) ?? 0,
    active: actMatch ? Number(actMatch[1]) : 0,
  };
}

function toShortLabel(label: string): string {
  if (/云端|ADC/i.test(label)) return "云端 ADC";
  if (/本机|Windows|Win/i.test(label)) return "本机 Win";
  return label.replace(/^Google\s+/i, "").replace(/^Colab\s*/i, "").trim() || "Colab";
}

export function formatCu(val: number): string {
  if (!Number.isFinite(val)) return "0";
  return val >= 1000
    ? val.toLocaleString("en-US", { maximumFractionDigits: 1 })
    : val.toFixed(1);
}

export function extractColabSummary(
  quota: Row[],
  hosts: Row[] = [],
): ColabBalanceSummary {
  const byKey = new Map<string, ColabAccountBalance>();

  for (const q of quota || []) {
    if (String(q.provider || "").toLowerCase() !== "colab") continue;
    const label = String(q.account_label || "Google Colab");
    const parsed = parseBalanceFromText(String(q.remaining_text || ""));
    if (parsed.balance === null) continue;
    byKey.set(label, {
      id: String(q.id || label),
      label,
      shortLabel: toShortLabel(label),
      balance: parsed.balance,
      rate: parsed.rate,
      active: parsed.active,
      stale: Boolean(+q.stale),
      capturedAt: String(q.captured_at || ""),
      rawText: String(q.remaining_text || ""),
    });
  }

  for (const h of hosts || []) {
    if (String(h.gpu_tier || "").toLowerCase() !== "colab") continue;
    const label = String(h.name || "Google Colab");
    const parsed = parseBalanceFromText(String(h.endpoint || ""));
    if (parsed.balance === null) continue;
    const existing = byKey.get(label);
    const hostTs = String(h.last_seen_at || "");
    if (!existing || (hostTs && existing.capturedAt && hostTs > existing.capturedAt)) {
      byKey.set(label, {
        id: String(h.id || label),
        label,
        shortLabel: toShortLabel(label),
        balance: parsed.balance,
        rate: parsed.rate,
        active: parsed.active,
        stale: existing ? existing.stale && h.status !== "online" : h.status !== "online",
        capturedAt: hostTs || existing?.capturedAt || "",
        rawText: String(h.endpoint || ""),
      });
    }
  }

  const accounts = [...byKey.values()].sort((a, b) =>
    a.label.localeCompare(b.label, "zh-Hans-CN"),
  );
  const totalBalance = accounts.reduce((acc, x) => acc + x.balance, 0);
  const totalRate = accounts.reduce((acc, x) => acc + x.rate, 0);
  const totalActive = accounts.reduce((acc, x) => acc + x.active, 0);
  const anyStale = accounts.some((x) => x.stale);
  const tooltip = accounts.length
    ? accounts
        .map(
          (a) =>
            `${a.label}: 剩余 ${formatCu(a.balance)} CU (${a.rate.toFixed(2)}/hr · ${a.active} 活跃)`,
        )
        .join("\n")
    : "尚未采集到 Google Colab Compute Units 余额";

  return {
    accounts,
    totalBalance,
    totalRate,
    totalActive,
    hasData: accounts.length > 0,
    anyStale,
    tooltip,
  };
}
