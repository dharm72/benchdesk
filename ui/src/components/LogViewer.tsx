import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";

// honcho prefixes each line:  "12:00:01 web.1      | message"
const HONCHO = /^(\d\d:\d\d:\d\d)\s+([\w-]+)\.\d+\s+\|\s?(.*)$/;
const ERROR = /Traceback|\bError\b|ERROR|Exception|CRITICAL|\bfailed\b|ModuleNotFoundError|exited with code [1-9]/;
const WARN = /WARNING|\bWarn(ing)?\b|DeprecationWarning/;
const ORDER = ["web", "socketio", "worker", "schedule", "watch"];

type Line = { time: string; proc: string; text: string; level: "error" | "warn" | "" };

function parse(raw: string[]): Line[] {
  let lastProc = "system";
  return raw.map((r) => {
    const m = HONCHO.exec(r);
    const time = m ? m[1] : "";
    const proc = m ? m[2] : lastProc; // continuation lines (tracebacks) belong to the previous process
    lastProc = proc;
    const text = m ? m[3] : r;
    const level = ERROR.test(text) ? "error" : WARN.test(text) ? "warn" : "";
    return { time, proc, text, level };
  });
}

export default function LogViewer({ bench }: { bench: string }) {
  const [raw, setRaw] = useState<string[]>([]);
  const [proc, setProc] = useState("all");
  const [query, setQuery] = useState("");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [paused, setPaused] = useState(false);
  const [count, setCount] = useState(500);
  const [follow, setFollow] = useState(true);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (paused) return;
    let alive = true;
    const load = () =>
      api
        .logs(bench, count)
        .then((r) => alive && setRaw(r.lines))
        .catch(() => {});
    load();
    const t = setInterval(load, 3000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [bench, count, paused]);

  const lines = useMemo(() => parse(raw), [raw]);
  const procs = useMemo(() => {
    const seen = new Set(lines.map((l) => l.proc));
    return [...ORDER.filter((p) => seen.has(p)), ...[...seen].filter((p) => !ORDER.includes(p)).sort()];
  }, [lines]);
  const errorCount = (p: string) => lines.filter((l) => l.level === "error" && (p === "all" || l.proc === p)).length;

  const q = query.trim().toLowerCase();
  const shown = lines.filter(
    (l) => (proc === "all" || l.proc === proc) && (!errorsOnly || l.level === "error") && (!q || l.text.toLowerCase().includes(q)),
  );

  useEffect(() => {
    if (follow && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [shown.length, follow]);

  const download = () => {
    const text = shown.map((l) => `${l.time} ${l.proc.padEnd(9)}| ${l.text}`).join("\n");
    const url = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${bench}${proc === "all" ? "" : "-" + proc}.log`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="logviewer">
      <div className="row log-tabs">
        {["all", ...procs].map((p) => {
          const errs = errorCount(p);
          return (
            <button key={p} className={`chip toggle-btn ${proc === p ? "on" : ""}`} onClick={() => setProc(p)}>
              {p !== "all" && <span className={`ptag ${p}`} />}
              {p}
              {errs > 0 && <span className="errcount">{errs}</span>}
            </button>
          );
        })}
      </div>
      <div className="row log-tools">
        <input className="grow" placeholder="Search logs…" value={query} onChange={(e) => setQuery(e.target.value)} />
        <label className="small">
          <input type="checkbox" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} /> errors only
        </label>
        <select value={count} onChange={(e) => setCount(Number(e.target.value))} title="How many lines to load">
          <option value={300}>last 300</option>
          <option value={500}>last 500</option>
          <option value={1000}>last 1000</option>
          <option value={2000}>last 2000</option>
        </select>
        <button className="btn" onClick={() => setPaused(!paused)}>
          {paused ? "▶ Resume" : "❚❚ Pause"}
        </button>
        <button className="btn" onClick={download} disabled={!shown.length}>
          ⤓ Download
        </button>
      </div>
      <div className="log tall logbox" ref={box} onScroll={(e) => {
        const el = e.currentTarget;
        setFollow(el.scrollHeight - el.scrollTop - el.clientHeight < 40);
      }}>
        {shown.length === 0 ? (
          <div className="muted">{raw.length ? "No lines match." : "No output yet. Start the bench to see logs."}</div>
        ) : (
          shown.map((l, i) => (
            <div key={i} className={`logline ${l.level}`}>
              <span className="ltime">{l.time}</span>
              <span className={`lproc ${l.proc}`}>{l.proc}</span>
              <span className="ltext">{l.text}</span>
            </div>
          ))
        )}
      </div>
      <div className="muted tiny">
        {shown.length} of {lines.length} lines · {paused ? "paused" : "refreshes every 3 s"}
        {!follow && " · scrolled up, auto-scroll off"}
      </div>
    </div>
  );
}
