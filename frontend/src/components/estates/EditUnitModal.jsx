import { useState } from "react";
import { editUnit } from "../../api/units.js";
import Modal from "../common/Modal.jsx";
import UnitFields from "./UnitFields.jsx";
import {
  buildDetails, buildTyped, categoryLabel, detailsToForm, typedToForm, visibleTypedFields,
} from "../../utils/units.js";

const REASON_MIN = 3;          // the server's minimum (REASON_MIN in tracker/inventory_services.py)
const sameDetails = (a, b) => JSON.stringify(Object.entries(a || {}).sort()) === JSON.stringify(Object.entries(b || {}).sort());

/** Change a unit's identifier (mode "rename") or its other attributes (mode "edit"). Only what changed is sent. A
 *  reason of at least 3 characters is always required here. The server requires one whenever a unit has EVER had a
 *  sale, cancelled sales included, and the board can only show active sales, so this screen cannot tell which units
 *  need one. It therefore asks for it every time and never uses `active_sale_id` to decide. */
export default function EditUnitModal({ unit, mode, onClose, onDone }) {
  const rename = mode === "rename";
  const detail = unit.detail;
  const [identifier, setIdentifier] = useState(unit.identifier);
  const [typed, setTyped] = useState(() => typedToForm(detail || unit));
  const [details, setDetails] = useState(() => detailsToForm(unit.category, detail?.details));
  const [reason, setReason] = useState("");
  const [localErrors, setLocalErrors] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  const fields = visibleTypedFields(unit.category, detail || unit);
  const original = typedToForm(detail || unit);
  // "85.5" and "85.50" are the same area; compare numbers for the numeric fields so a retyped value is not a change.
  const sameValue = (f, a, b) => {
    const x = String(a ?? "").trim();
    const y = String(b ?? "").trim();
    return f.kind === "text" || x === "" || y === "" ? x === y : Number(x) === Number(y);
  };
  const changedTyped = fields.filter((f) => !sameValue(f, typed[f.name], original[f.name]));
  const originalDetails = buildDetails(unit.category, detailsToForm(unit.category, detail?.details)).details;
  const nextDetails = buildDetails(unit.category, details);
  const detailsChanged = !sameDetails(originalDetails, nextDetails.details);
  const changed = rename
    ? identifier.trim() !== "" && identifier.trim() !== unit.identifier
    : changedTyped.length > 0 || detailsChanged;
  const reasonOk = reason.trim().length >= REASON_MIN;

  async function submit(event) {
    event.preventDefault();
    if (!changed || !reasonOk) return;
    const payload = {};
    if (rename) {
      payload.identifier = identifier.trim();
    } else {
      const t = buildTyped(changedTyped, typed, { clearBlank: true });
      const errors = { ...t.errors, ...(detailsChanged ? nextDetails.errors : {}) };
      setLocalErrors(errors);
      if (Object.keys(errors).length) return;
      Object.assign(payload, t.values);
      if (detailsChanged) payload.details = nextDetails.details;
    }
    payload.reason = reason.trim();
    setBusy(true);
    setError(null);
    try {
      await onDone(await editUnit(unit.id, payload));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const fieldErrors = error?.fieldErrors || {};
  return (
    <Modal title={rename ? `Rename unit ${unit.identifier}` : `Edit unit ${unit.identifier}`} onClose={onClose}>
      <form className="edit-form" onSubmit={submit}>
        <p className="muted">
          {rename
            ? "Any sale of this unit stays attached to it under the new identifier. Documents already printed keep the old one."
            : `${categoryLabel(unit.category)}. The category cannot be changed: a unit registered under the wrong category is removed and registered again.`}
        </p>
        {error && !Object.keys(fieldErrors).length ? <p className="form-error" role="alert">{error.message}</p> : null}
        {rename ? (
          <label>
            New identifier
            <input value={identifier} maxLength={50} onChange={(e) => setIdentifier(e.target.value)} />
            {fieldErrors.identifier ? <span className="field-error" role="alert">{fieldErrors.identifier[0]}</span> : null}
          </label>
        ) : (
          <UnitFields category={unit.category} current={detail || unit} typed={typed} setTyped={setTyped}
            details={details} setDetails={setDetails} errors={localErrors} />
        )}
        <label>
          Reason for the change (required, at least 3 characters)
          <input value={reason} onChange={(e) => setReason(e.target.value)} />
        </label>
        <p className="muted small">
          A reason is needed for every change here, because the system requires one for any unit that has ever had a
          sale, including a cancelled one, and this screen cannot see cancelled sales. It is kept in the unit&apos;s history.
        </p>
        <div className="form-actions">
          <button type="submit" className="btn btn-primary" disabled={!changed || !reasonOk || busy}>
            {busy ? "Saving…" : rename ? "Rename unit" : "Save changes"}
          </button>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Modal>
  );
}
