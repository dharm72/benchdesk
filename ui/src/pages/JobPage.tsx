import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import { navigate } from "../App";
import JobLog from "../components/JobLog";

export default function JobPage({ id }: { id: string }) {
  const [job, setJob] = useState<Job | null>(null);
  const [done, setDone] = useState<Job | null>(null);

  useEffect(() => {
    setDone(null);
    api.job(id).then(setJob);
  }, [id]);

  // "Add <app> and retry" finished while watching: go on to the job it retried.
  useEffect(() => {
    if (done?.status === "done" && done.retries) navigate(`/job/${done.retries}`);
  }, [done]);

  if (!job) return <div className="muted">Loading…</div>;
  const deleted = (done ?? job).title.startsWith("Delete ") && (done ?? job).status === "done";
  const retries = (done ?? job).retries;

  return (
    <>
      <div className="row crumbs small">
        <a href="#/">Benches</a>
        {!deleted && (
          <>
            <span className="muted">/</span>
            <a href={`#/bench/${job.bench}`}>{job.bench}</a>
          </>
        )}
      </div>
      {retries && (
        <div className="banner info">
          When this is done, the job that failed continues from its failed step.{" "}
          <a href={`#/job/${retries}`}>Follow that job →</a>
        </div>
      )}
      <JobLog jobId={id} onFinished={setDone} />
      {done?.status === "done" && !deleted && !retries && (
        <div className="banner ok">
          Finished. <a href={`#/bench/${job.bench}`}>Go to {job.bench} →</a>
        </div>
      )}
    </>
  );
}
