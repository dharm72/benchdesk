import { useEffect, useState } from "react";
import { api, type WslFound } from "../api";

/** Benches someone set up by hand in WSL, found by the Windows helper (the installer runs
 *  it). This page can't reach WSL, so the import itself runs from PowerShell. */
export default function WslImport() {
  const [found, setFound] = useState<WslFound | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const load = () => api.wsl().then(setFound).catch(() => {});
    load();
    const t = setInterval(load, 10000); // the installer posts the scan while this page is open
    return () => clearInterval(t);
  }, []);

  if (!found || found.benches.length === 0) return null;
  const command = `irm ${location.origin}${found.helper} | iex`;
  const waiting = found.benches.filter((b) => !b.imported && !b.problem).length;

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      /* the command is on screen to select */
    }
  };

  return (
    <section className="card wsl-import">
      <div className="row">
        <h2 className="grow">Benches found in WSL</h2>
        <button className="btn quiet small-btn" onClick={() => api.wslHide().then(setFound)} title="Hide until the next scan">
          Hide
        </button>
      </div>
      <p className="muted">
        These benches were set up by hand in WSL ({found.distros.join(", ")}). BenchDesk can copy each one: the same Frappe version,
        apps and branches, and the data of every site. The bench in WSL isn't changed.
      </p>
      <ul className="plainlist wsl-list">
        {found.benches.map((b) => (
          <li key={b.key}>
            <div>
              <strong>{b.display_path}</strong> <span className="muted small">in {b.distro}</span>
              {b.imported && (
                <>
                  {" "}
                  <a className="chip" href={`#/bench/${b.imported.bench}`}>
                    Imported as {b.imported.bench}
                  </a>
                </>
              )}
            </div>
            {b.problem ? (
              <div className="err small">{b.problem}</div>
            ) : b.imported ? (
              <div className="muted small">Sites: {b.sites.map((s) => s.to).join(", ") || "none"}</div>
            ) : (
              <div className="small">
                <div>
                  Becomes <strong>{b.bench_name}</strong>, Frappe {b.frappe_version?.replace("version-", "v")}
                  {b.apps.length ? ` with ${b.apps.map((a) => a.name).join(", ")}` : ""}
                </div>
                {b.sites.length > 0 && (
                  <div className="muted">Sites: {b.sites.map((s) => (s.from === s.to ? s.to : `${s.from} → ${s.to}`)).join(", ")}</div>
                )}
                {b.skipped.map((s) => (
                  <div key={s.app} className="err">
                    Not imported: {s.app}: {s.why}
                  </div>
                ))}
                {b.notes.map((n) => (
                  <div key={n} className="warn-text">
                    {n}
                  </div>
                ))}
              </div>
            )}
          </li>
        ))}
      </ul>
      {waiting > 0 && (
        <>
          <p className="small">
            To import, open <strong>PowerShell</strong> and run this. It backs up the sites inside WSL (which this page can't reach), asks
            which benches to bring over, and you can follow each step here.
          </p>
          <div className="row">
            <code className="grow wsl-command">{command}</code>
            <button className="btn" onClick={copy}>
              {copied ? "Copied" : "Copy"}
            </button>
          </div>
        </>
      )}
    </section>
  );
}
