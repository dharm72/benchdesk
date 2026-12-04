import type { Bench, Job } from "../api";

export function BenchStatus({ bench }: { bench: Bench }) {
  let label: string = bench.status;
  let tone = "grey";
  if (bench.busy) {
    label = "working…";
    tone = "blue";
  } else if (bench.status === "running" && bench.web_up) {
    label = "running";
    tone = "green";
  } else if (bench.status === "running") {
    label = "starting";
    tone = "amber";
  } else if (bench.status === "error") {
    tone = "red";
  } else if (bench.status === "creating") {
    tone = "blue";
  }
  return (
    <span className={`status ${tone}`}>
      <i aria-hidden />
      {label}
    </span>
  );
}

export function JobStatus({ job }: { job: Job }) {
  const tone = {
    queued: "grey",
    running: "blue",
    done: "green",
    failed: "red",
    cancelled: "amber",
  }[job.status];
  return (
    <span className={`status ${tone}`}>
      <i aria-hidden />
      {job.status}
    </span>
  );
}

export function ago(ts: number | null): string {
  if (!ts) return "";
  const s = Math.floor(Date.now() / 1000 - ts);
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function duration(job: Job): string {
  if (!job.started) return "";
  const end = job.finished ?? Date.now() / 1000;
  const s = Math.max(0, Math.round(end - job.started));
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}
