import { useState } from "react";
import { api, type AppDependencies, type Bench } from "../api";

/**
 * What the bench's apps need from each other, read from their code: the order BenchDesk
 * installs them in, cycles, and what each app's developer should change.
 */
export default function DependenciesPanel({ bench }: { bench: Bench }) {
  const [data, setData] = useState<AppDependencies | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const check = () => {
    setLoading(true);
    setError("");
    api
      .appDependencies(bench.name)
      .then(setData)
      .catch((e) => setError((e as Error).message))
      .finally(() => setLoading(false));
  };

  const problems = data ? data.broken.length + Object.keys(data.missing).length : 0;

  return (
    <section className="card stack tight deps">
      <div className="row">
        <h3>App dependencies</h3>
        {data &&
          (problems ? (
            <span className="pill red">{problems} problem{problems > 1 ? "s" : ""}</span>
          ) : data.report.length ? (
            <span className="pill amber">notes for developers</span>
          ) : (
            <span className="pill green">all good</span>
          ))}
        <div className="spacer" />
        <button className="btn" disabled={loading || bench.status !== "running"} onClick={check}>
          {loading ? "Reading the apps…" : data ? "Check again" : "Check"}
        </button>
      </div>
      {!data && !error && (
        <p className="muted small">
          {bench.status === "running" ? "" : "Start the bench, then: "}
          BenchDesk reads every app's DocTypes, fixtures, hooks and imports to find which app needs which. Installs
          follow that order automatically; this shows it, with what each app's developer should fix.
        </p>
      )}
      {error && <small className="err">{error}</small>}
      {data && (
        <>
          <div className="field">
            <span>Install order</span>
            <div className="chips">
              {data.order.map((a, i) => (
                <span key={a} className="chip">
                  {i > 0 && <span className="muted">→ </span>}
                  {a}
                </span>
              ))}
            </div>
          </div>
          {data.broken.length > 0 && (
            <div className="banner error small">
              <strong>These apps need each other</strong>, so no order installs them cleanly. BenchDesk installs them anyway
              (it finishes the cut-off app with <code>install-app --force</code>, then runs <code>migrate</code>), but
              the apps should be fixed:
              <ul>
                {data.broken.map((b) => (
                  <li key={b.app + b.needs}>
                    {b.app} needs {b.needs} ({b.level === "table" ? "child DocTypes in Table fields" : "customizes its DocTypes"};{" "}
                    {b.count} places), and {b.needs} needs {b.app}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {Object.entries(data.missing).map(([a, deps]) => (
            <div key={a} className="banner warn small">
              {a} needs {deps.join(", ")}, which {deps.length > 1 ? "aren't" : "isn't"} on this bench. Add{" "}
              {deps.length > 1 ? "them" : "it"} first, or installing {a} may stop.
            </div>
          ))}
          {data.report.length > 0 && (
            <div className="field">
              <span>For the developers</span>
              <pre className="deps-report">
                {data.report.map((l, i) => (
                  <div key={i} className={l.trimStart().startsWith("!") ? "err" : l.trimStart().startsWith("→") ? "fix" : ""}>
                    {l}
                  </div>
                ))}
              </pre>
            </div>
          )}
        </>
      )}
    </section>
  );
}
