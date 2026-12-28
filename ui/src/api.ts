export type Step = {
  name: string;
  kind: string;
  status: "pending" | "running" | "done" | "failed" | "skipped" | "cancelled";
  optional?: boolean;
  started?: number;
  finished?: number;
};

export type Job = {
  id: string;
  bench: string;
  title: string;
  kind: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  stalled?: boolean;
  created: number;
  started: number | null;
  finished: number | null;
  current: number;
  error: string | null;
  steps: Step[];
  /** "Add <app> and retry": the failed job this one retries when it is done. */
  retries?: string;
};

export type Site = { name: string; apps: string[]; url: string };
export type BenchApp = { name: string; repo: string; branch: string; private?: boolean };

export type Bench = {
  name: string;
  frappe_version: string;
  mariadb: string;
  web_port: number;
  socketio_port: number;
  status: "creating" | "error" | "running" | "stopped";
  apps: BenchApp[];
  sites: Site[];
  container: string;
  container_name: string;
  web_up: boolean;
  busy: boolean;
  vscode_uri: string;
};

export type CatalogApp = {
  name: string;
  title: string;
  description: string;
  repo: string;
  branches: Record<string, string>;
  requires: string[];
  experimental?: boolean;
};

export type Catalog = {
  versions: Record<string, { label: string; python: string; node: string; mariadb: string; default: boolean }>;
  apps: CatalogApp[];
  /** Ready-made bench images; missing when the agent has them turned off. */
  prebuilt?: { repository: string; stacks: { tag: string; version: string; apps: string[] }[] };
};

export type SiteSettings = {
  settings: { key: string; label: string; help: string }[];
  values: Record<string, boolean | null>;
};

export type Check = { id: string; label: string; status: "ok" | "warn" | "fail" | "info"; message: string };
export type RepoCheck = { ok: boolean; message: string; skipped?: boolean; default_branch?: string | null };

export type BenchStats = {
  running: boolean;
  cpu?: number;
  mem?: number;
  uptime?: number | null;
  processes?: Record<string, boolean>;
  disk?: number | null;
};

export type Stats = {
  docker: { mem_total: number | null; cpus: number | null };
  cache_disk?: number | null;
  process_labels: Record<string, string>;
  benches: Record<string, BenchStats>;
  totals: { running: number; mem: number; cpu: number; disk: number };
};

export type BackupSet = {
  id: string;
  size: number;
  mtime: number;
  encrypted: boolean;
  files: Partial<Record<"database" | "public" | "private" | "config", { name: string; size: number }>>;
};

export type RestoreOptions = {
  admin_password: string | null;
  mute_emails: boolean;
  disable_scheduler: boolean;
  migrate: boolean;
  encryption_key?: string;
  skip_tables?: string[];
};

export type SlimTable = { table: string; label: string; recommended: boolean; why: string };

export type AppStatus = {
  name: string;
  git: boolean;
  branch: string;
  detached: boolean;
  commit: string;
  subject: string;
  date: string;
  author: string;
  upstream: string;
  remote: string;
  url: string;
  ahead: number | null;
  behind: number | null;
  changed: number;
  changed_files: string[];
  stashes: number;
  fetched: number | null;
  shallow: boolean;
  sites: string[];
};

/** What the bench's apps need from each other, read from their code (agent depscan.py). */
export type AppDependencies = {
  apps: string[];
  order: string[];
  broken: { app: string; needs: string; level: string; count: number }[];
  missing: Record<string, string[]>;
  report: string[];
  needs: Record<string, Record<string, Record<string, number>>>;
};

/** A custom app saved once and offered on every bench. `branches`: branch used per Frappe version. */
export type SavedApp = {
  name: string;
  title: string | null;
  repo: string;
  private: boolean;
  requires: string[];
  branches: Record<string, string>;
};

export type AppSpec = { name: string; repo?: string; branch?: string; private?: boolean; requires?: string[] };

export type Compat = { status: "ok" | "fail" | "unknown"; message: string };
export type BranchOption = { name: string; major: number | null; matches: boolean };

/** What the agent read from a pasted repository link. */
export type RepoInfo = {
  ok: boolean;
  repo: string;
  github: boolean;
  private: boolean;
  needs_token: boolean;
  branches: BranchOption[];
  default_branch: string | null;
  branch: string | null;
  app_name: string | null;
  title: string | null;
  requires: string[];
  frappe_app: boolean | null;
  frappe_spec: string | null;
  compat: Compat | null;
  message: string;
};

/** Apps a failed job lacked because another app needs them (agent fixes.py). `add` is set when
 *  BenchDesk can add the app itself (a standard app or a saved custom app). */
export type MissingApps = {
  apps: { name: string; why: string[]; add: AppSpec | null; how: string | null }[];
  doctypes: { doctype: string; why: string[] }[];
};

/** A bench found in WSL by the Windows helper, and what importing it will do (agent wsl.py). */
export type WslPlan = {
  key: string;
  distro: string;
  path: string;
  display_path: string;
  frappe: string | null;
  frappe_version: string | null;
  bench_name: string | null;
  apps: { name: string; repo?: string; branch: string; private: boolean }[];
  notes: string[];
  skipped: { app: string; why: string }[];
  sites: { from: string; to: string }[];
  problem: string | null;
  imported: { bench: string; at: number } | null;
};

export type WslFound = { scanned_at: number | null; distros: string[]; benches: WslPlan[]; helper: string };

export type GitHubAccount =
  | { connected: false }
  | { connected: true; login: string; name: string; email: string | null; avatar_url: string | null; owners: string[]; scopes: string[] };

export type NewAppSpec = {
  name: string;
  title: string;
  description: string;
  publisher: string;
  email: string;
  license: string;
  branch: string;
  install_on: string[];
  github: { owner: string; private: boolean } | null;
};

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      msg = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail);
    } catch {
      /* keep status text */
    }
    throw new Error(msg);
  }
  return res.json();
}

export const api = {
  health: () => request<{ agent: string; docker: { ok: boolean; version?: string; error?: string } }>("GET", "/api/health"),
  catalog: () => request<Catalog>("GET", "/api/catalog"),
  preflight: (version?: string) =>
    request<{ checks: Check[] }>("GET", `/api/preflight${version ? `?frappe_version=${version}` : ""}`),
  validateRepo: (repo: string, branch?: string, github_token?: string) =>
    request<RepoCheck>("POST", "/api/validate/repo", { repo, branch, github_token }),
  inspectRepo: (repo: string, frappe_version: string, branch?: string, github_token?: string) =>
    request<RepoInfo>("POST", "/api/repo/inspect", { repo, frappe_version, branch, github_token }),
  customApps: () => request<{ apps: SavedApp[] }>("GET", "/api/custom-apps"),
  saveCustomApp: (app: Omit<SavedApp, "branches">, frappe_version?: string, branch?: string) =>
    request<SavedApp>("POST", "/api/custom-apps", { ...app, frappe_version, branch }),
  removeCustomApp: (name: string) => request<{ ok: boolean }>("DELETE", `/api/custom-apps/${name}`),
  wsl: () => request<WslFound>("GET", "/api/wsl"),
  wslHide: () => request<WslFound>("DELETE", "/api/wsl"),
  github: () => request<GitHubAccount>("GET", "/api/github"),
  githubConnect: (token: string) => request<GitHubAccount>("POST", "/api/github", { token }),
  githubDisconnect: () => request<GitHubAccount>("DELETE", "/api/github"),
  newApp: (bench: string, spec: NewAppSpec) => request<Job>("POST", `/api/benches/${bench}/new-app`, spec),
  validateNames: (q: { bench?: string; site?: string }) => {
    const params = new URLSearchParams();
    if (q.bench !== undefined) params.set("bench", q.bench);
    if (q.site !== undefined) params.set("site", q.site);
    return request<{ bench?: string | null; site?: string | null; site_full?: string }>("GET", `/api/validate/names?${params}`);
  },
  benches: () => request<Bench[]>("GET", "/api/benches"),
  stats: () => request<Stats>("GET", "/api/stats"),
  stopAll: () => request<{ jobs: Job[] }>("POST", "/api/benches/stop-all"),
  bench: (name: string) => request<Bench>("GET", `/api/benches/${name}`),
  createBench: (body: {
    name: string;
    frappe_version: string;
    apps: AppSpec[];
    sites: { name: string; apps: string[]; admin_password?: string }[];
    github_token?: string;
    force?: boolean;
  }) => request<{ bench: Bench; job: Job }>("POST", "/api/benches", body),
  start: (name: string) => request<Job>("POST", `/api/benches/${name}/start`),
  stop: (name: string) => request<Job>("POST", `/api/benches/${name}/stop`),
  restart: (name: string) => request<Job>("POST", `/api/benches/${name}/restart`),
  remove: (name: string) => request<Job>("DELETE", `/api/benches/${name}`),
  addApp: (name: string, app: AppSpec, install_on: string[], github_token?: string) =>
    request<Job>("POST", `/api/benches/${name}/apps`, { app, install_on, github_token }),
  addSite: (name: string, site: string, apps: string[], admin_password?: string) =>
    request<Job>("POST", `/api/benches/${name}/sites`, { name: site, apps, admin_password }),
  installApp: (name: string, site: string, app: string) =>
    request<Job>("POST", `/api/benches/${name}/sites/${site}/install-app`, { app }),
  siteOp: (name: string, site: string, op: "migrate" | "backup" | "clear-cache" | "build") =>
    request<Job>("POST", `/api/benches/${name}/sites/${site}/${op}`),
  siteSettings: (name: string, site: string) => request<SiteSettings>("GET", `/api/benches/${name}/sites/${site}/settings`),
  setSiteSetting: (name: string, site: string, key: string, value: boolean) =>
    request<SiteSettings>("POST", `/api/benches/${name}/sites/${site}/settings`, { key, value }),
  openSiteUrl: (name: string, site: string, to: string) =>
    request<{ url: string; auto_login: boolean; note: string | null }>("POST", `/api/benches/${name}/sites/${site}/open`, { to }),
  setAdminPassword: (name: string, site: string, password: string) =>
    request<{ ok: boolean }>("POST", `/api/benches/${name}/sites/${site}/admin-password`, { password }),
  slimTables: () => request<{ tables: SlimTable[] }>("GET", "/api/slim-tables"),
  backups: (name: string, site: string) => request<{ backups: BackupSet[]; dir: string }>("GET", `/api/benches/${name}/sites/${site}/backups`),
  backupUrl: (name: string, site: string, file: string) => `/api/benches/${name}/sites/${site}/backups/${encodeURIComponent(file)}`,
  restoreBackup: (name: string, site: string, backup_id: string, with_files: boolean, opts: RestoreOptions) =>
    request<Job>("POST", `/api/benches/${name}/sites/${site}/restore`, { backup_id, with_files, ...opts }),
  appsStatus: (name: string) => request<{ apps: AppStatus[] }>("GET", `/api/benches/${name}/apps/status`),
  appDependencies: (name: string) => request<AppDependencies>("GET", `/api/benches/${name}/apps/dependencies`),
  appBranches: (name: string, app: string, github_token?: string) =>
    request<{ branches: string[] }>("POST", `/api/benches/${name}/apps/${app}/branches`, { github_token }),
  updateApps: (name: string, apps: string[], local_changes: "skip" | "stash", github_token?: string) =>
    request<Job>("POST", `/api/benches/${name}/apps/update`, { apps, local_changes, github_token }),
  switchBranch: (name: string, app: string, branch: string, local_changes: "skip" | "stash", github_token?: string) =>
    request<Job>("POST", `/api/benches/${name}/apps/${app}/switch-branch`, { branch, local_changes, github_token }),
  uninstallApp: (name: string, site: string, app: string, backup: boolean) =>
    request<Job>("POST", `/api/benches/${name}/sites/${site}/uninstall-app/${app}`, { backup }),
  removeApp: (name: string, app: string) => request<Job>("DELETE", `/api/benches/${name}/apps/${app}`),
  command: (name: string, command: string) => request<Job>("POST", `/api/benches/${name}/command`, { command }),
  logs: (name: string, lines = 300) => request<{ lines: string[] }>("GET", `/api/benches/${name}/logs?lines=${lines}`),
  jobs: (bench?: string) => request<Job[]>("GET", `/api/jobs${bench ? `?bench=${bench}` : ""}`),
  job: (id: string) => request<Job>("GET", `/api/jobs/${id}`),
  retry: (id: string) => request<Job>("POST", `/api/jobs/${id}/retry`),
  missingApps: (id: string) => request<MissingApps>("GET", `/api/jobs/${id}/missing-apps`),
  addMissing: (id: string, apps: string[]) => request<Job>("POST", `/api/jobs/${id}/add-missing`, { apps }),
  cancel: (id: string) => request<Job>("POST", `/api/jobs/${id}/cancel`),
};

export function jobSocket(id: string): WebSocket {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return new WebSocket(`${proto}://${location.host}/api/jobs/${id}/stream`);
}

/** Open a site in a new tab: keeps the browser's existing login, or logs in as
 *  Administrator when nobody is logged in. The tab is opened before the request so
 *  the browser's popup blocker allows it. */
export async function openSite(bench: string, site: string, fallbackUrl: string, to = "/app") {
  const tab = window.open("about:blank", "_blank");
  try {
    const res = await api.openSiteUrl(bench, site, to);
    if (tab) tab.location.href = res.url;
    else window.location.href = res.url;
  } catch {
    if (tab) tab.location.href = fallbackUrl + to;
  }
}

/** Upload a backup and restore it; XHR so the upload shows progress. */
export function restoreUpload(
  bench: string,
  form: { site: string; newSite: boolean; database: File; publicFiles?: File | null; privateFiles?: File | null },
  opts: RestoreOptions,
  onProgress: (pct: number) => void,
): Promise<Job> {
  const fd = new FormData();
  fd.append("site", form.site);
  fd.append("new_site", String(form.newSite));
  fd.append("database", form.database);
  if (form.publicFiles) fd.append("public_files", form.publicFiles);
  if (form.privateFiles) fd.append("private_files", form.privateFiles);
  fd.append("admin_password", opts.admin_password ?? "");
  fd.append("mute_emails", String(opts.mute_emails));
  fd.append("disable_scheduler", String(opts.disable_scheduler));
  fd.append("migrate", String(opts.migrate));
  fd.append("encryption_key", opts.encryption_key ?? "");
  fd.append("skip_tables", JSON.stringify(opts.skip_tables ?? []));
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/benches/${bench}/restore-upload`);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(Math.round((e.loaded / e.total) * 100));
    xhr.onload = () => {
      let data: { detail?: unknown } & Partial<Job> = {};
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        /* keep empty */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data as Job);
      else reject(new Error(typeof data.detail === "string" ? data.detail : `${xhr.status} ${xhr.statusText}`));
    };
    xhr.onerror = () => reject(new Error("Upload failed — is BenchDesk still running?"));
    xhr.send(fd);
  });
}
