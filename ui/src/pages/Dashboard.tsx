import { useEffect, useState } from "react";
import { api, openSite, type Bench, type Job } from "../api";
import { navigate } from "../App";
import { Meter, ProcessRail } from "../components/Metrics";
import { ago, BenchStatus, duration, JobStatus } from "../components/Status";
import WslImport from "../components/WslImport";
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

  const memUsed = stats?.totals.mem ?? 0;

  return (
    <>
      {error && <div className="banner error">{error}</div>}
      <WslImport />

      {benches.length === 0 ? (
        <div className="empty">
          <h1>Set up your first bench</h1>
          <p className="muted">
            Pick a Frappe version and the apps you need. BenchDesk installs Python, Node, MariaDB, Redis and the bench for you, with no
            terminal needed.
          </p>
          <a className="btn primary big" href="#/new">
            Create a bench
          </a>
        </div>
      ) : (
        <>
          <div className="page-head">
            <div>
              <h1>Benches</h1>
              <p className="muted lede">
                {running} of {benches.length} running
                {memTotal ? `, using ${bytes(memUsed)} of the ${bytes(memTotal)} Docker can use` : ""}
                {stats?.totals.disk ? `. ${bytes(stats.totals.disk)} on disk` : ""}
                {stats?.cache_disk ? `, ${bytes(stats.cache_disk)} of it shared download cache` : ""}.
              </p>
              {memTotal ? <Meter value={memUsed} max={memTotal} label="Memory used by running benches" /> : null}
            </div>
            <div className="spacer" />
            <button className="btn quiet" disabled={running === 0} onClick={stopAll} title="Stop every running bench to free memory">
              Stop all
            </button>
          </div>

          <ul className="benchlist">
            {benches.map((b) => {
              const st = stats?.benches[b.name];
              const isRunning = b.status === "running";
              return (
                <li key={b.name} className={`bench-row ${isRunning ? "is-running" : ""}`}>
                  <a className="bench-id" href={`#/bench/${b.name}`}>
                    <span className="bench-name">{b.name}</span>
                    <span className="muted small">
                      Frappe {b.frappe_version.replace("version-", "")}
                      {b.apps.length ? ` with ${b.apps.map((a) => a.name).join(", ")}` : ""}
                    </span>
                  </a>
                  <div className="bench-state">
                    <BenchStatus bench={b} />
                    {isRunning && <ProcessRail st={st} labels={labels} />}
                  </div>
                  <div className="bench-sites">
                    {b.sites.map((s) => (
                      <button
                        key={s.name}
                        className="sitelink"
                        disabled={!isRunning}
                        title={isRunning ? `Open ${s.name} (logs in as Administrator if needed)` : "Start the bench to open its sites"}
                        onClick={() => openSite(b.name, s.name, s.url, "/app")}
                      >
                        {s.name}
                        {isRunning && <span aria-hidden> ↗</span>}
                      </button>
                    ))}
                    {b.sites.length === 0 && <span className="muted small">No sites</span>}
                  </div>
                  <div className="bench-use small">
                    {isRunning && st?.running ? (
                      <>
                        <span>{bytes(st.mem)}</span>
                        <span className="muted">{st.cpu ?? 0}% CPU</span>
                      </>
                    ) : (
                      <span className="muted">{bytes(st?.disk)} on disk</span>
                    )}
                  </div>
                  <div className="bench-act">
                    {isRunning ? (
                      <button className="btn quiet" disabled={b.busy} onClick={() => act(() => api.stop(b.name))}>
                        Stop
                      </button>
                    ) : (
                      <button
                        className="btn primary"
                        disabled={b.busy || b.status === "creating" || b.status === "error"}
                        onClick={() => act(() => api.start(b.name))}
                      >
                        Start
                      </button>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}

      {jobs.length > 0 && (
        <section className="section">
          <h2>Recent activity</h2>
          <ul className="joblist">
            {jobs.map((j) => (
              <li key={j.id}>
                <a href={`#/job/${j.id}`}>
                  <JobStatus job={j} />
                  <span className="job-title">{j.title}</span>
                  <span className="muted small">{duration(j)}</span>
                  <span className="muted small right">{ago(j.created)}</span>
                </a>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
