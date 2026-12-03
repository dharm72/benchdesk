import type { Check } from "../api";

const ICON: Record<Check["status"], string> = { ok: "✓", warn: "!", fail: "✕", info: "i" };

/** Pre-start checklist: Docker, memory, disk, downloads… */
export default function Checks({ checks, loading }: { checks: Check[] | null; loading?: boolean }) {
  if (!checks) return <div className="muted small">{loading ? "Checking your computer…" : ""}</div>;
  return (
    <ul className="checks">
      {checks.map((c) => (
        <li key={c.id} className={`check ${c.status}`}>
          <span className="check-icon">{ICON[c.status]}</span>
          <span>
            <strong>{c.label}</strong> <span className="muted">{c.message}</span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/** Debounce helper for "check as you type". */
export function debounce<A extends unknown[]>(fn: (...a: A) => void, ms: number) {
  let t: ReturnType<typeof setTimeout> | undefined;
  return (...a: A) => {
    if (t) clearTimeout(t);
    t = setTimeout(() => fn(...a), ms);
  };
}
