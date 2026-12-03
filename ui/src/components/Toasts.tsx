import { useEffect, useRef, useState } from "react";
import { api, type Job } from "../api";
import { secs } from "../lib";

type Toast = { id: string; job: Job };

/** Ask once, from a click (browsers only allow the prompt after a user action). */
export function askNotificationPermission() {
  try {
    if ("Notification" in window && Notification.permission === "default") void Notification.requestPermission();
  } catch {
    /* unsupported */
  }
}

/** Watches all jobs; when one finishes, shows an in-app toast and, if this tab is
 *  in the background, a desktop notification. */
export default function JobToasts() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seen = useRef<Map<string, Job["status"]> | null>(null);

  useEffect(() => {
    let alive = true;
    const poll = async () => {
      try {
        const jobs = await api.jobs();
        const prev = seen.current;
        const next = new Map(jobs.map((j) => [j.id, j.status] as const));
        if (prev) {
          for (const j of jobs) {
            const before = prev.get(j.id);
            const active = before === "running" || before === "queued";
            if (active && ["done", "failed", "cancelled"].includes(j.status)) notify(j);
          }
        }
        seen.current = next;
      } catch {
        /* offline banner covers it */
      }
      if (alive) setTimeout(poll, 3000);
    };
    const notify = (job: Job) => {
      setToasts((t) => [...t.slice(-3), { id: `${job.id}-${job.status}`, job }]);
      setTimeout(() => setToasts((t) => t.filter((x) => x.job.id !== job.id)), 12000);
      try {
        if (document.hidden && "Notification" in window && Notification.permission === "granted") {
          const n = new Notification(`BenchDesk: ${job.title}`, {
            body: job.status === "done" ? "Finished" : job.status === "failed" ? `Failed — ${job.error ?? ""}` : "Cancelled",
            tag: job.id,
          });
          n.onclick = () => {
            window.focus();
            location.hash = `/job/${job.id}`;
          };
        }
      } catch {
        /* notifications unavailable */
      }
    };
    poll();
    return () => {
      alive = false;
    };
  }, []);

  if (!toasts.length) return null;
  return (
    <div className="toasts">
      {toasts.map(({ id, job }) => (
        <div key={id} className={`toast ${job.status}`}>
          <span className="toast-icon">{job.status === "done" ? "✓" : job.status === "failed" ? "✕" : "■"}</span>
          <div>
            <strong>{job.title}</strong>
            <div className="small">
              {job.status === "done" ? "Finished" : job.status === "failed" ? "Failed" : "Cancelled"}
              {job.started && job.finished ? ` in ${secs(job.finished - job.started)}` : ""}
              {" · "}
              <a href={`#/job/${job.id}`}>open log</a>
            </div>
          </div>
          <button className="toast-x" onClick={() => setToasts((t) => t.filter((x) => x.id !== id))} aria-label="Dismiss">
            ×
          </button>
        </div>
      ))}
    </div>
  );
}
