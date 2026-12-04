import { useEffect, useState } from "react";
import { api, restoreUpload, type Bench, type BackupSet, type Job, type RestoreOptions, type SlimTable } from "../api";
import { bytes } from "../lib";

const DEFAULT_OPTS: RestoreOptions = { admin_password: "admin", mute_emails: true, disable_scheduler: true, migrate: true };

const EXTRA_KEY = "benchdesk.slim.extraTables";
const loadExtra = (): string => {
  try {
    return localStorage.getItem(EXTRA_KEY) ?? "";
  } catch {
    return "";
  }
};
const saveExtra = (v: string) => {
  try {
    localStorage.setItem(EXTRA_KEY, v);
  } catch {
    /* storage unavailable: only this restore uses it */
  }
};
/** "Sync Log, tabMy History" -> ["tabSync Log", "tabMy History"] */
const parseExtra = (v: string): string[] =>
  v
    .split(/[,\n]/)
    .map((x) => x.trim())
    .filter(Boolean)
    .map((x) => (x.startsWith("tab") || x.startsWith("__") ? x : `tab${x}`));

/** Slim copy: leave history/log tables empty while restoring (BenchDesk's sqlcut). */
function SlimFields({ opts, setOpts, disabledReason }: { opts: RestoreOptions; setOpts: (o: RestoreOptions) => void; disabledReason?: string }) {
  const [tables, setTables] = useState<SlimTable[]>([]);
  const [open, setOpen] = useState(false);
  const [extra, setExtra] = useState(loadExtra);
  useEffect(() => {
    api.slimTables().then((r) => setTables(r.tables)).catch(() => setTables([]));
  }, []);
  const known = new Set(tables.map((t) => t.table));
  const chosen = opts.skip_tables ?? [];
  const builtIn = chosen.filter((t) => known.has(t));
  const on = chosen.length > 0;
  const recommended = tables.filter((t) => t.recommended).map((t) => t.table);
  const merge = (base: string[], ext: string) => [...new Set([...base, ...parseExtra(ext)])];
  // Re-apply the team's saved extra tables whenever the slim copy is on.
  useEffect(() => {
    if (on && extra && parseExtra(extra).some((t) => !chosen.includes(t))) setOpts({ ...opts, skip_tables: merge(builtIn, extra) });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [on, tables.length]);
  const toggleAll = (v: boolean) => setOpts({ ...opts, skip_tables: v ? merge(recommended, extra) : [] });
  const toggle = (t: string) =>
    setOpts({ ...opts, skip_tables: merge(builtIn.includes(t) ? builtIn.filter((x) => x !== t) : [...builtIn, t], extra) });
  const changeExtra = (v: string) => {
    setExtra(v);
    saveExtra(v);
    setOpts({ ...opts, skip_tables: merge(builtIn, v) });
  };
  return (
    <div className="slim">
      <label className="slim-main">
        <input type="checkbox" checked={on} disabled={!!disabledReason || !tables.length} onChange={(e) => toggleAll(e.target.checked)} />
        <span>
          <strong>Slim copy</strong> <span className="pill green tiny">faster</span>{" "}
          <span className="muted small">
            — leave history and log tables (Version, Deleted Document, Error Log…) empty. Often half the database or more; every
            table still exists, so nothing breaks.
          </span>
          {disabledReason && <div className="err small">{disabledReason}</div>}
        </span>
      </label>
      {on && (
        <>
          <button type="button" className="linkish small" onClick={() => setOpen(!open)}>
            {open ? "▾" : "▸"} {chosen.length} tables left empty. Choose
          </button>
          {open && (
            <>
            <div className="slim-list">
              {tables.map((t) => (
                <label key={t.table} title={t.why}>
                  <input type="checkbox" checked={chosen.includes(t.table)} onChange={() => toggle(t.table)} />
                  <span>
                    {t.label} {!t.recommended && <span className="muted tiny">(optional)</span>}
                    <div className="muted tiny">{t.why}</div>
                  </span>
                </label>
              ))}
            </div>
            <label className="slim-extra">
              <span>
                <strong>Your apps' tables</strong>{" "}
                <span className="muted tiny">
                  — log or history DocTypes from your own apps, comma-separated (e.g. <code>Sync Log, API Request Log</code>).
                  Only add tables nothing else depends on; core tables like User or DocType are refused. Remembered in this browser.
                </span>
              </span>
              <input value={extra} placeholder="Sync Log, API Request Log" onChange={(e) => changeExtra(e.target.value)} />
            </label>
            </>
          )}
        </>
      )}
    </div>
  );
}

/** The "make this copy safe for development" switches, shared by both restore flows. */
function OptionsFields({ opts, setOpts, showKey }: { opts: RestoreOptions; setOpts: (o: RestoreOptions) => void; showKey?: boolean }) {
  return (
    <div className="restore-opts">
      <label>
        <input type="checkbox" checked={opts.mute_emails} onChange={(e) => setOpts({ ...opts, mute_emails: e.target.checked })} />
        <span>
          <strong>Mute emails</strong> <span className="muted small">— a production copy must never email real customers</span>
        </span>
      </label>
      <label>
        <input
          type="checkbox"
          checked={opts.disable_scheduler}
          onChange={(e) => setOpts({ ...opts, disable_scheduler: e.target.checked })}
        />
        <span>
          <strong>Turn the scheduler off</strong> <span className="muted small">— no auto-repeat, syncs or reminders</span>
        </span>
      </label>
      <label>
        <input type="checkbox" checked={opts.migrate} onChange={(e) => setOpts({ ...opts, migrate: e.target.checked })} />
        <span>
          <strong>Migrate</strong> <span className="muted small">— bring the database to this bench's app versions</span>
        </span>
      </label>
      <label>
        <input
          type="checkbox"
          checked={opts.admin_password !== null}
          onChange={(e) => setOpts({ ...opts, admin_password: e.target.checked ? "admin" : null })}
        />
        <span>
          <strong>Set the Administrator password</strong>
          {opts.admin_password !== null ? (
            <input
              className="inline-input"
              value={opts.admin_password}
              onChange={(e) => setOpts({ ...opts, admin_password: e.target.value })}
            />
          ) : (
            <span className="muted small"> — keep the password from the backup</span>
          )}
        </span>
      </label>
      {showKey && (
        <label className="field">
          <span className="small">Backup encryption key (only for encrypted backups)</span>
          <input
            type="password"
            value={opts.encryption_key ?? ""}
            onChange={(e) => setOpts({ ...opts, encryption_key: e.target.value })}
            placeholder="from the source site's site_config.json"
          />
        </label>
      )}
    </div>
  );
}

function when(ts: number) {
  return new Date(ts * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Backups of one site: list, download each file, restore, back up now. */
export function BackupsPanel({ bench, site, running, act }: { bench: Bench; site: string; running: boolean; act: (fn: () => Promise<Job>) => void }) {
  const [open, setOpen] = useState(false);
  const [list, setList] = useState<BackupSet[] | null>(null);
  const [error, setError] = useState("");
  const [restoring, setRestoring] = useState<BackupSet | null>(null);

  useEffect(() => {
    if (!open || !running) return;
    setError("");
    api
      .backups(bench.name, site)
      .then((r) => setList(r.backups))
      .catch((e) => setError(e.message));
  }, [open, running, bench.name, site]);

  return (
    <div className="settings">
      <button className="linkish disclosure" onClick={() => setOpen(!open)}>
        <span className="disc">{open ? "▾" : "▸"}</span> Backups <span className="muted small">download or restore</span>
      </button>
      {open && !running && <div className="muted small">Start the bench to see its backups.</div>}
      {open && running && (
        <>
          {error && <div className="banner error small">{error}</div>}
          <div className="row">
            <button className="btn" disabled={bench.busy} onClick={() => act(() => api.siteOp(bench.name, site, "backup"))}>
              Back up now (with files)
            </button>
            <span className="muted tiny">Stored in the site's private/backups folder inside the bench.</span>
          </div>
          {list === null && !error && <div className="muted small">Loading…</div>}
          {list?.length === 0 && <div className="muted small">No backups yet.</div>}
          {list && list.length > 0 && (
            <table className="table small">
              <thead>
                <tr>
                  <th>Taken</th>
                  <th>Size</th>
                  <th>Download</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {list.map((b) => (
                  <tr key={b.id}>
                    <td>
                      {when(b.mtime)} {b.encrypted && <span className="pill amber tiny">encrypted</span>}
                    </td>
                    <td>{bytes(b.size)}</td>
                    <td className="dl-links">
                      {(["database", "public", "private", "config"] as const).map(
                        (k) =>
                          b.files[k] && (
                            <a key={k} href={api.backupUrl(bench.name, site, b.files[k]!.name)} title={`${b.files[k]!.name} · ${bytes(b.files[k]!.size)}`}>
                              {k === "database" ? "database" : k === "public" ? "public files" : k === "private" ? "private files" : "config"}
                            </a>
                          ),
                      )}
                    </td>
                    <td className="right">
                      <button className="btn small-btn" disabled={bench.busy} onClick={() => setRestoring(b)}>
                        Restore…
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
      {restoring && (
        <RestoreExistingDialog
          site={site}
          backup={restoring}
          onCancel={() => setRestoring(null)}
          onConfirm={(withFiles, opts) => {
            setRestoring(null);
            act(() => api.restoreBackup(bench.name, site, restoring.id, withFiles, opts));
          }}
        />
      )}
    </div>
  );
}

function RestoreExistingDialog({
  site,
  backup,
  onCancel,
  onConfirm,
}: {
  site: string;
  backup: BackupSet;
  onCancel: () => void;
  onConfirm: (withFiles: boolean, opts: RestoreOptions) => void;
}) {
  const hasFiles = !!(backup.files.public || backup.files.private);
  const [withFiles, setWithFiles] = useState(hasFiles);
  const [opts, setOpts] = useState<RestoreOptions>(DEFAULT_OPTS);
  const [sure, setSure] = useState(false);
  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <h3>Restore {site}?</h3>
        <p className="small">
          From the backup of <strong>{when(backup.mtime)}</strong> ({bytes(backup.size)}).
        </p>
        {hasFiles && (
          <label className="small row">
            <input type="checkbox" checked={withFiles} onChange={(e) => setWithFiles(e.target.checked)} /> Also restore
            uploaded files
          </label>
        )}
        <SlimFields opts={opts} setOpts={setOpts} disabledReason={backup.encrypted ? "Encrypted backups can't be slimmed." : undefined} />
        <OptionsFields opts={opts} setOpts={setOpts} showKey={backup.encrypted} />
        <label className="small row warn-confirm">
          <input type="checkbox" checked={sure} onChange={(e) => setSure(e.target.checked)} />
          Everything in {site} since then will be replaced.
        </label>
        <div className="row" style={{ marginTop: 14 }}>
          <div className="spacer" />
          <button className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button className="btn danger-solid" disabled={!sure} onClick={() => onConfirm(withFiles, opts)}>
            Restore
          </button>
        </div>
      </div>
    </div>
  );
}

/** Upload a backup (e.g. from Frappe Cloud or a server) into a new or existing site. */
export function RestoreUpload({ bench, running, onStarted }: { bench: Bench; running: boolean; onStarted: (job: Job) => void }) {
  const [mode, setMode] = useState<"new" | "existing">("new");
  const [newName, setNewName] = useState("");
  const [existing, setExisting] = useState(bench.sites[0]?.name ?? "");
  const [db, setDb] = useState<File | null>(null);
  const [pub, setPub] = useState<File | null>(null);
  const [priv, setPriv] = useState<File | null>(null);
  const [opts, setOpts] = useState<RestoreOptions>(DEFAULT_OPTS);
  const [progress, setProgress] = useState<number | null>(null);
  // Production copies: slim by default
  useEffect(() => {
    api
      .slimTables()
      .then((r) => setOpts((o) => ({ ...o, skip_tables: r.tables.filter((t) => t.recommended).map((t) => t.table) })))
      .catch(() => {});
  }, []);
  const encrypted = !!(opts.encryption_key ?? "").trim();
  useEffect(() => {
    if (encrypted && (opts.skip_tables ?? []).length) setOpts((o) => ({ ...o, skip_tables: [] }));
  }, [encrypted]); // eslint-disable-line react-hooks/exhaustive-deps
  const [error, setError] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);

  useEffect(() => {
    if (mode !== "new" || !newName) return setNameError(null);
    const t = setTimeout(() => api.validateNames({ site: newName }).then((r) => setNameError(r.site ?? null)), 300);
    return () => clearTimeout(t);
  }, [newName, mode]);

  const dbOk = !!db && /\.sql(\.gz)?$/.test(db.name);
  const target = mode === "new" ? newName : existing;
  const ready = running && dbOk && !!target && !(mode === "new" && nameError) && progress === null;

  const start = async () => {
    setError("");
    setProgress(0);
    try {
      const job = await restoreUpload(
        bench.name,
        { site: target, newSite: mode === "new", database: db!, publicFiles: pub, privateFiles: priv },
        opts,
        setProgress,
      );
      onStarted(job);
    } catch (e) {
      setError((e as Error).message);
      setProgress(null);
    }
  };

  return (
    <div className="panel sunken">
      <h3>Restore a backup file</h3>
      <p className="muted small">
        Use backups downloaded from Frappe Cloud, a server (<code>bench --site … backup --with-files</code>) or another
        BenchDesk. Apps the bench doesn't have are removed from the copy.
      </p>
      {!running && <div className="banner warn small">Start the bench first.</div>}
      <div className="row">
        <label className="small row">
          <input type="radio" checked={mode === "new"} onChange={() => setMode("new")} /> Into a new site
        </label>
        <label className="small row" style={{ opacity: bench.sites.length ? 1 : 0.5 }}>
          <input type="radio" checked={mode === "existing"} disabled={!bench.sites.length} onChange={() => setMode("existing")} /> Replace an
          existing site
        </label>
      </div>
      {mode === "new" ? (
        <div className="row">
          <input value={newName} placeholder="prodcopy" className={nameError ? "invalid" : ""} onChange={(e) => setNewName(e.target.value.toLowerCase())} />
          <span className="muted">.localhost</span>
          {nameError && <small className="err">{nameError}</small>}
        </div>
      ) : (
        <select value={existing} onChange={(e) => setExisting(e.target.value)}>
          {bench.sites.map((s) => (
            <option key={s.name}>{s.name}</option>
          ))}
        </select>
      )}
      <div className="file-grid">
        <label className="file-pick">
          <span>Database *</span>
          <input type="file" accept=".gz,.sql" onChange={(e) => setDb(e.target.files?.[0] ?? null)} />
          <small className={db && !dbOk ? "err" : "muted"}>{db ? `${db.name} · ${bytes(db.size)}` : "…-database.sql.gz"}</small>
        </label>
        <label className="file-pick">
          <span>Public files</span>
          <input type="file" accept=".tar,.tgz,.gz" onChange={(e) => setPub(e.target.files?.[0] ?? null)} />
          <small className="muted">{pub ? `${pub.name} · ${bytes(pub.size)}` : "…-files.tar (optional)"}</small>
        </label>
        <label className="file-pick">
          <span>Private files</span>
          <input type="file" accept=".tar,.tgz,.gz" onChange={(e) => setPriv(e.target.files?.[0] ?? null)} />
          <small className="muted">{priv ? `${priv.name} · ${bytes(priv.size)}` : "…-private-files.tar (optional)"}</small>
        </label>
      </div>
      <SlimFields opts={opts} setOpts={setOpts} disabledReason={encrypted ? "Encrypted backups can't be slimmed." : undefined} />
      <OptionsFields opts={opts} setOpts={setOpts} showKey />
      <p className="muted tiny">
        Backup is 50+ GB? Make the slim copy on the server before downloading — see “Huge backups” in the README.
      </p>
      {error && <div className="banner error small">{error}</div>}
      {progress !== null && (
        <div className="upload-progress">
          <div className="meter">
            <div className="meter-fill green" style={{ width: `${progress}%` }} />
          </div>
          <span className="small muted">{progress < 100 ? `Uploading… ${progress}%` : "Upload done, starting restore…"}</span>
        </div>
      )}
      <button className="btn primary" disabled={!ready} onClick={start}>
        Upload and restore
      </button>
    </div>
  );
}
