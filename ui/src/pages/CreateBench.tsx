import { useEffect, useMemo, useRef, useState } from "react";
import { api, type AppSpec, type Catalog, type Check, type RepoCheck } from "../api";
import { navigate } from "../App";
import Checks, { debounce } from "../components/Checks";
import { askNotificationPermission } from "../components/Toasts";

type SiteDraft = { name: string; apps: string[]; error?: string | null };
type CustomApp = {
  name: string;
  repo: string;
  branch: string;
  private: boolean;
  requires: string;
  check?: RepoCheck | null;
  checking?: boolean;
};

const STEPS = ["Version", "Apps", "Sites", "Review"];
const APP_NAME_RE = /^[a-z][a-z0-9_]*$/;
const REPO_RE = /^(https:\/\/|git@)[\w.@:/~-]+$/;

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
  const [custom, setCustom] = useState<CustomApp[]>([]);
  const [token, setToken] = useState("");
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
  }, []);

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

  const allApps = useMemo(() => [...selected, ...custom.filter((c) => c.name).map((c) => c.name)], [selected, custom]);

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

  const setCustomAt = (i: number, patch: Partial<CustomApp>) =>
    setCustom((cur) => cur.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  const customProblem = (c: CustomApp, i: number): string | null => {
    if (!APP_NAME_RE.test(c.name)) return "App name: lowercase letters, digits and _ (e.g. my_app).";
    if (c.name === "frappe" || catalog.apps.some((a) => a.name === c.name) && selected.includes(c.name))
      return `${c.name} is already selected above.`;
    if (custom.findIndex((x) => x.name === c.name) !== i) return "Listed twice.";
    if (!REPO_RE.test(c.repo)) return "Repo: https://github.com/you/your_app";
    const missing = c.requires
      .split(",")
      .map((x) => x.trim())
      .filter((x) => x && !allApps.includes(x));
    if (missing.length) return `Needs ${missing.join(", ")} — add it too.`;
    return null;
  };

  const checkRepo = async (i: number) => {
    const c = custom[i];
    setCustomAt(i, { checking: true, check: null });
    try {
      const res = await api.validateRepo(c.repo, c.branch || undefined, c.private ? token || undefined : undefined);
      setCustomAt(i, { checking: false, check: res });
      return res.ok;
    } catch (e) {
      setCustomAt(i, { checking: false, check: { ok: false, message: (e as Error).message } });
      return false;
    }
  };

  const nameOk = !!name && !nameError && nameChecked === name;
  const customOk = custom.every((c, i) => !customProblem(c, i));
  const needsToken = custom.some((c) => c.private);
  const sitesOk = sites.every((s) => !localSiteProblem(s.name) && !s.error);
  const canNext = [nameOk && !!version && blocking.length === 0, customOk && (!needsToken || !!token), sitesOk, true][step];

  const next = async () => {
    if (step === 1) {
      // Verify every custom repo/branch before moving on
      const results = await Promise.all(custom.map((c, i) => (c.check?.ok ? Promise.resolve(true) : checkRepo(i))));
      if (results.some((ok) => !ok)) return;
    }
    setStep(step + 1);
  };

  const submit = async (force = false) => {
    askNotificationPermission();
    setSubmitting(true);
    setError("");
    setCanForce(false);
    const apps: AppSpec[] = [
      ...selected.map((n) => ({ name: n })),
      ...custom.map((c) => ({
        name: c.name,
        repo: c.repo,
        branch: c.branch || undefined,
        private: c.private,
        requires: c.requires.split(",").map((x) => x.trim()).filter(Boolean),
      })),
    ];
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

          <h4>Your own apps</h4>
          {custom.map((c, i) => {
            const problem = (c.name || c.repo) ? customProblem(c, i) : null;
            return (
              <div key={i} className="custom-app">
                <div className="custom-row">
                  <input placeholder="app_name" value={c.name} onChange={(e) => setCustomAt(i, { name: e.target.value.trim(), check: null })} />
                  <input
                    className="grow"
                    placeholder="https://github.com/you/your_app"
                    value={c.repo}
                    onChange={(e) => setCustomAt(i, { repo: e.target.value.trim(), check: null })}
                  />
                  <input placeholder="branch" value={c.branch} onChange={(e) => setCustomAt(i, { branch: e.target.value.trim(), check: null })} />
                  <input placeholder="needs (e.g. erpnext)" value={c.requires} onChange={(e) => setCustomAt(i, { requires: e.target.value })} />
                  <label className="small">
                    <input type="checkbox" checked={c.private} onChange={(e) => setCustomAt(i, { private: e.target.checked, check: null })} /> private
                  </label>
                  <button className="btn" disabled={!!problem || !c.repo || c.checking} onClick={() => checkRepo(i)}>
                    {c.checking ? "Checking…" : "Check"}
                  </button>
                  <button className="btn ghost" onClick={() => setCustom(custom.filter((_, j) => j !== i))}>
                    ✕
                  </button>
                </div>
                {problem && <small className="err">{problem}</small>}
                {!problem && c.check && <small className={c.check.ok ? "okmsg" : "err"}>{c.check.ok ? "✓ " : "✕ "}{c.check.message}</small>}
              </div>
            );
          })}
          <button className="btn ghost" onClick={() => setCustom([...custom, { name: "", repo: "", branch: "", private: false, requires: "" }])}>
            + Add app from Git
          </button>
          {needsToken && (
            <label className="field">
              <span>GitHub token (for private repos)</span>
              <input type="password" value={token} onChange={(e) => setToken(e.target.value)} placeholder="ghp_…" />
              <small className="muted">Used only to clone; removed afterwards and hidden in logs.</small>
            </label>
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
                (selected.length + custom.length > readyMade.apps.length ? " and the time to fetch the other apps" : "") +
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
