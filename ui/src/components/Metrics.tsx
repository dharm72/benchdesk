import type { BenchStats } from "../api";
import { bytes, uptime } from "../lib";

/** Horizontal usage bar; turns amber/red as it fills. */
export function Meter({ value, max, label }: { value: number; max: number | null; label?: string }) {
  const pct = max ? Math.min(100, (value / max) * 100) : 0;
  const tone = pct > 85 ? "red" : pct > 65 ? "amber" : "green";
  return (
    <div className="meter" title={label}>
      <div className={`meter-fill ${tone}`} style={{ width: `${pct}%` }} />
    </div>
  );
}

const ORDER = ["web", "socketio", "worker", "schedule", "watch"];

/** One dot per Frappe process from `bench start`: green up, red down. */
export function ProcessDots({ st, labels }: { st?: BenchStats; labels: Record<string, string> }) {
  if (!st?.running || !st.processes) return null;
  return (
    <div className="procs">
      {ORDER.map((k) => (
        <span key={k} className={`proc ${st.processes![k] ? "up" : "down"}`} title={`${labels[k] ?? k}: ${st.processes![k] ? "running" : "not running"}`}>
          <span className="pdot" />
          {k}
        </span>
      ))}
    </div>
  );
}

export function downProcesses(st?: BenchStats): string[] {
  if (!st?.running || !st.processes) return [];
  return ORDER.filter((k) => st.processes![k] === false);
}

/** CPU / RAM / disk / uptime tiles for one bench. */
export function MetricTiles({ st, memTotal }: { st?: BenchStats; memTotal: number | null }) {
  const running = !!st?.running;
  return (
    <div className="tiles">
      <div className="tile">
        <span className="tile-label">CPU</span>
        <span className="tile-value">{running ? `${st!.cpu ?? 0}%` : "—"}</span>
      </div>
      <div className="tile">
        <span className="tile-label">Memory</span>
        <span className="tile-value">{running ? bytes(st!.mem) : "—"}</span>
        {running && <Meter value={st!.mem ?? 0} max={memTotal} label={`of ${bytes(memTotal)} given to Docker`} />}
      </div>
      <div className="tile">
        <span className="tile-label">Disk</span>
        <span className="tile-value">{bytes(st?.disk)}</span>
      </div>
      <div className="tile">
        <span className="tile-label">Uptime</span>
        <span className="tile-value">{running ? uptime(st!.uptime) : "stopped"}</span>
      </div>
    </div>
  );
}
