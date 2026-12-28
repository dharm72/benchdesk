import { useEffect, useState } from "react";
import { api, openSite, type Bench, type BenchStats, type Catalog, type Job, type SavedApp, type SiteSettings } from "../api";
import { BranchSelect, checkProblem, checkSaved, pendingCheck, repoShort, type SavedCheck } from "../components/SavedApps";
import { navigate } from "../App";
import { ago, BenchStatus, duration, JobStatus } from "../components/Status";
import DeleteDialog from "../components/DeleteDialog";
import { BackupsPanel, RestoreUpload } from "../components/Backups";
import LogViewer from "../components/LogViewer";
import AppsPanel from "../components/AppsPanel";
import GitAppForm, { type GitAppDraft } from "../components/GitAppForm";
import NewAppForm from "../components/NewAppForm";
import DependenciesPanel from "../components/DependenciesPanel";
import { MetricTiles, ProcessRail, downProcesses } from "../components/Metrics";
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
      <div className="page-head">
        <div>
          <a className="crumb small" href="#/">
            Benches
          </a>
          <h1>
            {bench.name} <BenchStatus bench={bench} />
          </h1>
          <p className="muted lede">
            Frappe {bench.frappe_version.replace("version-", "")}, MariaDB {bench.mariadb}, web on port {bench.web_port}
          </p>
        </div>
        <div className="spacer" />
        <div className="row">
          {running && bench.sites[0] && (
            <button className="btn primary" onClick={() => openSite(bench.name, bench.sites[0].name, bench.sites[0].url, "/app")}>
              Open {bench.sites.length > 1 ? bench.sites[0].name : "site"} ↗
            </button>
          )}
          {running ? (
            <>
              <button className="btn" disabled={bench.busy} onClick={() => act(() => api.restart(name))}>
                Restart
              </button>
              <button className="btn" disabled={bench.busy} onClick={() => act(() => api.stop(name))}>
                Stop
              </button>
            </>
          ) : (
            <button className="btn primary" disabled={bench.busy || bench.status !== "stopped"} onClick={() => act(() => api.start(name))}>
              Start
            </button>
          )}
          <a
            className={`btn quiet ${running ? "" : "is-disabled"}`}
            href={running ? bench.vscode_uri : undefined}
            aria-disabled={!running}
            title={running ? "Opens the bench in VS Code (needs the Dev Containers extension)" : "Start the bench first, then open it in VS Code"}
          >
            Open in VS Code
          </a>
        </div>
      </div>

      {activeJob && (
        <div className="banner info">
          <strong>{activeJob.title}</strong>
          {activeJob.stalled ? " has had no output for a while." : " is running."} <a href={`#/job/${activeJob.id}`}>View log or cancel</a>
        </div>
      )}
      {failedCreate && (
        <div className="banner error">
          Setup did not finish. <a href={`#/job/${failedCreate.id}`}>Open the log and press Retry</a>; it continues from the step that
          failed.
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
          {jobs.length === 0 && <li className="muted small">Nothing has run on this bench yet.</li>}
        </ul>
      )}

      {tab === "overview" && (
        <div className="danger-zone">
          <button className="btn danger" disabled={bench.busy} onClick={() => setDeleting(true)}>
            Delete bench…
          </button>
          <span className="muted small">Removes its sites, databases and code.</span>
        </div>
      )}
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
  const [panel, setPanel] = useState<"" | "new" | "restore">(bench.sites.length ? "" : "new");
  const benchApps = bench.apps.map((a) => a.name);
  const toggle = (p: "new" | "restore") => setPanel(panel === p ? "" : p);

  return (
    <div className="stack">
      <div className="row">
        <div className="spacer" />
        <button className={`btn ${panel === "new" ? "on" : ""}`} onClick={() => toggle("new")} aria-expanded={panel === "new"}>
          New site
        </button>
        <button className={`btn ${panel === "restore" ? "on" : ""}`} onClick={() => toggle("restore")} aria-expanded={panel === "restore"}>
          Restore a backup file
        </button>
      </div>
      {panel === "new" && (
        <div className="panel sunken">
          <h3>New site</h3>
          <div className="row">
            <input value={siteName} placeholder="mysite" onChange={(e) => setSiteName(e.target.value.toLowerCase())} />
            <span className="muted">.localhost</span>
          </div>
          {benchApps.length > 0 && (
            <div className="chips">
              <span className="muted small">Install</span>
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
          )}
          <button
            className="btn primary"
            disabled={!siteName || bench.busy}
            onClick={() => act(() => api.addSite(bench.name, siteName, siteApps))}
          >
            Create site
          </button>
        </div>
      )}
      {panel === "restore" && <RestoreUpload bench={bench} running={running} onStarted={(job) => navigate(`/job/${job.id}`)} />}
      {bench.sites.map((s) => {
        const missing = benchApps.filter((a) => !s.apps.includes(a));
        return (
          <div key={s.name} className="panel">
            <div className="row">
              <h3>{s.name}</h3>
              <span className="muted small">{s.url}</span>
              <div className="spacer" />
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
            <div className="muted small">Apps: frappe{s.apps.length ? `, ${s.apps.join(", ")}` : ""}</div>
            <div className="row">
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
                  <select
                    value={installPick[s.name] ?? missing[0]}
                    onChange={(e) =>
                      setInstallPick({
                        ...installPick,
                        [s.name]: e.target.value,
                      })
                    }
                  >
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
    </div>
  );
}

type AddMode = "" | "github" | "catalog" | "new";

function AppsTab({ bench, catalog, act }: { bench: Bench; catalog: Catalog; act: Act }) {
  const present = bench.apps.map((a) => a.name);
  const available = catalog.apps.filter((a) => !present.includes(a.name));
  const [mode, setMode] = useState<AddMode>("");
  const [pick, setPick] = useState("");
  const [draft, setDraft] = useState<GitAppDraft | null>(null);
  const [installOn, setInstallOn] = useState<string[]>(bench.sites.map((s) => s.name));
  const [saved, setSaved] = useState<SavedApp[]>([]);
  const [savedCheck, setSavedCheck] = useState<SavedCheck | null>(null);
  const toggle = (m: AddMode) => setMode(mode === m ? "" : m);
  useEffect(() => {
    api.customApps().then((r) => setSaved(r.apps)).catch(() => setSaved([]));
  }, [mode]);
  const savedPick = pick.startsWith("saved:") ? saved.find((a) => a.name === pick.slice(6)) : undefined;
  const checkPick = (app: SavedApp, branch?: string) => {
    setSavedCheck(pendingCheck(bench.frappe_version, branch ?? ""));
    checkSaved(app, bench.frappe_version, branch).then(setSavedCheck);
  };
  const savedProblem = savedPick ? checkProblem(savedCheck ?? undefined) : null;
  const savedMissing = (savedPick?.requires ?? []).filter((r) => !present.includes(r));

  const taken: Record<string, string> = Object.fromEntries(
    ["frappe", ...present].map((n) => [n, `${n} is already on this bench.`]),
  );
  const missingDeps = (draft?.requires ?? []).filter((r) => !present.includes(r));
  const pickMeta = catalog.apps.find((a) => a.name === pick);
  const pickMissing = (pickMeta?.requires ?? []).filter((r) => !present.includes(r));

  const sitesPicker =
    bench.sites.length > 0 ? (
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
    ) : null;

  return (
    <div className="stack">
      <AppsPanel bench={bench} act={act} />
      <DependenciesPanel bench={bench} />

      <div className="row">
        <span className="small muted">Add an app:</span>
        <button className={`btn ${mode === "github" ? "on" : ""}`} onClick={() => toggle("github")} aria-expanded={mode === "github"}>
          From GitHub
        </button>
        <button className={`btn ${mode === "catalog" ? "on" : ""}`} onClick={() => toggle("catalog")} aria-expanded={mode === "catalog"}>
          From the list
        </button>
        <button className={`btn ${mode === "new" ? "on" : ""}`} onClick={() => toggle("new")} aria-expanded={mode === "new"}>
          Create a new app
        </button>
      </div>

      {mode === "github" && (
        <div className="panel sunken">
          <h3>Add an app from GitHub</h3>
          <GitAppForm frappeVersion={bench.frappe_version} taken={taken} onChange={setDraft} autoFocus />
          {draft && missingDeps.length > 0 && (
            <small className="err">Add {missingDeps.join(", ")} to the bench first: {draft.name} needs it.</small>
          )}
          {draft && sitesPicker}
          {draft && (
            <div>
              <button
                className="btn primary"
                disabled={bench.busy || !draft.ready || missingDeps.length > 0}
                onClick={() => {
                  // also remember it, so it is offered on new benches (best effort)
                  api
                    .saveCustomApp(
                      { name: draft.name, title: draft.title, repo: draft.repo, private: draft.private, requires: draft.requires },
                      bench.frappe_version,
                      draft.branch,
                    )
                    .catch(() => undefined);
                  act(() =>
                    api.addApp(
                      bench.name,
                      { name: draft.name, repo: draft.repo, branch: draft.branch, private: draft.private, requires: draft.requires },
                      installOn,
                      draft.token,
                    ),
                  );
                }}
              >
                Add {draft.title || draft.name}
              </button>
              <small className="muted"> It is also saved to your custom apps, for new benches.</small>
            </div>
          )}
        </div>
      )}

      {mode === "catalog" && (
        <div className="panel sunken">
          <h3>Add a standard app or one of your custom apps</h3>
          <label className="field">
            <span>App</span>
            <select
              value={pick}
              onChange={(e) => {
                const v = e.target.value;
                setPick(v);
                setSavedCheck(null);
                const app = v.startsWith("saved:") ? saved.find((a) => a.name === v.slice(6)) : undefined;
                if (app) checkPick(app, app.branches[bench.frappe_version]);
              }}
            >
              <option value="">Choose an app…</option>
              <optgroup label="Standard apps">
                {available.map((a) => (
                  <option key={a.name} value={a.name}>
                    {a.title} ({a.branches[bench.frappe_version]})
                  </option>
                ))}
              </optgroup>
              {saved.some((a) => !present.includes(a.name)) && (
                <optgroup label="Your custom apps">
                  {saved
                    .filter((a) => !present.includes(a.name))
                    .map((a) => (
                      <option key={a.name} value={`saved:${a.name}`}>
                        {a.title || a.name} ({repoShort(a.repo)})
                      </option>
                    ))}
                </optgroup>
              )}
            </select>
            {pickMeta && <small className="muted">{pickMeta.description}</small>}
            {pickMissing.length > 0 && <small className="err">Add {pickMissing.join(", ")} first: {pickMeta?.title} needs it.</small>}
            {savedPick && savedCheck && (
              <div className="row small">
                <span className="muted">Branch:</span>
                {savedCheck.info?.branches.length ? (
                  <BranchSelect check={savedCheck} onPick={(b) => checkPick(savedPick, b)} />
                ) : (
                  <code>{savedCheck.branch || "…"}</code>
                )}
                {savedPick.private && <span className="pill amber tiny">private</span>}
              </div>
            )}
            {savedProblem && <small className={savedCheck?.loading ? "muted" : "err"}>{savedProblem}</small>}
            {savedMissing.length > 0 && <small className="err">Add {savedMissing.join(", ")} first: {savedPick?.title || savedPick?.name} needs it.</small>}
          </label>
          {sitesPicker}
          <div>
            <button
              className="btn primary"
              disabled={
                bench.busy || !pick || pickMissing.length > 0 || (!!savedPick && (!!savedProblem || savedMissing.length > 0 || !savedCheck))
              }
              onClick={() =>
                act(() =>
                  savedPick && savedCheck
                    ? api.addApp(
                        bench.name,
                        {
                          name: savedPick.name,
                          repo: savedPick.repo,
                          branch: savedCheck.branch,
                          private: savedPick.private,
                          requires: savedPick.requires,
                        },
                        installOn,
                      )
                    : api.addApp(bench.name, { name: pick }, installOn),
                )
              }
            >
              Add app
            </button>
          </div>
        </div>
      )}

      {mode === "new" && (
        <div className="panel sunken">
          <h3>Create a new app</h3>
          <NewAppForm bench={bench} knownApps={catalog.apps.map((a) => a.name)} act={act} />
        </div>
      )}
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
    api
      .siteSettings(bench.name, site)
      .then(setData)
      .catch((e) => setError(e.message));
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
      <button className="linkish disclosure" onClick={() => setOpen(!open)}>
        <span className="disc">{open ? "▾" : "▸"}</span> Site settings{" "}
        <span className="muted small">developer mode, server scripts, scheduler, maintenance</span>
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
    <div className="stack loose">
      <section className="pulse">
        <ProcessRail st={st} labels={labels} stopped={!running} big />
        {down.length > 0 ? (
          <p className="small warn-text">
            Not running: {down.map((d) => labels[d] ?? d).join(", ")}.{" "}
            <a
              href="#"
              onClick={(e) => {
                e.preventDefault();
                goto("logs");
              }}
            >
              Check the logs
            </a>
            , then{" "}
            <a
              href="#"
              onClick={(e) => {
                e.preventDefault();
                act(() => api.restart(bench.name));
              }}
            >
              restart the bench
            </a>
            .
          </p>
        ) : (
          <p className="muted small">
            {running ? "Every process of bench start is up." : "The bench is stopped. Start it to run its sites."}
          </p>
        )}
      </section>

      <MetricTiles st={st} memTotal={memTotal} />

      <div className="two-col">
        <section>
          <div className="row">
            <h2>Sites</h2>
            <div className="spacer" />
            <a
              href="#"
              className="small"
              onClick={(e) => {
                e.preventDefault();
                goto("sites");
              }}
            >
              Settings and backups
            </a>
          </div>
          {bench.sites.length === 0 && <p className="muted small">No sites yet.</p>}
          <ul className="plainlist">
            {bench.sites.map((s) => (
              <li key={s.name} className="row">
                <div>
                  <div>{s.name}</div>
                  <div className="muted small">{s.apps.length ? `frappe, ${s.apps.join(", ")}` : "frappe only"}</div>
                </div>
                <div className="spacer" />
                <button className="btn small-btn" disabled={!running} onClick={() => openSite(bench.name, s.name, s.url, "/app")}>
                  Open ↗
                </button>
              </li>
            ))}
          </ul>
        </section>
        <section>
          <h2>Connection details</h2>
          <dl className="kv small">
            <dt>Web</dt>
            <dd>
              <code>http://&lt;site&gt;:{bench.web_port}</code>
            </dd>
            <dt>Socket.io</dt>
            <dd>
              <code>{bench.socketio_port}</code>
            </dd>
            <dt>Database</dt>
            <dd>
              MariaDB {bench.mariadb} in <code>benchdesk-mariadb-{bench.mariadb.replace(".", "-")}</code>
            </dd>
            <dt>Code</dt>
            <dd>
              <code>/workspace/frappe-bench</code> in <code>{bench.container_name}</code>
            </dd>
            <dt>Shell</dt>
            <dd>
              <code>docker exec -it {bench.container_name} bash</code>
            </dd>
          </dl>
        </section>
      </div>
    </div>
  );
}
