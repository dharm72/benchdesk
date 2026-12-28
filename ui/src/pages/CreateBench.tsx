import { useEffect, useMemo, useRef, useState } from "react";
import { api, type AppSpec, type Catalog, type Check, type SavedApp } from "../api";
import { navigate } from "../App";
import Checks, { debounce } from "../components/Checks";
import GitAppForm, { type GitAppDraft } from "../components/GitAppForm";
import { BranchSelect, checkProblem, checkSaved, pendingCheck, repoShort, type SavedCheck } from "../components/SavedApps";
import { askNotificationPermission } from "../components/Toasts";

type SiteDraft = { name: string; apps: string[]; error?: string | null };

const STEPS = ["Version", "Apps", "Sites", "Review"];

function siteFull(name: string) {
  const n = name.trim().toLowerCase().replace(/\.$/, "");
  return n.endsWith(".localhost") ? n : `${n}.localhost`;
}

/** Same rules as the agent (validation.py); the agent checks again on Create. */
function localSiteProblem(name: string): string | null {
  if (!name.trim()) return "Give the site a name.";
  const full = siteFull(name);
  if (full.length > 63) return "Too long (max 63 characters including .localhost).";
  if (!full.split(".").every((l) => /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/.test(l)))
    return "Use lowercase letters, digits and '-' (not at the start or end).";
  return null;
}

export default function CreateBench() {
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [step, setStep] = useState(0);
  const [name, setName] = useState("");
  const [nameError, setNameError] = useState<string | null>(null);
  const [nameChecked, setNameChecked] = useState("");
  const [version, setVersion] = useState("");
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [selected, setSelected] = useState<string[]>(["erpnext"]);
  // Custom apps saved once (agent), offered like the standard ones; `picked` = ticked, checked
  // against the chosen Frappe version. `tokens`: a one-off token typed for a private app.
  const [saved, setSaved] = useState<SavedApp[]>([]);
  const [picked, setPicked] = useState<Record<string, SavedCheck>>({});
  const [tokens, setTokens] = useState<Record<string, string>>({});
  const [showForm, setShowForm] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [draft, setDraft] = useState<GitAppDraft | null>(null);
  const [formKey, setFormKey] = useState(0); // a new key empties the GitHub form after Add
  const [sites, setSites] = useState<SiteDraft[]>([]);
  const [error, setError] = useState("");
  const [canForce, setCanForce] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    api.catalog().then((c) => {
      setCatalog(c);
      const def = Object.entries(c.versions).find(([, v]) => v.default)?.[0] ?? Object.keys(c.versions)[0];
      setVersion(def);
    });
    api
      .customApps()
      .then((r) => setSaved(r.apps))
      .catch(() => setSaved([]));
  }, []);

  /** Check a ticked saved app against `ver` (branch: the one asked for, else remembered/matching). */
  const runCheck = (app: SavedApp, ver: string, branch?: string, token?: string) => {
    setPicked((cur) => ({ ...cur, [app.name]: pendingCheck(ver, branch ?? cur[app.name]?.branch ?? "") }));
    checkSaved(app, ver, branch, token ?? tokens[app.name]).then((res) =>
      setPicked((cur) => (app.name in cur && cur[app.name].version === ver ? { ...cur, [app.name]: res } : cur)),
    );
  };

  // Another Frappe version: check the ticked saved apps again (other branch, other fit).
  useEffect(() => {
    if (!version) return;
    Object.keys(picked).forEach((n) => {
      const app = saved.find((a) => a.name === n);
      if (app && picked[n].version !== version) runCheck(app, version, app.branches[version]);
    });
  }, [version]); // eslint-disable-line react-hooks/exhaustive-deps

  // Pre-start checks for the chosen version
  useEffect(() => {
    if (!version) return;
    setChecks(null);
    api.preflight(version).then((r) => setChecks(r.checks)).catch(() => setChecks([]));
  }, [version]);

  // Bench name: check against existing benches and reserved names as you type
  const checkName = useRef(
    debounce((n: string) => {
      api.validateNames({ bench: n }).then((r) => {
        setNameError(r.bench ?? null);
        setNameChecked(n);
      });
    }, 300),
  ).current;
  useEffect(() => {
    setNameChecked("");
    if (name) checkName(name);
    else setNameError(null);
  }, [name, checkName]);

  // Sites: local rules + unique across all benches
  const checkSites = useRef(
    debounce((drafts: SiteDraft[]) => {
      drafts.forEach((s, i) => {
        const local = localSiteProblem(s.name);
        const dup = drafts.findIndex((x) => siteFull(x.name) === siteFull(s.name)) !== i ? "Same name as another site above." : null;
        if (local || dup) {
          setSites((cur) => cur.map((x, j) => (j === i ? { ...x, error: local || dup } : x)));
          return;
        }
        api.validateNames({ site: s.name }).then((r) =>
          setSites((cur) => cur.map((x, j) => (j === i && x.name === s.name ? { ...x, error: r.site ?? null } : x))),
        );
      });
    }, 300),
  ).current;
  const siteKey = sites.map((s) => s.name).join("|");
  useEffect(() => {
    checkSites(sites);
  }, [siteKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const customNames = saved.map((a) => a.name).filter((n) => n in picked);
  const allApps = useMemo(() => [...selected, ...customNames], [selected, customNames.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setSites((ss) => ss.map((s) => ({ ...s, apps: s.apps.filter((a) => allApps.includes(a)) })));
  }, [allApps]);

  if (!catalog) return <div className="muted">Loading catalog…</div>;
  const v = catalog.versions[version];
  // Same rule as the agent: the fullest ready-made stack whose apps were all chosen.
  const readyMade = (catalog.prebuilt?.stacks ?? [])
    .filter((s) => s.version === version && s.apps.every((a) => selected.includes(a)))
    .sort((a, b) => b.apps.length - a.apps.length)[0];
  const blocking = (checks ?? []).filter((c) => c.status === "fail");

  const toggle = (app: string) => {
    const meta = catalog.apps.find((a) => a.name === app)!;
    if (selected.includes(app)) {
      const dependents = catalog.apps.filter((a) => a.requires.includes(app)).map((a) => a.name);
      setSelected(selected.filter((x) => x !== app && !dependents.includes(x)));
    } else {
      setSelected([...new Set([...selected, ...meta.requires, app])]);
    }
  };

  /** App names already used, so the GitHub form can say so. */
  const taken: Record<string, string> = { frappe: "frappe is always included." };
  catalog.apps.forEach((a) => (taken[a.name] = `${a.title} is a standard app: tick it above.`));
  saved.forEach((a) => (taken[a.name] = `${a.title || a.name} is already in your custom apps: tick it there.`));
  const missingFor = (requires: string[] | undefined) => (requires ?? []).filter((r) => !allApps.includes(r));

  const toggleSaved = (app: SavedApp) => {
    if (app.name in picked) {
      const { [app.name]: _, ...rest } = picked; // eslint-disable-line @typescript-eslint/no-unused-vars
      setPicked(rest);
    } else {
      runCheck(app, version, app.branches[version]);
    }
  };

  const addDraft = async () => {
    if (!draft?.ready) return;
    setSaveError("");
    try {
      const app = await api.saveCustomApp(
        { name: draft.name, title: draft.title, repo: draft.repo, private: draft.private, requires: draft.requires },
        version,
        draft.branch,
      );
      setSaved((cur) => [...cur.filter((a) => a.name !== app.name), app].sort((a, b) => a.name.localeCompare(b.name)));
      if (draft.token) setTokens((t) => ({ ...t, [app.name]: draft.token! }));
      runCheck(app, version, draft.branch, draft.token);
      setDraft(null);
      setFormKey(formKey + 1);
      setShowForm(false);
    } catch (e) {
      setSaveError((e as Error).message);
    }
  };

  const removeSaved = async (app: SavedApp) => {
    if (!window.confirm(`Remove ${app.title || app.name} from your saved custom apps? (Benches that have it keep it.)`)) return;
    try {
      await api.removeCustomApp(app.name);
      setSaved((cur) => cur.filter((a) => a.name !== app.name));
      const { [app.name]: _, ...rest } = picked; // eslint-disable-line @typescript-eslint/no-unused-vars
      setPicked(rest);
    } catch (e) {
      setSaveError((e as Error).message);
    }
  };

  const nameOk = !!name && !nameError && nameChecked === name;
  const customOk = Object.entries(picked).every(([n, c]) => {
    const app = saved.find((a) => a.name === n);
    return !checkProblem(c) && missingFor(app?.requires).length === 0;
  });
  const sitesOk = sites.every((s) => !localSiteProblem(s.name) && !s.error);
  const canNext = [nameOk && !!version && blocking.length === 0, customOk, sitesOk, true][step];

  const next = () => setStep(step + 1);

  const submit = async (force = false) => {
    askNotificationPermission();
    setSubmitting(true);
    setError("");
    setCanForce(false);
    const apps: AppSpec[] = [
      ...selected.map((n) => ({ name: n })),
      ...saved
        .filter((a) => a.name in picked)
        .map((a) => ({
          name: a.name,
          repo: a.repo,
          branch: picked[a.name].branch,
          private: a.private,
          requires: a.requires,
        })),
    ];
    const token = customNames.map((n) => tokens[n]).find(Boolean);
    try {
      const res = await api.createBench({
        name,
        frappe_version: version,
        apps,
        sites: sites.map((s) => ({ name: s.name, apps: s.apps })),
        github_token: token || undefined,
        force,
      });
      navigate(`/job/${res.job.id}`);
    } catch (e) {
      const msg = (e as Error).message;
      setError(msg);
      setCanForce(/GB|Docker|disk|memory/i.test(msg) && !/isn't reachable/.test(msg));
      setSubmitting(false);
    }
  };

  return (
    <div className="wizard">
      <h1>New bench</h1>
      <ol className="wizard-steps">
        {STEPS.map((s, i) => (
          <li key={s} className={i === step ? "active" : i < step ? "done" : ""}>
            {i + 1}. {s}
          </li>
        ))}
      </ol>

      {step === 0 && (
        <div className="card">
          <label className="field">
            <span>Bench name</span>
            <input
              autoFocus
              value={name}
              placeholder="my-bench"
              className={nameError ? "invalid" : nameOk ? "valid" : ""}
              onChange={(e) => setName(e.target.value.toLowerCase().replace(/[^a-z0-9-]/g, "-"))}
            />
            {nameError && <small className="err">{nameError}</small>}
            {nameOk && <small className="okmsg">✓ Available</small>}
          </label>
          <div className="field">
            <span>Frappe version</span>
            <div className="choices">
              {Object.entries(catalog.versions).map(([key, info]) => (
                <button key={key} className={`choice ${version === key ? "on" : ""}`} onClick={() => setVersion(key)}>
                  <strong>{info.label}</strong>
                  <span className="muted small">
                    Python {info.python} · Node {info.node} · MariaDB {info.mariadb}
                  </span>
                </button>
              ))}
            </div>
            <small className="muted">The right Python and Node are installed automatically inside the bench container.</small>
          </div>
          <div className="field">
            <span>Your computer</span>
            <Checks checks={checks} loading />
            {blocking.length > 0 && (
              <small className="err">Fix the item marked ✕ first, then reload this page.</small>
            )}
          </div>
        </div>
      )}

      {step === 1 && (
        <div className="card">
          <p className="muted small">Frappe is always included. Branches are picked to match {v.label}.</p>
          <div className="applist">
            {catalog.apps.map((a) => (
              <label key={a.name} className={`app ${selected.includes(a.name) ? "on" : ""}`}>
                <input type="checkbox" checked={selected.includes(a.name)} onChange={() => toggle(a.name)} />
                <div>
                  <strong>{a.title}</strong> <code className="small">{a.branches[version]}</code>
                  {a.experimental && <span className="pill amber tiny">unpinned</span>}
                  <div className="muted small">{a.description}</div>
                  {a.requires.length > 0 && <div className="muted tiny">needs {a.requires.join(", ")}</div>}
                </div>
              </label>
            ))}
          </div>

          <div className="row custom-apps-head">
            <h4>
              Custom apps {saved.length > 0 && <span className="pill grey tiny">{saved.length}</span>}
            </h4>
          </div>
          <p className="muted small">
            Saved in BenchDesk once, then offered on every new bench. The branch you use for a Frappe version is remembered.
          </p>

          {saved.length === 0 ? (
            <p className="muted small">No custom apps yet. Press “+ Add custom app” and paste a GitHub link.</p>
          ) : (
            <div className="applist">
              {saved.map((a) => {
                const on = a.name in picked;
                const c = picked[a.name];
                const problem = on ? checkProblem(c) : null;
                const missing = on ? missingFor(a.requires) : [];
                const branch = on ? c.branch : a.branches[version];
                return (
                  <label key={a.name} className={`app saved-app ${on ? "on" : ""}`}>
                    <input type="checkbox" checked={on} onChange={() => toggleSaved(a)} />
                    <div className="saved-body">
                      <strong>{a.title || a.name}</strong>{" "}
                      {on && c.info?.branches.length ? (
                        <BranchSelect check={c} onPick={(b) => runCheck(a, version, b)} />
                      ) : (
                        <code className="small">{branch || "branch picked when ticked"}</code>
                      )}
                      {a.private && <span className="pill amber tiny">private</span>}
                      <div className="muted small">
                        <code>{a.name}</code> · {repoShort(a.repo)}
                      </div>
                      {a.requires.length > 0 && <div className="muted tiny">needs {a.requires.join(", ")}</div>}
                      {problem && <small className={c.loading ? "muted" : "err"}>{problem}</small>}
                      {!problem && on && c.info?.compat?.status === "unknown" && (
                        <small className="warn-text">{c.info.compat.message}</small>
                      )}
                      {missing.length > 0 && <small className="err">Needs {missing.join(", ")}: tick it too.</small>}
                    </div>
                    <button
                      className="btn ghost small-btn saved-remove"
                      title="Remove from your saved custom apps"
                      onClick={(e) => {
                        e.preventDefault();
                        removeSaved(a);
                      }}
                    >
                      ✕
                    </button>
                  </label>
                );
              })}
            </div>
          )}

          {showForm ? (
            <>
              <h4>Add an app from GitHub</h4>
              <div className="custom-app">
                <GitAppForm key={formKey} frappeVersion={version} taken={taken} onChange={setDraft} autoFocus />
                {saveError && <small className="err">{saveError}</small>}
                <div className="row">
                  {draft && (
                    <button className="btn primary" disabled={!draft.ready} onClick={addDraft}>
                      Add
                    </button>
                  )}
                  <button
                    className="btn ghost"
                    onClick={() => {
                      setShowForm(false);
                      setDraft(null);
                      setFormKey(formKey + 1);
                    }}
                  >
                    Cancel
                  </button>
                </div>
              </div>
            </>
          ) : (
            <div>
              <button className="btn" onClick={() => setShowForm(true)}>
                + Add custom app
              </button>
            </div>
          )}
          {showForm && draft?.ready && (
            <small className="warn-text">{draft.title || draft.name} is not added yet: press Add, or it won't be on the bench.</small>
          )}
        </div>
      )}

      {step === 2 && (
        <div className="card">
          <p className="muted small">
            Sites get a <code>.localhost</code> address, so they open in your browser with no hosts-file edits. Names must be
            unique across all benches, because browsers keep logins per site name.
          </p>
          {sites.map((s, i) => (
            <div key={i} className="site-draft">
              <div className="row">
                <input
                  value={s.name}
                  placeholder="mysite"
                  className={s.error ? "invalid" : ""}
                  onChange={(e) => setSites(sites.map((x, j) => (j === i ? { ...x, name: e.target.value.toLowerCase(), error: undefined } : x)))}
                />
                <span className="muted">.localhost</span>
                <div className="spacer" />
                <button className="btn ghost" onClick={() => setSites(sites.filter((_, j) => j !== i))}>
                  Remove
                </button>
              </div>
              {s.error && <small className="err">{s.error}</small>}
              <div className="chips">
                {allApps.map((a) => (
                  <label key={a} className={`chip toggle ${s.apps.includes(a) ? "on" : ""}`}>
                    <input
                      type="checkbox"
                      checked={s.apps.includes(a)}
                      onChange={() =>
                        setSites(
                          sites.map((x, j) =>
                            j === i ? { ...x, apps: x.apps.includes(a) ? x.apps.filter((y) => y !== a) : [...x.apps, a] } : x,
                          ),
                        )
                      }
                    />
                    {a}
                  </label>
                ))}
              </div>
            </div>
          ))}
          <button className="btn ghost" onClick={() => setSites([...sites, { name: sites.length ? "" : name || "dev", apps: [...allApps] }])}>
            + Add site
          </button>
        </div>
      )}

      {step === 3 && (
        <div className="card review">
          <dl>
            <dt>Bench</dt>
            <dd>{name}</dd>
            <dt>Version</dt>
            <dd>
              {v.label} (Python {v.python}, Node {v.node}, MariaDB {v.mariadb})
            </dd>
            <dt>Apps</dt>
            <dd>frappe{allApps.length ? ", " + allApps.join(", ") : ""}</dd>
            <dt>Sites</dt>
            <dd>
              {sites.length
                ? sites.map((s) => (
                    <div key={s.name}>
                      {siteFull(s.name)} — {s.apps.join(", ") || "frappe only"}
                    </div>
                  ))
                : "none yet"}
            </dd>
            <dt>Login</dt>
            <dd>Opens as Administrator automatically (password: admin)</dd>
          </dl>
          {(checks ?? []).some((c) => c.status === "warn") && (
            <Checks checks={(checks ?? []).filter((c) => c.status === "warn")} />
          )}
          <p className="muted small">
            {readyMade
              ? `Starts from a ready-made bench (${readyMade.tag}): about 2–5 minutes, plus a one-time download of a few GB` +
                (selected.length + customNames.length > readyMade.apps.length ? " and the time to fetch the other apps" : "") +
                "."
              : "First bench takes 10–25 minutes."}{" "}
            You can close this page; the work keeps running, and you can Cancel or Retry any time.
          </p>
        </div>
      )}

      {error && (
        <div className="banner error">
          {error}
          {canForce && (
            <div>
              <button className="btn danger" disabled={submitting} onClick={() => submit(true)}>
                Create anyway
              </button>
            </div>
          )}
        </div>
      )}

      <div className="row wizard-nav">
        {step > 0 && (
          <button className="btn" onClick={() => setStep(step - 1)}>
            ← Back
          </button>
        )}
        <div className="spacer" />
        {step < 3 ? (
          <button className="btn primary" disabled={!canNext} onClick={next}>
            Next →
          </button>
        ) : (
          <button className="btn primary" disabled={submitting} onClick={() => submit()}>
            {submitting ? "Creating…" : "Create bench"}
          </button>
        )}
      </div>
    </div>
  );
}
