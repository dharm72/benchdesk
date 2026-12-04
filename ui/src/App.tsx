import { useEffect, useState } from "react";
import { api } from "./api";
import Dashboard from "./pages/Dashboard";
import CreateBench from "./pages/CreateBench";
import BenchDetail from "./pages/BenchDetail";
import JobPage from "./pages/JobPage";
import JobToasts from "./components/Toasts";

type Theme = "system" | "light" | "dark";
const THEME_KEY = "benchdesk.theme";

function readTheme(): Theme {
  try {
    const t = localStorage.getItem(THEME_KEY);
    return t === "light" || t === "dark" ? t : "system";
  } catch {
    return "system";
  }
}

function applyTheme(t: Theme) {
  if (t === "system") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", t);
}
applyTheme(readTheme());

/** System / Light / Dark: remembered in this browser. */
function ThemeSwitch() {
  const [theme, setTheme] = useState<Theme>(readTheme);
  const pick = (t: Theme) => {
    setTheme(t);
    applyTheme(t);
    try {
      if (t === "system") localStorage.removeItem(THEME_KEY);
      else localStorage.setItem(THEME_KEY, t);
    } catch {
      /* storage unavailable: applies until reload */
    }
  };
  return (
    <div className="theme-switch" role="group" aria-label="Theme">
      {(["system", "light", "dark"] as Theme[]).map((t) => (
        <button key={t} className={theme === t ? "on" : ""} aria-pressed={theme === t} onClick={() => pick(t)}>
          {t[0].toUpperCase() + t.slice(1)}
        </button>
      ))}
    </div>
  );
}

export function navigate(path: string) {
  location.hash = path;
}

function useHashRoute(): string[] {
  const read = () => location.hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  const [parts, setParts] = useState(read);
  useEffect(() => {
    const on = () => setParts(read());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return parts;
}

/** Agent unreachable (container stopped / Docker closed) or Docker not reachable. */
function HealthBanner() {
  const [state, setState] = useState<"ok" | "agent" | "docker">("ok");
  const [detail, setDetail] = useState("");
  useEffect(() => {
    let alive = true;
    const check = () =>
      api
        .health()
        .then((h) => {
          if (!alive) return;
          setState(h.docker.ok ? "ok" : "docker");
          setDetail(h.docker.error ?? "");
        })
        .catch(() => alive && setState("agent"));
    check();
    const t = setInterval(check, 8000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);
  if (state === "ok") return null;
  if (state === "agent")
    return (
      <div className="banner error">
        <strong>Can't reach BenchDesk.</strong> Make sure Docker Desktop is running. If it is, start BenchDesk again with{" "}
        <code>install.ps1</code> (Windows) or <code>install.sh</code>. Retrying every few seconds…
      </div>
    );
  return (
    <div className="banner error">
      <strong>Docker isn't reachable.</strong> Start Docker Desktop; this page reconnects on its own.
      <div className="muted small">{detail}</div>
    </div>
  );
}

export default function App() {
  const [page, ...rest] = useHashRoute();
  let body;
  if (page === "new") body = <CreateBench />;
  else if (page === "bench" && rest[0]) body = <BenchDetail name={rest[0]} />;
  else if (page === "job" && rest[0]) body = <JobPage id={rest[0]} />;
  else body = <Dashboard />;

  return (
    <div className="shell">
      <header className="topbar">
        <a href="#/" className="brand" aria-label="BenchDesk home">
          <span className="logo" aria-hidden>
            <i />
            <i />
            <i />
            <i />
            <i />
          </span>
          BenchDesk
        </a>
        <div className="spacer" />
        <ThemeSwitch />
        <a className="btn primary" href="#/new">
          New bench
        </a>
      </header>
      <HealthBanner />
      <main className="content">{body}</main>
      <JobToasts />
    </div>
  );
}
