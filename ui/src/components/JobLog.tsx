import { useEffect, useRef, useState } from "react";
import { api, jobSocket, type Job } from "../api";
import MissingApps from "./MissingApps";
import { duration, JobStatus } from "./Status";
import { secs } from "../lib";

/** Live view of a job: step checklist on the left, streaming log on the right. */
export default function JobLog({ jobId, onFinished }: { jobId: string; onFinished?: (job: Job) => void }) {
  const [job, setJob] = useState<Job | null>(null);
  const [lines, setLines] = useState<string[]>([]);
  const [follow, setFollow] = useState(true);
  const [error, setError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const logRef = useRef<HTMLPreElement>(null);
  const finishedRef = useRef(onFinished);
  finishedRef.current = onFinished;

  useEffect(() => {
    let closed = false;
    let ws: WebSocket | null = null;
    let lastStatus = "";
    setLines([]);

    const connect = () => {
      ws = jobSocket(jobId);
      ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "backlog") setLines(msg.lines);
        else if (msg.type === "log") setLines((prev) => (prev.length > 5000 ? prev.slice(-4000) : prev).concat(msg.line));
        else if (msg.type === "job") {
          setJob(msg.job);
          if (lastStatus && lastStatus !== msg.job.status && ["done", "failed", "cancelled"].includes(msg.job.status)) {
            finishedRef.current?.(msg.job);
          }
          lastStatus = msg.job.status;
        }
      };
      ws.onclose = () => {
        if (!closed) setTimeout(connect, 1500); // agent restarted or network blip
      };
    };
    connect();
    return () => {
      closed = true;
      ws?.close();
    };
  }, [jobId]);

  useEffect(() => {
    if (follow && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [lines, follow]);

  if (!job) return <div className="muted">Loading job…</div>;

  const cancel = async () => {
    setError("");
    setCancelling(true);
    try {
      await api.cancel(job.id);
    } catch (e) {
      setError(String((e as Error).message));
      setCancelling(false);
    }
  };

  const retry = async () => {
    setCancelling(false);
    setError("");
    try {
      setJob(await api.retry(job.id));
    } catch (e) {
      setError(String((e as Error).message));
    }
  };

  return (
    <div className="joblog">
      <div className="joblog-head">
        <div>
          <h3>{job.title}</h3>
          <span className="muted small">
            <JobStatus job={job} /> {duration(job)}
          </span>
        </div>
        <div className="spacer" />
        {(job.status === "running" || job.status === "queued") && (
          <button className="btn danger" disabled={cancelling} onClick={cancel} title="Stops the current step; you can Retry later">
            {cancelling ? "Cancelling…" : "■ Cancel"}
          </button>
        )}
        {(job.status === "failed" || job.status === "cancelled") && (
          <button className="btn primary" onClick={retry}>
            ↻ Retry from {job.status === "cancelled" ? "this" : "failed"} step
          </button>
        )}
      </div>
      {job.stalled && job.status === "running" && (
        <div className="banner warn small">
          This step hasn't printed anything for over 10 minutes. It may be stuck — or just slow (a big download). You can
          Cancel and then Retry.
        </div>
      )}
      {job.error && <div className={`banner ${job.status === "cancelled" ? "warn" : "error"} small`}>{job.error}</div>}
      {error && <div className="banner error small">{error}</div>}
      <MissingApps job={job} />
      <div className="joblog-body">
        <ol className="steps">
          {job.steps.map((s, i) => (
            <li key={i} className={`step ${s.status}`}>
              <span className="dot" />
              <span className="step-name">{s.name}</span>
              <span className="step-time">{stepTime(s)}</span>
            </li>
          ))}
        </ol>
        <div className="logwrap">
          <label className="follow small">
            <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> follow
          </label>
          <pre ref={logRef} className="log">
            {lines.join("\n")}
          </pre>
        </div>
      </div>
    </div>
  );
}

function stepTime(s: { started?: number; finished?: number; status: string }): string {
  if (!s.started) return "";
  if (s.status === "running") return secs(Date.now() / 1000 - s.started);
  return s.finished ? secs(s.finished - s.started) : "";
}
