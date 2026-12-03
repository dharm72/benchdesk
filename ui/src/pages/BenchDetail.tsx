import { useEffect, useState } from "react";
import { api, openSite, type Bench, type BenchStats, type Catalog, type Job, type SiteSettings } from "../api";
import { navigate } from "../App";
import { ago, BenchStatus, duration, JobStatus } from "../components/Status";
import DeleteDialog from "../components/DeleteDialog";
import { BackupsPanel, RestoreUpload } from "../components/Backups";
import LogViewer from "../components/LogViewer";
import { MetricTiles, downProcesses } from "../components/Metrics";
import { useStats } from "../lib";

type Tab = "overview" | "sites" | "apps" | "logs" | "terminal" | "jobs";

export default function BenchDetail({ name }: { name: string }) {
  const [bench, setBench] = useState<Bench | null>(null);
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [tab, setTab] = useState<Tab>("overview");
  const [deleting, setDeleting] = useState(false);
  const stats = useStats();
  const [error, setError] = useState("");

  const load = () =>
    Promise.all([api.bench(name), api.jobs(name)])
      .then(([b, j]) => {
        setBench(b);
        setJobs(j);
      })
      .catch((e) => setError(e.message));

  useEffect(() => {
    load();
    api.catalog().then(setCatalog);
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [name]);

  const act = async (fn: () => Promise<Job>) => {
    setError("");
    try {
      const job = await fn();
      navigate(`/job/${job.id}`);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  if (!bench) return <div className="muted">{error || "Loading…"}</div>;
  const running = bench.status === "running";
  const failedCreate = bench.status === "error" ? jobs.find((j) => j.kind === "create") : undefined;
  const activeJob = jobs.find((j) => j.status === "running" || j.status === "queued");

  return (
    <>
      <div className="row head">
        <div>
          <h2>
            {bench.name} <BenchStatus bench={bench} />
          </h2>
          <div className="muted small">
            {bench.frappe_version} · MariaDB {bench.mariadb} · web :{bench.web_port} · socketio :{bench.socketio_port} ·
            container <code>{bench.container_name}</code>
          </div>
        </div>
        <div className="spacer" />
        {running ? (
          <>
            <button className="btn" disabled={bench.busy} onClick={() => act(() => api.restart(name))}>
              ↻ Restart
            </button>
            <button className="btn" disabled={bench.busy} onClick={() => act(() => api.stop(name))}>
              ■ Stop
            </button>
          </>
        ) : (
          <button className="btn primary" disabled={bench.busy || bench.status !== "stopped"} onClick={() => act(() => api.start(name))}>
            ▶ Start
          </button>
        )}
        <a className="btn" href={bench.vscode_uri} title="Needs the VS Code Dev Containers extension">
          Open in VS Code
        </a>
      </div>

      {activeJob && (
        <div className="banner info">
          Working: <strong>{activeJob.title}</strong>{activeJob.stalled ? " (no output for a while)" : ""} —{" "}
          <a href={`#/job/${activeJob.id}`}>view log or cancel</a>
        </div>
      )}
      {failedCreate && (
        <div className="banner error">
          Setup did not finish.{" "}
          <a href={`#/job/${failedCreate.id}`}>Open the log and press Retry</a> — it continues from where it stopped.
        </div>
      )}
      {error && <div className="banner error">{error}</div>}

      <nav className="tabs">
        {(["overview", "sites", "apps", "logs", "terminal", "jobs"] as Tab[]).map((t) => (
          <button key={t} className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
            {t[0].toUpperCase() + t.slice(1)}
          </button>
        ))}
      </nav>

      {tab === "overview" && (
        <OverviewTab
          bench={bench}
          st={stats?.benches[bench.name]}
          memTotal={stats?.docker.mem_total ?? null}
          labels={stats?.process_labels ?? {}}
          act={act}
          goto={setTab}
        />
      )}
      {tab === "sites" && <SitesTab bench={bench} act={act} />}
      {tab === "apps" && catalog && <AppsTab bench={bench} catalog={catalog} act={act} />}
      {tab === "logs" && <LogViewer bench={bench.name} />}
      {tab === "terminal" && <TerminalTab bench={bench} act={act} />}
      {tab === "jobs" && (
        <table className="table">
          <tbody>
            {jobs.map((j) => (
              <tr key={j.id} className="clickable" onClick={() => navigate(`/job/${j.id}`)}>
                <td>
                  <JobStatus job={j} />
                </td>
                <td>{j.title}</td>
                <td className="muted">{duration(j)}</td>
                <td className="muted right">{ago(j.created)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <div className="danger-zone">
        <button className="btn danger" disabled={bench.busy} onClick={() => setDeleting(true)}>
          Delete bench
        </button>
      </div>
      {deleting && (
        <DeleteDialog
          bench={bench}
          onCancel={() => setDeleting(false)}
          onConfirm={() => {
            setDeleting(false);
            act(() => api.remove(name));
          }}
        />
      )}
    </>
  );
}

type Act = (fn: () => Promise<Job>) => void;

function SitesTab({ bench, act }: { bench: Bench; act: Act }) {
  const running = bench.status === "running";
  const [siteName, setSiteName] = useState("");
  const [siteApps, setSiteApps] = useState<string[]>(bench.apps.map((a) => a.name));
  const [installPick, setInstallPick] = useState<Record<string, string>>({});
  const benchApps = bench.apps.map((a) => a.name);

  return (
    <div className="stack">
      {bench.sites.map((s) => {
        const missing = benchApps.filter((a) => !s.apps.includes(a));
        return (
          <div key={s.name} className="card">
            <div className="row">
              <strong>{s.name}</strong>
              <span className="muted small">{s.url}</span>
              <div className="spacer" />
              <span className="muted tiny">auto-login as Administrator</span>
              <button
                className={`btn ${running ? "primary" : ""}`}
                disabled={!running}
                title="Opens as the user already logged in, or as Administrator if nobody is"
                onClick={() => openSite(bench.name, s.name, s.url, "/")}
              >
                Open site ↗
              </button>
              <button className="btn" disabled={!running} onClick={() => openSite(bench.name, s.name, s.url, "/app")}>
                Desk ↗
              </button>
            </div>
            {!running && <div className="muted small">Bench is stopped — click Start above, then open the site.</div>}
            <div className="chips">
              <span className="chip">frappe</span>
              {s.apps.map((a) => (
                <span key={a} className="chip">
                  {a}
                </span>
              ))}
            </div>
            <div className="row actions">
              <button className="btn" disabled={bench.busy} onClick={() => act(() => api.siteOp(bench.name, s.name, "migrate"))}>
                Migrate
              </button>
              <button className="btn" disabled={bench.busy} onClick={() => act(() => api.siteOp(bench.name, s.name, "backup"))}>
                Backup
              </button>
              <button className="btn" disabled={bench.busy} onClick={() => act(() => api.siteOp(bench.name, s.name, "clear-cache"))}>
                Clear cache
              </button>
              {missing.length > 0 && (
                <>
                  <div className="spacer" />
                  <select value={installPick[s.name] ?? missing[0]} onChange={(e) => setInstallPick({ ...installPick, [s.name]: e.target.value })}>
                    {missing.map((a) => (
                      <option key={a}>{a}</option>
                    ))}
                  </select>
                  <button
                    className="btn"
                    disabled={bench.busy}
                    onClick={() => act(() => api.installApp(bench.name, s.name, installPick[s.name] ?? missing[0]))}
                  >
                    Install app
                  </button>
                </>
              )}
            </div>
            <SiteSettingsPanel bench={bench} site={s.name} running={running} />
            <BackupsPanel bench={bench} site={s.name} running={running} act={act} />
          </div>
        );
      })}

      <div className="card">
        <h4>New site</h4>
        <div className="row">
          <input value={siteName} placeholder="mysite" onChange={(e) => setSiteName(e.target.value.toLowerCase())} />
          <span className="muted">.localhost</span>
        </div>
        <div className="chips">
          {benchApps.map((a) => (
            <label key={a} className={`chip toggle ${siteApps.includes(a) ? "on" : ""}`}>
              <input
                type="checkbox"
                checked={siteApps.includes(a)}
                onChange={() => setSiteApps(siteApps.includes(a) ? siteApps.filter((x) => x !== a) : [...siteApps, a])}
              />
              {a}
            </label>
          ))}
        </div>
        <button className="btn primary" disabled={!siteName || bench.busy} onClick={() => act(() => api.addSite(bench.name, siteName, siteApps))}>
          Create site
        </button>
      </div>

      <RestoreUpload bench={bench} running={running} onStarted={(job) => navigate(`/job/${job.id}`)} />
    </div>
  );
}

function AppsTab({ bench, catalog, act }: { bench: Bench; catalog: Catalog; act: Act }) {
  const present = bench.apps.map((a) => a.name);
  const available = catalog.apps.filter((a) => !present.includes(a.name));
  const [pick, setPick] = useState("");
  const [custom, setCustom] = useState({ name: "", repo: "", branch: "", private: false });
  const [token, setToken] = useState("");
  const [installOn, setInstallOn] = useState<string[]>([]);

  const sitesPicker = (
    <div className="chips">
      <span className="muted small">Install on:</span>
      {bench.sites.map((s) => (
        <label key={s.name} className={`chip toggle ${installOn.includes(s.name) ? "on" : ""}`}>
          <input
            type="checkbox"
            checked={installOn.includes(s.name)}
            onChange={() => setInstallOn(installOn.includes(s.name) ? installOn.filter((x) => x !== s.name) : [...installOn, s.name])}
          />
          {s.name}
        </label>
      ))}
    </div>
  );

  return (
    <div className="stack">
      <table className="table">
        <thead>
          <tr>
            <th>App</th>
            <th>Branch</th>
            <th>Repo</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>frappe</td>
            <td>
              <code>{bench.frappe_version}</code>
            </td>
            <td className="muted small">github.com/frappe/frappe</td>
          </tr>
          {bench.apps.map((a) => (
            <tr key={a.name}>
              <td>
                {a.name} {a.private && <span className="pill grey tiny">private</span>}
              </td>
              <td>
                <code>{a.branch || "default"}</code>
              </td>
              <td className="muted small">{a.repo.replace("https://", "")}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="card">
        <h4>Add an app</h4>
        <div className="row">
          <select value={pick} onChange={(e) => setPick(e.target.value)}>
            <option value="">From catalog…</option>
            {available.map((a) => (
              <option key={a.name} value={a.name} disabled={a.requires.some((r) => !present.includes(r))}>
                {a.title} ({a.branches[bench.frappe_version]}){a.requires.some((r) => !present.includes(r)) ? ` — needs ${a.requires.join(", ")}` : ""}
              </option>
            ))}
          </select>
          <span className="muted small">or from Git:</span>
          <input placeholder="app_name" value={custom.name} onChange={(e) => setCustom({ ...custom, name: e.target.value })} />
          <input className="grow" placeholder="https://github.com/you/app" value={custom.repo} onChange={(e) => setCustom({ ...custom, repo: e.target.value })} />
          <input placeholder="branch" value={custom.branch} onChange={(e) => setCustom({ ...custom, branch: e.target.value })} />
          <label className="small">
            <input type="checkbox" checked={custom.private} onChange={(e) => setCustom({ ...custom, private: e.target.checked })} /> private
          </label>
        </div>
        {custom.private && (
          <input type="password" placeholder="GitHub token" value={token} onChange={(e) => setToken(e.target.value)} />
        )}
        {bench.sites.length > 0 && sitesPicker}
        <button
          className="btn primary"
          disabled={bench.busy || (!pick && !(custom.name && custom.repo))}
          onClick={() =>
            act(() =>
              api.addApp(
                bench.name,
                pick ? { name: pick } : { name: custom.name, repo: custom.repo, branch: custom.branch || undefined, private: custom.private },
                installOn,
                token || undefined,
              ),
            )
          }
        >
          Add app
        </button>
      </div>
    </div>
  );
}


function TerminalTab({ bench, act }: { bench: Bench; act: Act }) {
  const [cmd, setCmd] = useState("bench ");
  const examples = [
    "bench version",
    ...bench.sites.slice(0, 1).flatMap((s) => [`bench --site ${s.name} list-apps`, `bench --site ${s.name} execute frappe.ping`]),
    "bench build",
  ];
  return (
    <div className="card">
      <p className="muted small">
        Run any <code>bench</code> command in this bench. For an interactive shell use{" "}
        <code>docker exec -it {bench.container_name} bash</code> or Open in VS Code.
      </p>
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          act(() => api.command(bench.name, cmd));
        }}
      >
        <input className="grow mono" value={cmd} onChange={(e) => setCmd(e.target.value)} />
        <button className="btn primary" disabled={bench.busy || !cmd.startsWith("bench ")}>
          Run
        </button>
      </form>
      <div className="chips">
        {examples.map((x) => (
          <button key={x} className="chip clickable mono" onClick={() => setCmd(x)}>
            {x}
          </button>
        ))}
      </div>
    </div>
  );
}

function SiteSettingsPanel({ bench, site, running }: { bench: Bench; site: string; running: boolean }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<SiteSettings | null>(null);
  const [saving, setSaving] = useState<string>("");
  const [error, setError] = useState("");
  const [pw, setPw] = useState("");
  const [pwMsg, setPwMsg] = useState("");

  useEffect(() => {
    if (!open || !running) return;
    setError("");
    api.siteSettings(bench.name, site).then(setData).catch((e) => setError(e.message));
  }, [open, running, bench.name, site]);

  const toggle = async (key: string, value: boolean) => {
    setSaving(key);
    setError("");
    try {
      setData(await api.setSiteSetting(bench.name, site, key, value));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving("");
    }
  };

  const changePw = async () => {
    setPwMsg("");
    try {
      await api.setAdminPassword(bench.name, site, pw);
      setPw("");
      setPwMsg("Password changed.");
    } catch (e) {
      setPwMsg((e as Error).message);
    }
  };

  return (
    <div className="settings">
      <button className="linkish small" onClick={() => setOpen(!open)}>
        {open ? "▾" : "▸"} Settings — developer mode, server scripts, scheduler, maintenance…
      </button>
      {open && !running && <div className="muted small">Start the bench to view and change settings.</div>}
      {open && running && (
        <>
          {error && <div className="banner error small">{error}</div>}
          {!data && !error && <div className="muted small">Reading settings…</div>}
          {data && (
            <div className="toggles">
              {data.settings.map((st) => {
                const v = data.values[st.key];
                return (
                  <label key={st.key} className={`toggle-row ${saving === st.key ? "saving" : ""}`}>
                    <span className="switch">
                      <input
                        type="checkbox"
                        checked={!!v}
                        disabled={!!saving || v === null || bench.busy}
                        onChange={(e) => toggle(st.key, e.target.checked)}
                      />
                      <span className="slider" />
                    </span>
                    <span>
                      <strong>{st.label}</strong>
                      {saving === st.key && <span className="muted small"> saving…</span>}
                      {v === null && <span className="muted small"> (unknown)</span>}
                      <div className="muted small">{st.help}</div>
                    </span>
                  </label>
                );
              })}
            </div>
          )}
          <div className="row pw">
            <span className="small">Administrator password</span>
            <input type="password" placeholder="new password" value={pw} onChange={(e) => setPw(e.target.value)} />
            <button className="btn" disabled={pw.length < 4 || bench.busy} onClick={changePw}>
              Change
            </button>
            {pwMsg && <span className="small muted">{pwMsg}</span>}
          </div>
        </>
      )}
    </div>
  );
}

function OverviewTab({
  bench,
  st,
  memTotal,
  labels,
  act,
  goto,
}: {
  bench: Bench;
  st?: BenchStats;
  memTotal: number | null;
  labels: Record<string, string>;
  act: Act;
  goto: (t: Tab) => void;
}) {
  const running = bench.status === "running";
  const down = running && !bench.busy ? downProcesses(st) : [];
  return (
    <div className="stack">
      <MetricTiles st={st} memTotal={memTotal} />
      {down.length > 0 && (
        <div className="banner warn">
          Not running: {down.map((d) => labels[d] ?? d).join(", ")}.{" "}
          <a href="#" onClick={(e) => { e.preventDefault(); goto("logs"); }}>Check the logs</a>, then{" "}
          <a href="#" onClick={(e) => { e.preventDefault(); act(() => api.restart(bench.name)); }}>restart the bench</a>.
        </div>
      )}
      <div className="two-col">
        <div className="card">
          <h4>Processes</h4>
          {!running ? (
            <div className="muted small">Bench is stopped.</div>
          ) : !st?.processes ? (
            <div className="muted small">Checking…</div>
          ) : (
            <ul className="proc-list">
              {Object.entries(labels).map(([k, label]) => (
                <li key={k} className={st.processes![k] ? "up" : "down"}>
                  <span className="pdot" />
                  <span>{label}</span>
                  <code className="tiny muted">{k}</code>
                  <span className="spacer" />
                  <span className="small">{st.processes![k] ? "running" : "not running"}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div className="card">
          <h4>Connection details</h4>
          <dl className="kv small">
            <dt>Frappe</dt>
            <dd>{bench.frappe_version}</dd>
            <dt>Web port</dt>
            <dd>{bench.web_port}</dd>
            <dt>Socket.io port</dt>
            <dd>{bench.socketio_port}</dd>
            <dt>Database</dt>
            <dd>
              MariaDB {bench.mariadb} (<code>benchdesk-mariadb-{bench.mariadb.replace(".", "-")}</code>)
            </dd>
            <dt>Container</dt>
            <dd>
              <code>{bench.container_name}</code>
            </dd>
            <dt>Code</dt>
            <dd>
              <code>/workspace/frappe-bench</code> in the container
            </dd>
            <dt>Shell</dt>
            <dd>
              <code>docker exec -it {bench.container_name} bash</code>
            </dd>
          </dl>
        </div>
      </div>
      <div className="card">
        <div className="row">
          <h4 style={{ margin: 0 }}>Sites</h4>
          <div className="spacer" />
          <a href="#" className="small" onClick={(e) => { e.preventDefault(); goto("sites"); }}>Manage sites →</a>
        </div>
        {bench.sites.length === 0 && <div className="muted small">No sites yet.</div>}
        {bench.sites.map((s) => (
          <div key={s.name} className="row site-line">
            <strong>{s.name}</strong>
            <span className="muted small">{s.apps.length ? s.apps.join(", ") : "frappe only"}</span>
            <div className="spacer" />
            <button className="btn small-btn" disabled={!running} onClick={() => openSite(bench.name, s.name, s.url, "/app")}>
              Open ↗
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
