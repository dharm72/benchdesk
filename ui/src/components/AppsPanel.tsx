import { useEffect, useState } from "react";
import { api, type AppStatus, type Bench, type Job } from "../api";
import { ago } from "./Status";
import { useGitHub } from "./GitHubAccount";

type Act = (fn: () => Promise<Job>) => void;
type LocalChanges = "skip" | "stash";

const short = (url: string) => url.replace(/^https?:\/\//, "").replace(/\.git$/, "");

/** Git state of every app on the bench, with safe update / switch branch / uninstall / remove. */
export default function AppsPanel({ bench, act }: { bench: Bench; act: Act }) {
  const running = bench.status === "running";
  const [apps, setApps] = useState<AppStatus[] | null>(null);
  const [error, setError] = useState("");
  const [mode, setMode] = useState<LocalChanges>("skip");
  const [token, setToken] = useState("");
  const [branchFor, setBranchFor] = useState<string | null>(null);
  const [uninstallFor, setUninstallFor] = useState<AppStatus | null>(null);
  const [removeFor, setRemoveFor] = useState<AppStatus | null>(null);
  const account = useGitHub();
  // Private apps use the connected GitHub account; a token field only without one.
  const hasPrivate = bench.apps.some((a) => a.private) && account !== null && !account.connected;

  const load = () => {
    if (!running) return;
    setError("");
    api
      .appsStatus(bench.name)
      .then((r) => setApps(r.apps))
      .catch((e) => setError((e as Error).message));
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(load, [bench.name, running, bench.busy]);

  if (!running) {
    return (
      <div className="card">
        <div className="muted small">Start the bench to see each app's branch, local changes and available updates.</div>
        <div className="chips">
          <span className="chip">frappe · {bench.frappe_version}</span>
          {bench.apps.map((a) => (
            <span key={a.name} className="chip">
              {a.name} · {a.branch || "default"}
            </span>
          ))}
        </div>
      </div>
    );
  }

  const tok = token || undefined;
  const withChanges = (apps ?? []).filter((a) => a.changed > 0).length;

  return (
    <section className="stack">
      <div className="row">
        <h2>Apps</h2>
        <span className="muted small">Updates are fast-forward only: your commits are never merged or rebased.</span>
        <div className="spacer" />
        <button className="btn ghost" onClick={load} title="Read git state again">
          ↻
        </button>
        <button className="btn primary" disabled={bench.busy || !apps} onClick={() => act(() => api.updateApps(bench.name, [], mode, tok))}>
          Update all
        </button>
      </div>

      <div className="row small update-opts">
        <span className="muted">Apps with uncommitted changes:</span>
        <label>
          <input type="radio" checked={mode === "skip"} onChange={() => setMode("skip")} /> skip them
        </label>
        <label>
          <input type="radio" checked={mode === "stash"} onChange={() => setMode("stash")} /> stash my changes, update, put them back
        </label>
        {withChanges > 0 && (
          <span className="pill amber">
            {withChanges} app{withChanges > 1 ? "s have" : " has"} changes
          </span>
        )}
        {hasPrivate && (
          <input
            type="password"
            className="token"
            placeholder="GitHub token (private apps)"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
        )}
      </div>

      {error && <div className="err small">{error}</div>}
      {!apps && !error && <div className="muted small">Reading git state…</div>}
      {apps && (
        <table className="table apps-table">
          <thead>
            <tr>
              <th>App</th>
              <th>Branch</th>
              <th>Last commit</th>
              <th>State</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {apps.map((a) => (
              <AppRow
                key={a.name}
                a={a}
                busy={bench.busy}
                onUpdate={() => act(() => api.updateApps(bench.name, [a.name], mode, tok))}
                onBranch={() => setBranchFor(branchFor === a.name ? null : a.name)}
                onUninstall={() => setUninstallFor(a)}
                onRemove={() => setRemoveFor(a)}
                branchOpen={branchFor === a.name}
                switcher={
                  <BranchSwitcher
                    bench={bench}
                    app={a}
                    token={tok}
                    mode={mode}
                    onSwitch={(br) => act(() => api.switchBranch(bench.name, a.name, br, mode, tok))}
                  />
                }
              />
            ))}
          </tbody>
        </table>
      )}

      {uninstallFor && (
        <UninstallDialog
          app={uninstallFor}
          onCancel={() => setUninstallFor(null)}
          onConfirm={(site, backup) => {
            setUninstallFor(null);
            act(() => api.uninstallApp(bench.name, site, uninstallFor.name, backup));
          }}
        />
      )}
      {removeFor && (
        <RemoveDialog
          app={removeFor}
          onCancel={() => setRemoveFor(null)}
          onConfirm={() => {
            setRemoveFor(null);
            act(() => api.removeApp(bench.name, removeFor.name));
          }}
        />
      )}
    </section>
  );
}

function AppRow({
  a,
  busy,
  onUpdate,
  onBranch,
  onUninstall,
  onRemove,
  branchOpen,
  switcher,
}: {
  a: AppStatus;
  busy: boolean;
  onUpdate: () => void;
  onBranch: () => void;
  onUninstall: () => void;
  onRemove: () => void;
  branchOpen: boolean;
  switcher: React.ReactNode;
}) {
  const core = a.name === "frappe";
  const siteApps = a.sites.length > 0 && !core;
  return (
    <>
      <tr>
        <td>
          <strong>{a.name}</strong>
          {a.url && <div className="muted tiny">{short(a.url)}</div>}
        </td>
        <td>
          {a.git ? (
            <>
              <code>{a.detached ? `detached @ ${a.commit}` : a.branch}</code>
              {a.upstream && a.upstream.split("/").slice(1).join("/") !== a.branch && <div className="muted tiny">tracks {a.upstream}</div>}
            </>
          ) : (
            <span className="muted small">not a git folder</span>
          )}
        </td>
        <td className="small">
          {a.git && (
            <>
              <code>{a.commit}</code> {a.subject}
              <div className="muted tiny">
                {a.author} · {a.date ? ago(Date.parse(a.date) / 1000) : ""}
              </div>
            </>
          )}
        </td>
        <td className="small state">
          {a.changed > 0 && (
            <span className="pill amber" title={a.changed_files.join("\n") + (a.changed > a.changed_files.length ? "\n…" : "")}>
              {a.changed} changed file{a.changed > 1 ? "s" : ""}
            </span>
          )}
          {!!a.ahead && (
            <span className="pill blue">
              {a.ahead} local commit{a.ahead > 1 ? "s" : ""}
            </span>
          )}
          {!!a.behind && <span className="pill green">{a.behind} to pull</span>}
          {a.stashes > 0 && (
            <span className="pill grey" title="git stash list">
              {a.stashes} stashed
            </span>
          )}
          {a.git && !a.changed && !a.ahead && !a.behind && <span className="muted">clean</span>}
          <div className="muted tiny">
            {a.fetched ? `checked ${ago(a.fetched)}` : "not checked yet"} ·{" "}
            {a.sites.length ? `on ${a.sites.join(", ")}` : "not installed on a site"}
          </div>
        </td>
        <td className="app-actions">
          <button className="btn" disabled={busy || !a.git || a.detached} onClick={onUpdate} title="Fetch and fast-forward this app">
            Update
          </button>
          <button className={`btn ${branchOpen ? "on" : ""}`} disabled={busy || !a.git} onClick={onBranch}>
            Branch…
          </button>
          {!core && (
            <>
              <button
                className="btn"
                disabled={busy || !siteApps}
                onClick={onUninstall}
                title={siteApps ? "" : "Not installed on any site"}
              >
                Uninstall…
              </button>
              <button
                className="btn danger"
                disabled={busy || a.sites.length > 0}
                onClick={onRemove}
                title={a.sites.length ? "Uninstall it from every site first" : "Remove from the bench (the folder is archived)"}
              >
                Remove
              </button>
            </>
          )}
        </td>
      </tr>
      {branchOpen && (
        <tr className="sub">
          <td colSpan={5}>{switcher}</td>
        </tr>
      )}
    </>
  );
}

function BranchSwitcher({
  bench,
  app,
  token,
  mode,
  onSwitch,
}: {
  bench: Bench;
  app: AppStatus;
  token?: string;
  mode: LocalChanges;
  onSwitch: (branch: string) => void;
}) {
  const [branches, setBranches] = useState<string[] | null>(null);
  const [err, setErr] = useState("");
  const [pick, setPick] = useState("");
  useEffect(() => {
    api
      .appBranches(bench.name, app.name, token)
      .then((r) => setBranches(r.branches))
      .catch((e) => setErr((e as Error).message));
  }, [bench.name, app.name, token]);
  const blocked = app.changed > 0 && mode === "skip";
  return (
    <div className="branch-switch">
      <span className="small">Switch {app.name} to</span>
      {branches ? (
        <>
          <input list={`br-${app.name}`} value={pick} placeholder="branch name" onChange={(e) => setPick(e.target.value.trim())} />
          <datalist id={`br-${app.name}`}>
            {branches.map((b) => (
              <option key={b} value={b} />
            ))}
          </datalist>
        </>
      ) : (
        <span className="muted small">{err || "loading branches…"}</span>
      )}
      <button className="btn primary" disabled={!pick || pick === app.branch || blocked} onClick={() => onSwitch(pick)}>
        Switch
      </button>
      <span className="muted tiny">
        {blocked
          ? `${app.name} has ${app.changed} changed file(s): commit them, or choose “stash my changes” above.`
          : "Then: requirements, migrate the sites using it, build, restart. Local commits on your branches are kept."}
      </span>
    </div>
  );
}

function UninstallDialog({
  app,
  onCancel,
  onConfirm,
}: {
  app: AppStatus;
  onCancel: () => void;
  onConfirm: (site: string, backup: boolean) => void;
}) {
  const [site, setSite] = useState(app.sites[0] ?? "");
  const [backup, setBackup] = useState(true);
  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <h3>Uninstall {app.name}</h3>
        <p className="muted small">
          Removes the app's DocTypes and their data from the site. The code stays on the bench, so you can install it again later.
        </p>
        <div className="row">
          <span className="small">From site</span>
          <select value={site} onChange={(e) => setSite(e.target.value)}>
            {app.sites.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </div>
        <label className="small">
          <input type="checkbox" checked={backup} onChange={(e) => setBackup(e.target.checked)} /> Back up the site first (recommended)
        </label>
        <div className="row" style={{ marginTop: 14 }}>
          <div className="spacer" />
          <button className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button className="btn danger-solid" disabled={!site} onClick={() => onConfirm(site, backup)}>
            Uninstall
          </button>
        </div>
      </div>
    </div>
  );
}

function RemoveDialog({ app, onCancel, onConfirm }: { app: AppStatus; onCancel: () => void; onConfirm: () => void }) {
  const [typed, setTyped] = useState("");
  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <h3>Remove {app.name} from the bench?</h3>
        <p className="muted small">
          The app folder is moved to <code>archived/apps/</code> in the bench, so your code (including uncommitted changes) is kept there.
        </p>
        {(app.changed > 0 || !!app.ahead) && (
          <p className="small warn-text">
            {app.name} has {app.changed > 0 ? `${app.changed} changed file(s)` : ""}
            {app.changed > 0 && app.ahead ? " and " : ""}
            {app.ahead ? `${app.ahead} commit(s) not pushed` : ""}. Push them first if you want them on GitHub.
          </p>
        )}
        <p className="small">
          Type <strong>{app.name}</strong> to confirm:
        </p>
        <input autoFocus value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={app.name} />
        <div className="row" style={{ marginTop: 14 }}>
          <div className="spacer" />
          <button className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button className="btn danger-solid" disabled={typed !== app.name} onClick={onConfirm}>
            Remove app
          </button>
        </div>
      </div>
    </div>
  );
}
