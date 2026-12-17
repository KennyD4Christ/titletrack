import { useState } from "react";
import { registerUnit } from "../../api/units.js";
import Modal from "../common/Modal.jsx";
import UnitFields from "./UnitFields.jsx";
import { CATEGORIES, buildDetails, buildTyped, categoryLabel, visibleTypedFields } from "../../utils/units.js";

/** Register one unit in an estate, with no sale. Only the category and identifier are asked for by the server; every
 *  other field is optional, and what it refuses is shown as it words it. */
export default function RegisterUnitModal({ estate, onClose, onDone }) {
  const [category, setCategory] = useState("");
  const [identifier, setIdentifier] = useState("");
  const [typed, setTyped] = useState({});
  const [details, setDetails] = useState({});
  const [localErrors, setLocalErrors] = useState({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const serverFieldErrors = error?.fieldErrors || {};
  const ready = category !== "" && identifier.trim() !== "";

  function chooseCategory(next) {
    setCategory(next);
    setDetails({});            // a detail of one category is not a detail of another
    setLocalErrors({});
    setError(null);
  }

  async function submit(event) {
    event.preventDefault();
    if (!ready) return;
    const t = buildTyped(visibleTypedFields(category, typed), typed);
    const d = buildDetails(category, details);
    const errors = { ...t.errors, ...d.errors };
    setLocalErrors(errors);
    if (Object.keys(errors).length) return;
    const payload = { estate: estate.id, category, identifier: identifier.trim(), ...t.values };
    if (Object.keys(d.details).length) payload.details = d.details;
    setBusy(true);
    setError(null);
    try {
      await onDone(await registerUnit(payload));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Register a unit" onClose={onClose}>
      <form className="edit-form" onSubmit={submit}>
        <p className="muted">{`Adds a unit to ${estate.name} that has not been sold. Only the category and identifier are required.`}</p>
        {error && !Object.keys(serverFieldErrors).length ? <p className="form-error" role="alert">{error.message}</p> : null}
        <div className="form-grid">
          <label>
            Category
            <select value={category} onChange={(e) => chooseCategory(e.target.value)}>
              <option value="">Choose a category</option>
              {CATEGORIES.map((code) => <option key={code} value={code}>{categoryLabel(code)}</option>)}
            </select>
            {serverFieldErrors.category ? <span className="field-error" role="alert">{serverFieldErrors.category[0]}</span> : null}
          </label>
          <label>
            Unit identifier
            <input value={identifier} maxLength={50} onChange={(e) => setIdentifier(e.target.value)} />
            {serverFieldErrors.identifier ? <span className="field-error" role="alert">{serverFieldErrors.identifier[0]}</span> : null}
          </label>
        </div>
        {category ? (
          <UnitFields category={category} current={{}} typed={typed} setTyped={setTyped} details={details} setDetails={setDetails} errors={localErrors} />
        ) : <p className="muted small">Choose a category to see the fields that apply to it.</p>}
        <div className="form-actions">
          <button type="submit" className="btn btn-primary" disabled={!ready || busy}>{busy ? "Registering…" : "Register unit"}</button>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </Modal>
  );
}
