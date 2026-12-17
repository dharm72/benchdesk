import { useEffect, useRef, useState } from "react";
import { api, type RepoInfo } from "../api";
import { openGitHubDialog, useGitHub } from "./GitHubAccount";

/** What the form hands to its parent. `ready` = it can be added as is. */
export type GitAppDraft = {
  ready: boolean;
  problem: string | null;
  name: string;
  title: string | null;
  repo: string;
  branch: string;
  private: boolean;
  requires: string[];
  token?: string;
};

const majorLabel = (m: number | null) => (m ? `Frappe v${m}` : "");

/**
 * Add an app from GitHub: paste the link, and BenchDesk reads the app name, the
 * branches, whether the repository is private, and whether the chosen branch
 * works with this Frappe version.
 */
export default function GitAppForm({
  frappeVersion,
  taken,
  onChange,
  autoFocus,
}: {
  frappeVersion: string;
  /** App names already on the bench or chosen elsewhere, with why. */
  taken: Record<string, string>;
  onChange: (draft: GitAppDraft | null) => void;
  autoFocus?: boolean;
}) {
  const account = useGitHub();
  const connected = !!account?.connected;
  const [link, setLink] = useState("");
  const [token, setToken] = useState("");
  const [info, setInfo] = useState<RepoInfo | null>(null);
  const [branch, setBranch] = useState("");
  const [loading, setLoading] = useState<"" | "repo" | "branch">("");
  const [error, setError] = useState("");
  const seq = useRef(0);

  const read = async (repo: string, br: string | undefined, kind: "repo" | "branch") => {
    const my = ++seq.current;
    setLoading(kind);
    setError("");
    try {
      const res = await api.inspectRepo(repo, frappeVersion, br, token.trim() || undefined);
      if (my !== seq.current) return;
      setInfo(res);
      setBranch(res.branch ?? "");
    } catch (e) {
      if (my !== seq.current) return;
      setInfo(null);
      setError((e as Error).message);
    } finally {
      if (my === seq.current) setLoading("");
    }
  };

  // Read the repository shortly after the link stops changing, and again when the
  // GitHub account is connected (a private repo becomes readable).
  useEffect(() => {
    const repo = link.trim();
    setInfo(null);
    setError("");
    if (!repo) {
      seq.current++;
      setLoading("");
      return;
    }
    const t = setTimeout(() => read(repo, undefined, "repo"), 500);
    return () => clearTimeout(t);
  }, [link, frappeVersion, connected]); // eslint-disable-line react-hooks/exhaustive-deps

  const name = info?.app_name ?? "";
  const nameTaken = name ? taken[name] : undefined;
  const problem: string | null = !info
    ? null
    : !info.ok
      ? info.message || "The repository can't be read."
      : nameTaken
        ? nameTaken
        : info.compat?.status === "fail"
          ? info.compat.message
          : null;
  const ready = !!info?.ok && !problem && !!branch && !loading;

  useEffect(() => {
    if (!info || !info.ok) {
      onChange(null);
      return;
    }
    onChange({
      ready,
      problem,
      name,
      title: info.title,
      repo: info.repo,
      branch,
      private: info.private,
      requires: info.requires,
      token: info.private && token.trim() ? token.trim() : undefined,
    });
  }, [info, branch, ready, problem, token]); // eslint-disable-line react-hooks/exhaustive-deps

  const matching = info?.branches.filter((b) => b.matches) ?? [];
  const general = info?.branches.filter((b) => !b.matches && b.major === null) ?? [];
  const others = info?.branches.filter((b) => !b.matches && b.major !== null) ?? [];
  const versionLabel = `Frappe v${frappeVersion.replace(/\D/g, "")}`;

  return (
    <div className="git-app">
      <label className="field">
        <span>GitHub link</span>
        <input
          autoFocus={autoFocus}
          value={link}
          placeholder="https://github.com/your-company/your-app"
          spellCheck={false}
          onChange={(e) => setLink(e.target.value)}
        />
        {!link && <small className="muted">Paste the repository's link. The app name, branches and access are read from it.</small>}
        {loading === "repo" && <small className="muted">Reading the repository…</small>}
        {error && <small className="err">{error}</small>}
      </label>

      {info?.needs_token && (
        <div className="banner warn small private-help">
          <div>
            <strong>This repository is private</strong> (or the link is wrong).{" "}
            {connected
              ? `Your GitHub account (${account && account.connected ? account.login : ""}) can't read it. Check the link, or give the token access to this repository.`
              : "Connect your GitHub account once and BenchDesk can read it, on every bench."}
          </div>
          <div className="row">
            <button className="btn" onClick={openGitHubDialog}>
              {connected ? "GitHub account…" : "Connect GitHub account"}
            </button>
            <span className="muted">or use a token just this once:</span>
            <input
              type="password"
              className="token"
              value={token}
              placeholder="GitHub access token"
              onChange={(e) => setToken(e.target.value)}
            />
            <button className="btn" disabled={token.trim().length < 10 || !!loading} onClick={() => read(link.trim(), undefined, "repo")}>
              Read
            </button>
          </div>
        </div>
      )}

      {info && info.ok && (
        <>
          <div className="form-grid">
            <div className="field">
              <span>App</span>
              <div className="readout">
                <strong>{info.title || name}</strong>
                {info.title && <code className="small">{name}</code>}
              </div>
            </div>
            <label className="field">
              <span>Branch</span>
              <select
                value={branch}
                disabled={!!loading}
                onChange={(e) => {
                  setBranch(e.target.value);
                  read(link.trim(), e.target.value, "branch");
                }}
              >
                {matching.length > 0 && (
                  <optgroup label={`Made for ${versionLabel}`}>
                    {matching.map((b) => (
                      <option key={b.name} value={b.name}>
                        {b.name}
                      </option>
                    ))}
                  </optgroup>
                )}
                {general.length > 0 && (
                  <optgroup label="Other branches">
                    {general.map((b) => (
                      <option key={b.name} value={b.name}>
                        {b.name}
                        {b.name === info.default_branch ? " (default)" : ""}
                      </option>
                    ))}
                  </optgroup>
                )}
                {others.length > 0 && (
                  <optgroup label="For other Frappe versions">
                    {others.map((b) => (
                      <option key={b.name} value={b.name}>
                        {b.name} ({majorLabel(b.major)})
                      </option>
                    ))}
                  </optgroup>
                )}
              </select>
            </label>
            <div className="field">
              <span>Access</span>
              <label className="check-line" title="Read from the repository">
                <input type="checkbox" checked={info.private} disabled readOnly /> Private repository
              </label>
            </div>
            <div className="field">
              <span>Needs</span>
              <div className="readout">
                {info.requires.length ? info.requires.map((r) => <span key={r} className="chip">{r}</span>) : <span className="muted">nothing else</span>}
              </div>
            </div>
          </div>

          {loading === "branch" ? (
            <small className="muted">Checking {branch}…</small>
          ) : (
            <>
              {info.compat && (
                <div className={`compat ${info.compat.status}`}>
                  <span className="compat-icon" aria-hidden>
                    {info.compat.status === "ok" ? "✓" : info.compat.status === "fail" ? "✕" : "!"}
                  </span>
                  <span>
                    {info.compat.message}
                    {info.compat.status === "fail" && matching.length > 0 && ` Pick ${matching[0].name} instead.`}
                  </span>
                </div>
              )}
              {info.message && <small className="warn-text">{info.message}</small>}
              {nameTaken && <small className="err">{nameTaken}</small>}
            </>
          )}
        </>
      )}
    </div>
  );
}
