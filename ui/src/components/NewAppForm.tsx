import { useEffect, useState } from "react";
import { api, type Bench, type Job } from "../api";
import { openGitHubDialog, useGitHub } from "./GitHubAccount";

const LICENSES: Record<string, string> = {
  mit: "MIT",
  "agpl-3.0": "GNU AGPL v3",
  "gpl-3.0": "GNU GPL v3",
  "apache-2.0": "Apache 2.0",
};
const RESERVED = new Set(["frappe", "test", "tests", "apps", "sites", "env", "class", "import", "def", "for", "if", "in", "is", "not", "or", "and", "pass", "return", "with", "while", "try", "lambda"]);

/** "Gurukrupa Tools" -> "gurukrupa_tools" */
export function toAppName(title: string): string {
  let n = title
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (/^\d/.test(n)) n = "app_" + n;
  return n.slice(0, 60);
}

function nameProblem(name: string, taken: string[], known: string[]): string | null {
  if (!name) return "Give the app a name.";
  if (!/^[a-z][a-z0-9_]*$/.test(name)) return "Lowercase letters, digits and underscores, starting with a letter.";
  if (RESERVED.has(name)) return `'${name}' can't be used as an app name.`;
  if (taken.includes(name)) return `${name} is already on this bench.`;
  if (known.includes(name)) return `${name} is the name of a known app; pick another name.`;
  return null;
}

/** bench new-app from a form, optionally with its own GitHub repository. */
export default function NewAppForm({
  bench,
  knownApps,
  act,
}: {
  bench: Bench;
  knownApps: string[];
  act: (fn: () => Promise<Job>) => void;
}) {
  const account = useGitHub();
  const connected = account?.connected ? account : null;
  const [title, setTitle] = useState("");
  const [name, setName] = useState("");
  const [nameEdited, setNameEdited] = useState(false);
  const [description, setDescription] = useState("");
  const [publisher, setPublisher] = useState("");
  const [email, setEmail] = useState("");
  const [license, setLicense] = useState("mit");
  const [branch, setBranch] = useState("develop");
  const [installOn, setInstallOn] = useState<string[]>(bench.sites.map((s) => s.name));
  const [useGitHubRepo, setUseGitHubRepo] = useState(false);
  const [owner, setOwner] = useState("");
  const [privateRepo, setPrivateRepo] = useState(true);

  // Fill publisher, email and owner from the GitHub account (only while empty)
  useEffect(() => {
    if (!connected) return;
    setPublisher((p) => p || connected.name || connected.login);
    setEmail((e) => e || connected.email || "");
    setOwner((o) => o || connected.owners[0] || connected.login);
    setUseGitHubRepo(true);
  }, [connected?.login]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!nameEdited) setName(toAppName(title));
  }, [title, nameEdited]);

  const taken = ["frappe", ...bench.apps.map((a) => a.name)];
  const problems: Record<string, string | null> = {
    title: !title.trim()
      ? "Give the app a title."
      : !/^[A-Za-z][A-Za-z0-9 _]*$/.test(title.trim())
        ? "Start with a letter; use only letters, digits and spaces (Frappe's rule)."
        : title.length > 80
          ? "At most 80 characters."
          : null,
    name: nameProblem(name, taken, knownApps),
    publisher: !publisher.trim() ? "Your name or your company's." : null,
    email: !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim()) ? "A valid email address." : null,
    branch: !/^[A-Za-z0-9._/-]{1,100}$/.test(branch) || branch.includes("..") ? "Letters, digits, '-', '_', '.' and '/'." : null,
    github: useGitHubRepo && !connected ? "Connect your GitHub account first." : useGitHubRepo && !owner ? "Pick an owner." : null,
  };
  const ok = Object.values(problems).every((p) => !p);
  const [touched, setTouched] = useState(false);
  const show = (k: string) => (touched || k === "name") && problems[k];

  const submit = () => {
    setTouched(true);
    if (!ok) return;
    act(() =>
      api.newApp(bench.name, {
        name,
        title: title.trim(),
        description: description.trim(),
        publisher: publisher.trim(),
        email: email.trim(),
        license,
        branch: branch.trim(),
        install_on: installOn,
        github: useGitHubRepo && connected ? { owner, private: privateRepo } : null,
      }),
    );
  };

  return (
    <div className="stack tight">
      <p className="muted small">
        Runs <code>bench new-app</code> on this bench: the app's files, a git repository and a first commit. Open it in VS Code to
        start coding.
      </p>
      <div className="form-grid">
        <label className="field">
          <span>App title</span>
          <input autoFocus value={title} placeholder="Gurukrupa Tools" onChange={(e) => setTitle(e.target.value)} />
          {(show("title") || (title && problems.title)) && <small className="err">{problems.title}</small>}
        </label>
        <label className="field">
          <span>App name</span>
          <input
            value={name}
            className="mono"
            placeholder="gurukrupa_tools"
            onChange={(e) => {
              setNameEdited(true);
              setName(e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"));
            }}
          />
          {name && problems.name ? (
            <small className="err">{problems.name}</small>
          ) : (
            <small className="muted">Folder and Python module name; made from the title.</small>
          )}
        </label>
        <label className="field span-2">
          <span>Description</span>
          <input value={description} placeholder="What the app does, in one line" onChange={(e) => setDescription(e.target.value)} />
        </label>
        <label className="field">
          <span>Publisher</span>
          <input value={publisher} placeholder="Your company" onChange={(e) => setPublisher(e.target.value)} />
          {show("publisher") && <small className="err">{problems.publisher}</small>}
        </label>
        <label className="field">
          <span>Email</span>
          <input type="email" value={email} placeholder="dev@yourcompany.com" onChange={(e) => setEmail(e.target.value)} />
          {show("email") && <small className="err">{problems.email}</small>}
        </label>
        <label className="field">
          <span>License</span>
          <select value={license} onChange={(e) => setLicense(e.target.value)}>
            {Object.entries(LICENSES).map(([k, v]) => (
              <option key={k} value={k}>
                {v}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>Branch</span>
          <input value={branch} onChange={(e) => setBranch(e.target.value.trim())} />
          {show("branch") ? <small className="err">{problems.branch}</small> : <small className="muted">Frappe's apps start on develop.</small>}
        </label>
      </div>

      <div className="subsection">
        <label className="check-line">
          <input type="checkbox" checked={useGitHubRepo} onChange={(e) => setUseGitHubRepo(e.target.checked)} />
          <strong>Create a GitHub repository and push the app to it</strong>
        </label>
        {useGitHubRepo && !connected && (
          <div className="small">
            <span className="muted">BenchDesk needs your GitHub account for this. </span>
            <button className="linkish" onClick={openGitHubDialog}>
              Connect GitHub account
            </button>
          </div>
        )}
        {useGitHubRepo && connected && (
          <div className="form-grid">
            <label className="field">
              <span>Owner</span>
              <select value={owner} onChange={(e) => setOwner(e.target.value)}>
                {connected.owners.map((o) => (
                  <option key={o} value={o}>
                    {o}
                    {o === connected.login ? " (you)" : ""}
                  </option>
                ))}
              </select>
            </label>
            <div className="field">
              <span>Visibility</span>
              <label className="check-line">
                <input type="checkbox" checked={privateRepo} onChange={(e) => setPrivateRepo(e.target.checked)} /> Private repository
              </label>
            </div>
            <div className="field span-2">
              <span className="muted small">
                Repository: <code>github.com/{owner}/{name || "app_name"}</code>. Your team can then add it from its GitHub link.
              </span>
            </div>
          </div>
        )}
      </div>

      {bench.sites.length > 0 && (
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
      )}

      {touched && problems.github && <small className="err">{problems.github}</small>}
      <div>
        <button className="btn primary" disabled={bench.busy || (touched && !ok)} onClick={submit}>
          Create app
        </button>
      </div>
    </div>
  );
}
