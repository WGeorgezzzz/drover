const BJ_OFFSET_MS = 8 * 3600 * 1000;

function pad2(n) {
  return String(n).padStart(2, "0");
}

function toBeijingParts(ms) {
  const d = new Date(ms + BJ_OFFSET_MS);
  return {
    year: d.getUTCFullYear(),
    month: d.getUTCMonth() + 1,
    day: d.getUTCDate(),
    hour: d.getUTCHours(),
    minute: d.getUTCMinutes(),
    second: d.getUTCSeconds(),
  };
}

export function formatShortTime(iso, now = Date.now()) {
  if (!iso) return "—";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return iso;
  const p = toBeijingParts(ts);
  const cur = toBeijingParts(now);
  const yest = toBeijingParts(now - 86400000);
  const sameDay =
    p.year === cur.year && p.month === cur.month && p.day === cur.day;
  const isYesterday =
    p.year === yest.year && p.month === yest.month && p.day === yest.day;
  const hm = `${pad2(p.hour)}:${pad2(p.minute)}`;
  if (sameDay) return `今天 ${hm}`;
  if (isYesterday) return `昨天 ${hm}`;
  if (p.year === cur.year) {
    return `${pad2(p.month)}-${pad2(p.day)} ${hm}`;
  }
  return `${p.year}-${pad2(p.month)}-${pad2(p.day)}`;
}

export function formatFullBeijingTime(iso) {
  if (!iso) return "尚未收集";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return String(iso);
  const p = toBeijingParts(ts);
  return `${p.year}-${pad2(p.month)}-${pad2(p.day)} ${pad2(p.hour)}:${pad2(p.minute)}:${pad2(p.second)} (UTC+8)`;
}

export function formatAgeHint(iso, now = Date.now()) {
  if (!iso) return "";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return "";
  const diffSec = Math.floor((now - ts) / 1000);
  if (diffSec < 60) return "刚刚";
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return `${diffHour} 小时前`;
  const diffDay = Math.floor(diffHour / 24);
  return `${diffDay} 天前`;
}

export function formatCollectedSummary(iso, now = Date.now()) {
  if (!iso) return "尚未收集";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return String(iso);
  return formatShortTime(iso, now);
}

export function formatRelativeReset(iso, now = Date.now()) {
  if (!iso) return "";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return iso;
  const diffMin = Math.ceil((ts - now) / 60000);
  if (diffMin <= 0) return `已于 ${formatShortTime(iso, now)} 重置`;
  if (diffMin < 60) return `${diffMin} 分钟后重置`;
  const hours = Math.floor(diffMin / 60);
  const mins = diffMin % 60;
  if (hours < 24) return mins ? `${hours} 小时 ${mins} 分钟后重置` : `${hours} 小时后重置`;
  const days = Math.floor(hours / 24);
  const remH = hours % 24;
  return remH ? `${days} 天 ${remH} 小时后重置` : `${days} 天后重置`;
}

export function gpuLoadTier(utilPct, usedMb, totalMb) {
  const vramPct = totalMb > 0 ? (usedMb / totalMb) * 100 : 0;
  const peak = Math.max(Number(utilPct) || 0, vramPct);
  if (peak >= 95) return "hot";
  if (peak >= 80) return "warn";
  return "ok";
}
