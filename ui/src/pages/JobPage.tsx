import { useEffect, useState } from "react";
import { api, type Job } from "../api";
import JobLog from "../components/JobLog";

export default function JobPage({ id }: { id: string }) {
  const [job, setJob] = useState<Job | null>(null);
  const [done, setDone] = useState<Job | null>(null);

  useEffect(() => {
    api.job(id).then(setJob);
  }, [id]);

  if (!job) return <div className="muted">Loading…</div>;
  const deleted = (done ?? job).title.startsWith("Delete ") && (done ?? job).status === "done";

  return (
    <>
      <div className="row crumbs small">
        <a href="#/">Dashboard</a>
        {!deleted && (
          <>
            <span className="muted">/</span>
            <a href={`#/bench/${job.bench}`}>{job.bench}</a>
          </>
        )}
      </div>
      <JobLog jobId={id} onFinished={setDone} />
      {done?.status === "done" && !deleted && (
        <div className="banner ok">
          Finished. <a href={`#/bench/${job.bench}`}>Go to {job.bench} →</a>
        </div>
      )}
    </>
  );
}
