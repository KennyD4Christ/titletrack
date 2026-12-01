import { useRef, useState } from "react";
import { uploadSitePlan } from "../../api/sitePlans.js";
import {
  describeLimits, describeUploadError, readImageSize, validateImageFile, validateImageSize,
} from "../../utils/sitePlan.js";

/** Upload a new version (MD and Manager). The checks here only save a slow upload that was never going to be
 *  accepted: the server repeats every one of them. A dropped connection or a proxy timeout is reported as "not
 *  confirmed", never as a failure, because the server may have finished: the list is refreshed for the person to see. */
export default function SitePlanUploadForm({ estate, limits, hasPlans, onUploaded, onNeedRefresh }) {
  const input = useRef(null);
  const [file, setFile] = useState(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const full = limits ? limits.versions_used >= limits.max_versions : false;

  async function submit(event) {
    event.preventDefault();
    if (busy) return;
    const basic = validateImageFile(file, limits);
    if (basic) { setProblem(basic); return; }
    setBusy(true);
    setProblem("");
    try {
      const size = await readImageSize(file);                  // null when the browser cannot decode it: the server decides
      const tooBig = size ? validateImageSize(size, limits) : "";
      if (tooBig) { setProblem(tooBig); return; }
      const result = await uploadSitePlan({ estate: estate.id, image: file, note: note.trim() });
      setFile(null);
      setNote("");
      if (input.current) input.current.value = "";
      await onUploaded(result);
    } catch (error) {
      const described = describeUploadError(error);
      setProblem(described.message);
      if (described.refresh) await onNeedRefresh();
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="edit-form siteplan-upload" onSubmit={submit} aria-label="Upload a site plan">
      <h3>Upload a site plan</h3>
      <p className="muted small">
        {hasPlans
          ? "The new image is saved as a draft. Nobody else sees it until you make it the active plan."
          : "This estate has no site plan yet. The first one you upload becomes the active plan at once."}
      </p>
      {limits ? <p className="muted small">{describeLimits(limits)}</p> : null}
      {full ? (
        <p className="form-error" role="alert">
          {`This estate already has ${limits.max_versions} site plan versions, the most it can hold. `
            + "Contact your administrator if another version is really needed."}
        </p>
      ) : null}
      {problem ? <p className="form-error" role="alert">{problem}</p> : null}
      <label>
        Site plan image
        <input ref={input} type="file" accept="image/png,image/jpeg" disabled={busy || full}
          onChange={(e) => { setFile(e.target.files?.[0] || null); setProblem(""); }} />
      </label>
      <label>
        What is this version? (optional)
        <input value={note} maxLength={200} disabled={busy || full} onChange={(e) => setNote(e.target.value)} />
      </label>
      {busy ? <p className="muted small" role="status">Uploading… a large image can take a minute on a slow connection. Please keep this page open.</p> : null}
      <div className="form-actions">
        <button type="submit" className="btn btn-primary" disabled={!file || busy || full}>{busy ? "Uploading…" : "Upload site plan"}</button>
      </div>
    </form>
  );
}
