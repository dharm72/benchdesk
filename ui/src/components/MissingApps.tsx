import { useEffect, useState } from "react";
import { api, type Job, type MissingApps as Missing } from "../api";
import { navigate } from "../App";

/** Under a failed job: "my_app needs erpnext, which isn't on the bench" with a button that
 *  adds the missing apps and retries the job. */
export default function MissingApps({ job }: { job: Job }) {
  const [found, setFound] = useState<Missing | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const failed = job.status === "failed" || job.status === "cancelled";

  useEffect(() => {
    setFound(null);
    if (failed) api.missingApps(job.id).then(setFound).catch(() => {});
  }, [job.id, failed, job.finished]);

  if (!failed || !found || (found.apps.length === 0 && found.doctypes.length === 0)) return null;
  const addable = found.apps.filter((a) => a.add).map((a) => a.name);

  const add = async () => {
    setBusy(true);
    setError("");
    try {
      const fix = await api.addMissing(job.id, addable);
      navigate(`/job/${fix.id}`);
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="banner warn missing-apps">
      <strong>An app this needs isn't on the bench.</strong>
      <ul>
        {found.apps.map((a) => (
          <li key={a.name}>
            <strong>{a.name}</strong> is missing: {a.why.join("; ")}.{a.how && <div className="small">{a.how}</div>}
          </li>
        ))}
        {found.doctypes.map((d) => (
          <li key={d.doctype}>
            DocType <strong>{d.doctype}</strong> isn't in any app on the bench or in BenchDesk's standard apps ({d.why.join("; ")}).
            Add the app that has it on the bench's{" "}
            <a href={`#/bench/${job.bench}`}>Apps tab</a>, then press Retry.
          </li>
        ))}
      </ul>
      {addable.length > 0 && (
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={add}>
            {busy ? "Starting…" : `Add ${addable.join(", ")} and retry`}
          </button>
          <span className="small">Downloads {addable.length > 1 ? "them" : "it"} to the bench, then continues this job from the failed step.</span>
        </div>
      )}
      {error && <div className="err small">{error}</div>}
    </div>
  );
}
