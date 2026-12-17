import { useEffect, useState } from "react";
import { api, type GitHubAccount } from "../api";

/* One copy of the account for the whole page: the top bar, the add-app forms and
   the new-app form all read it, and connecting in the dialog updates all of them. */
let cached: GitHubAccount | null = null;
const listeners = new Set<(a: GitHubAccount) => void>();

function publish(a: GitHubAccount) {
  cached = a;
  listeners.forEach((fn) => fn(a));
}

export function refreshGitHub(): Promise<GitHubAccount> {
  return api.github().then((a) => {
    publish(a);
    return a;
  });
}

/** null while loading. */
export function useGitHub(): GitHubAccount | null {
  const [account, setAccount] = useState<GitHubAccount | null>(cached);
  useEffect(() => {
    listeners.add(setAccount);
    if (!cached) refreshGitHub().catch(() => undefined);
    return () => {
      listeners.delete(setAccount);
    };
  }, []);
  return account;
}

const OPEN_EVENT = "benchdesk:github-dialog";

/** Opens the connect dialog from anywhere (e.g. "Connect your GitHub account" links). */
export function openGitHubDialog() {
  window.dispatchEvent(new Event(OPEN_EVENT));
}

/** Top-bar button: shows who is connected, opens the dialog. */
export function GitHubButton() {
  const account = useGitHub();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const on = () => setOpen(true);
    window.addEventListener(OPEN_EVENT, on);
    return () => window.removeEventListener(OPEN_EVENT, on);
  }, []);
  return (
    <>
      <button className="btn quiet github-btn" onClick={() => setOpen(true)} title="GitHub account used for private apps and new repositories">
        {account?.connected ? (
          <>
            {account.avatar_url && <img src={account.avatar_url} alt="" className="avatar" />}
            {account.login}
          </>
        ) : (
          "Connect GitHub"
        )}
      </button>
      {open && <GitHubDialog onClose={() => setOpen(false)} />}
    </>
  );
}

function GitHubDialog({ onClose }: { onClose: () => void }) {
  const account = useGitHub();
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [replacing, setReplacing] = useState(false);

  const connect = async () => {
    setBusy(true);
    setError("");
    try {
      publish(await api.githubConnect(token.trim()));
      setToken("");
      setReplacing(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const disconnect = async () => {
    setBusy(true);
    try {
      publish(await api.githubDisconnect());
    } finally {
      setBusy(false);
    }
  };

  const tokenForm = (
    <>
      <ol className="steps-list small">
        <li>
          On GitHub, open{" "}
          <a href="https://github.com/settings/personal-access-tokens/new" target="_blank" rel="noreferrer">
            Settings → Developer settings → Fine-grained tokens → Generate new token
          </a>
          .
        </li>
        <li>
          Under <strong>Repository access</strong>, pick your company's app repositories (or all repositories). For an organisation,
          choose it as the <strong>Resource owner</strong>.
        </li>
        <li>
          Under <strong>Permissions</strong>, set <strong>Contents</strong> to <em>Read and write</em>. To let BenchDesk create
          repositories for new apps, also set <strong>Administration</strong> to <em>Read and write</em>.
        </li>
        <li>Generate the token, copy it and paste it below.</li>
      </ol>
      <label className="field">
        <span>GitHub access token</span>
        <input
          type="password"
          autoFocus
          value={token}
          placeholder="github_pat_… or ghp_…"
          onChange={(e) => setToken(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && token.trim().length >= 10 && connect()}
        />
        <small className="muted">
          Kept only in BenchDesk on this computer. It is never shown again, never saved inside a bench, and hidden in every log.
        </small>
      </label>
      {error && <div className="banner error small">{error}</div>}
    </>
  );

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true" aria-labelledby="gh-title">
        <h3 id="gh-title">GitHub account</h3>
        {account === null && <p className="muted small">Loading…</p>}
        {account?.connected && !replacing && (
          <>
            <div className="row">
              {account.avatar_url && <img src={account.avatar_url} alt="" className="avatar big" />}
              <div>
                <strong>{account.name}</strong> <span className="muted">@{account.login}</span>
                {account.email && <div className="muted small">{account.email}</div>}
              </div>
            </div>
            <p className="small">
              BenchDesk uses this account to read private apps, list their branches, update them, and create repositories for new
              apps.
            </p>
            {account.owners.length > 0 && (
              <p className="muted small">New repositories can go under: {account.owners.join(", ")}</p>
            )}
            <div className="row" style={{ marginTop: 10 }}>
              <button className="btn danger" disabled={busy} onClick={disconnect}>
                Disconnect
              </button>
              <div className="spacer" />
              <button className="btn" onClick={() => setReplacing(true)}>
                Use another token
              </button>
              <button className="btn primary" onClick={onClose}>
                Done
              </button>
            </div>
          </>
        )}
        {account && (!account.connected || replacing) && (
          <>
            {!account.connected && (
              <p className="small">
                Connect a GitHub account so BenchDesk can add your private apps and create repositories for new apps. You do it once;
                every bench uses it.
              </p>
            )}
            {tokenForm}
            <div className="row" style={{ marginTop: 6 }}>
              <div className="spacer" />
              <button className="btn" onClick={replacing ? () => setReplacing(false) : onClose}>
                Cancel
              </button>
              <button className="btn primary" disabled={busy || token.trim().length < 10} onClick={connect}>
                {busy ? "Checking…" : "Connect"}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
