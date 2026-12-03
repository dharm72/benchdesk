import { useEffect, useState } from "react";
import { api, openSite, type Bench, type Job } from "../api";
import { navigate } from "../App";
import { MetricTiles, Meter, ProcessDots, downProcesses } from "../components/Metrics";
import { ago, BenchStatus, duration, JobStatus } from "../components/Status";
import { bytes, useStats } from "../lib";

export default function Dashboard() {
  const [benches, setBenches] = useState<Bench[] | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [error, setError] = useState("");
  const stats = useStats();

  const load = () =>
    Promise.all([api.benches(), api.jobs()])
      .then(([b, j]) => {
        setBenches(b);
        setJobs(j.slice(0, 8));
        setError("");
      })
      .catch((e) => setError(e.message));

  useEffect(() => {
    load();
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, []);

  const act = async (fn: () => Promise<Job>) => {
    try {
      const job = await fn();
      navigate(`/job/${job.id}`);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const stopAll = async () => {
    try {
      await api.stopAll();
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (benches === null) return <div className="muted">{error || "Loading…"}</div>;

  const memTotal = stats?.docker.mem_total ?? null;
  const labels = stats?.process_labels ?? {};
  const running = benches.filter((b) => b.status === "running").length;

  return (
    <>
      {error && <div className="banner error">{error}</div>}

      {benches.length > 0 && (
        <div className="summary">
          <div className="sum-item">
            <span className="tile-label">Running</span>
            <span className="tile-value">
              {running} <span className="muted small">of {benches.length}</span>
            </span>
          </div>
          <div className="sum-item wide">
            <span className="tile-label">Memory used by benches</span>
            <span className="tile-value">
              {bytes(stats?.totals.mem ?? 0)} <span className="muted small">of {bytes(memTotal)} given to Docker</span>
            </span>
            <Meter value={stats?.totals.mem ?? 0} max={memTotal} />
          </div>
          <div className="sum-item">
            <span className="tile-label">CPU</span>
            <span className="tile-value">{stats ? `${stats.totals.cpu}%` : "—"}</span>
          </div>
          <div className="sum-item">
            <span className="tile-label">Disk</span>
            <span className="tile-value">{stats?.totals.disk ? bytes(stats.totals.disk) : "—"}</span>
          </div>
          {!!stats?.cache_disk && stats.cache_disk > 0 && (
            <div className="sum-item" title="Python, Node and package downloads shared by all benches, so new benches set up faster">
              <span className="tile-label">Shared cache</span>
              <span className="tile-value">{bytes(stats.cache_disk)}</span>
            </div>
          )}
          <div className="spacer" />
          <button className="btn" disabled={running === 0} onClick={stopAll} title="Stop every running bench to free memory">
            ■ Stop all
          </button>
        </div>
      )}

      {benches.length === 0 ? (
        <div className="empty">
          <div className="empty-icon">▤</div>
          <h2>No benches yet</h2>
          <p className="muted">
            Pick a Frappe version and the apps you need. BenchDesk sets up Python, Node, MariaDB, Redis and the bench for
            you — no terminal needed.
          </p>
          <a className="btn primary big" href="#/new">
            Create your first bench
          </a>
        </div>
      ) : (
        <div className="grid">
          {benches.map((b) => {
            const st = stats?.benches[b.name];
            const down = b.status === "running" && !b.busy ? downProcesses(st) : [];
            return (
              <div key={b.name} className="card bench">
                <div className="row">
                  <a className="bench-name" href={`#/bench/${b.name}`}>
                    {b.name}
                  </a>
                  <span className="chip tiny">{b.frappe_version.replace("version-", "v")}</span>
                  <div className="spacer" />
                  <BenchStatus bench={b} />
                </div>
                <div className="chips">
                  <span className="chip">frappe</span>
                  {b.apps.map((a) => (
                    <span key={a.name} className="chip">
                      {a.name}
                    </span>
                  ))}
                </div>
                <MetricTiles st={st} memTotal={memTotal} />
                <ProcessDots st={st} labels={labels} />
                {down.length > 0 && (
                  <div className="banner warn tiny">
                    Not running: {down.map((d) => labels[d] ?? d).join(", ")} — try Restart.
                  </div>
                )}
                <ul className="sitelist">
                  {b.sites.map((s) => (
                    <li key={s.name} className="row">
                      <span>{s.name}</span>
                      <span className="muted tiny">:{b.web_port}</span>
                      <div className="spacer" />
                      <button
                        className="btn small-btn"
                        disabled={b.status !== "running"}
                        onClick={() => openSite(b.name, s.name, s.url, "/app")}
                      >
                        Open ↗
                      </button>
                    </li>
                  ))}
                  {b.sites.length === 0 && <li className="muted small">No sites yet</li>}
                </ul>
                <div className="row actions">
                  {b.status === "running" ? (
                    <>
                      <button className="btn" disabled={b.busy} onClick={() => act(() => api.stop(b.name))}>
                        ■ Stop
                      </button>
                      <button className="btn" disabled={b.busy} onClick={() => act(() => api.restart(b.name))}>
                        ↻ Restart
                      </button>
                    </>
                  ) : (
                    <button
                      className="btn primary"
                      disabled={b.busy || b.status === "creating" || b.status === "error"}
                      onClick={() => act(() => api.start(b.name))}
                    >
                      ▶ Start
                    </button>
                  )}
                  <div className="spacer" />
                  <a className="btn ghost" href={`#/bench/${b.name}`}>
                    Manage →
                  </a>
                </div>
              </div>
            );
          })}
          <a className="card bench new-card" href="#/new">
            <span className="plus">+</span>
            <span>New bench</span>
          </a>
        </div>
      )}

      {jobs.length > 0 && (
        <section className="section">
          <h3>Recent activity</h3>
          <table className="table">
            <tbody>
              {jobs.map((j) => (
                <tr key={j.id} onClick={() => navigate(`/job/${j.id}`)} className="clickable">
                  <td style={{ width: 100 }}>
                    <JobStatus job={j} />
                  </td>
                  <td>{j.title}</td>
                  <td className="muted">{j.bench}</td>
                  <td className="muted">{duration(j)}</td>
                  <td className="muted right">{ago(j.created)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}
