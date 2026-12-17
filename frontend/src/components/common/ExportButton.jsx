import { useEffect } from "react";
import { useAuth } from "../../context/AuthContext.jsx";
import { useCsvDownload } from "../../hooks/useCsvDownload.js";
import { can } from "../../utils/permissions.js";

/** The words shown for a failed download. The server's own message is kept where it says something useful (too many
 *  rows: "Narrow it with a filter"); a 404 is the unit feature being off or the route missing. */
function messageFor(error) {
  if (error?.status === 404) return "This export is not available on this system.";
  return error?.message || "The file could not be downloaded.";
}

/** A "Download CSV" control for one of the backend's export endpoints (/api/exports/...).
 *
 *  Shown only when the signed-in role has the `export` permission AND every permission in `needs` (the permission of the
 *  data inside the file), the same two keys the API requires. That is a convenience only: the API decides, and a refusal
 *  is shown as the refusal it is. While a file is being prepared the button is disabled, so it cannot be started twice.
 *  `params` is read when the button is pressed, so the file always matches what is on screen at that moment, and
 *  changing it clears an old result message. Nothing here navigates or touches the page's filters. */
export default function ExportButton({ path, params, label, fallbackName, needs = [], title, className = "btn btn-small" }) {
  const { user } = useAuth();
  const { busy, error, saved, start, reset } = useCsvDownload();
  const paramsKey = JSON.stringify(params || {});
  useEffect(() => { reset(); }, [paramsKey, reset]);

  if (!user || !can(user, "export") || !needs.every((action) => can(user, action))) return null;
  return (
    <span className="export-control">
      <button type="button" className={className} title={title} disabled={busy} aria-busy={busy}
        onClick={() => start(path, params, fallbackName)}>
        {busy ? "Preparing…" : label}
      </button>
      {saved ? <span className="muted small" role="status">{`Downloaded ${saved}`}</span> : null}
      {error ? <span className="field-error" role="alert">{messageFor(error)}</span> : null}
    </span>
  );
}
