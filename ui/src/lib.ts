import { useEffect, useRef, useState } from "react";
import { api, type Stats } from "./api";

export function bytes(n: number | null | undefined): string {
  if (n === null || n === undefined || n < 0) return "—";
  if (n < 1024 ** 2) return `${Math.round(n / 1024)} KB`;
  if (n < 1024 ** 3) return `${Math.round(n / 1024 ** 2)} MB`;
  return `${(n / 1024 ** 3).toFixed(n < 10 * 1024 ** 3 ? 1 : 0)} GB`;
}

export function uptime(s: number | null | undefined): string {
  if (s === null || s === undefined) return "—";
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
}

export function secs(s: number): string {
  s = Math.max(0, Math.round(s));
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m ${s % 60}s` : `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

/** Live stats, polled every few seconds while the page is visible. */
export function useStats(intervalMs = 4000): Stats | null {
  const [stats, setStats] = useState<Stats | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>();
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      if (!document.hidden) {
        try {
          const s = await api.stats();
          if (alive) setStats(s);
        } catch {
          /* agent offline banner handles this */
        }
      }
      if (alive) timer.current = setTimeout(tick, intervalMs);
    };
    tick();
    return () => {
      alive = false;
      clearTimeout(timer.current);
    };
  }, [intervalMs]);
  return stats;
}
