import { api, type RepoInfo, type SavedApp } from "../api";

/** A saved custom app checked against one Frappe version: which branch, does it fit. */
export type SavedCheck = { version: string; branch: string; info: RepoInfo | null; loading: boolean; error: string };

export const pendingCheck = (version: string, branch = ""): SavedCheck => ({
  version,
  branch,
  info: null,
  loading: true,
  error: "",
});

/** Read the app's repository for this Frappe version: the branch used last time for it,
 *  else the branch made for it (the agent picks that), and whether it fits. */
export async function checkSaved(app: SavedApp, version: string, branch?: string, token?: string): Promise<SavedCheck> {
  const want = branch || app.branches[version] || undefined;
  try {
    const info = await api.inspectRepo(app.repo, version, want, token);
    return { version, branch: info.branch ?? "", info, loading: false, error: "" };
  } catch (e) {
    return { version, branch: want ?? "", info: null, loading: false, error: (e as Error).message };
  }
}

/** Why the checked app can't be used (null: it can). */
export function checkProblem(c: SavedCheck | undefined): string | null {
  if (!c) return null;
  if (c.loading) return "Checking…";
  if (c.error) return c.error;
  if (!c.info) return null;
  if (!c.info.ok) {
    return c.info.needs_token
      ? "Private repository: connect your GitHub account (top right) so BenchDesk can read it."
      : c.info.message || "The repository can't be read.";
  }
  if (!c.branch) return "Pick a branch.";
  if (c.info.compat?.status === "fail") return c.info.compat.message;
  return null;
}

export const repoShort = (repo: string) => repo.replace(/^https:\/\/(www\.)?github\.com\//, "").replace(/\.git$/, "");

/** Branch picker for a checked app: the ones made for this Frappe version first. */
export function BranchSelect({ check, onPick }: { check: SavedCheck; onPick: (branch: string) => void }) {
  const branches = check.info?.branches ?? [];
  if (!branches.length) return null;
  const matching = branches.filter((b) => b.matches);
  const rest = branches.filter((b) => !b.matches);
  return (
    <select
      className="branch-pick"
      value={check.branch}
      disabled={check.loading}
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => onPick(e.target.value)}
    >
      {matching.length > 0 && (
        <optgroup label={`Made for Frappe v${check.version.replace(/\D/g, "")}`}>
          {matching.map((b) => (
            <option key={b.name} value={b.name}>
              {b.name}
            </option>
          ))}
        </optgroup>
      )}
      {rest.length > 0 && (
        <optgroup label="Other branches">
          {rest.map((b) => (
            <option key={b.name} value={b.name}>
              {b.name}
              {b.major ? ` (Frappe v${b.major})` : ""}
            </option>
          ))}
        </optgroup>
      )}
    </select>
  );
}
