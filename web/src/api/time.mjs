export function formatShortTime(iso, now = Date.now()) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const pad = (n) => String(n).padStart(2, "0");
  const cur = new Date(now);
  const sameDay =
    d.getFullYear() === cur.getFullYear() &&
    d.getMonth() === cur.getMonth() &&
    d.getDate() === cur.getDate();
  const yest = new Date(now - 86400000);
  const isYesterday =
    d.getFullYear() === yest.getFullYear() &&
    d.getMonth() === yest.getMonth() &&
    d.getDate() === yest.getDate();
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (sameDay) return `今天 ${hm}`;
  if (isYesterday) return `昨天 ${hm}`;
  if (d.getFullYear() === cur.getFullYear()) {
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
  }
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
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
