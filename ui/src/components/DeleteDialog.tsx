import { useState } from "react";
import type { Bench } from "../api";

/** Lists exactly what goes away and asks for the bench name: no browser confirm(). */
export default function DeleteDialog({ bench, onCancel, onConfirm }: { bench: Bench; onCancel: () => void; onConfirm: () => void }) {
  const [typed, setTyped] = useState("");
  return (
    <div className="modal-backdrop" onClick={onCancel}>
      <div className="modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-modal="true">
        <h3>Delete bench “{bench.name}”?</h3>
        <p className="muted small">This can't be undone. BenchDesk will remove:</p>
        <ul className="small delete-list">
          <li>
            {bench.sites.length
              ? `${bench.sites.length} site${bench.sites.length > 1 ? "s" : ""} and their databases: ${bench.sites.map((s) => s.name).join(", ")}`
              : "No sites"}
          </li>
          <li>
            All code in the bench, including uncommitted changes in apps: frappe
            {bench.apps.length ? ", " + bench.apps.map((a) => a.name).join(", ") : ""}
          </li>
          <li>
            Containers <code>{bench.container_name}</code>, <code>{bench.container_name}-redis</code> and volume{" "}
            <code>{bench.container_name}-data</code>
          </li>
        </ul>
        <p className="small">
          Push any code you want to keep first. Type <strong>{bench.name}</strong> to confirm:
        </p>
        <input autoFocus value={typed} onChange={(e) => setTyped(e.target.value)} placeholder={bench.name} />
        <div className="row" style={{ marginTop: 14 }}>
          <div className="spacer" />
          <button className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button className="btn danger-solid" disabled={typed !== bench.name} onClick={onConfirm}>
            Delete bench
          </button>
        </div>
      </div>
    </div>
  );
}
