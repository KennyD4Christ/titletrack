import { detailFields, visibleTypedFields } from "../../utils/units.js";

/** The attribute inputs shared by registering and editing a unit: the typed fields the category shows, then its
 *  optional details. Every input is optional; `errors` maps a field name or detail key to a message. */
export default function UnitFields({ category, current, typed, setTyped, details, setDetails, errors = {} }) {
  const fields = visibleTypedFields(category, current);
  const extras = detailFields(category);
  const setT = (name, value) => setTyped({ ...typed, [name]: value });
  const setD = (key, value) => setDetails({ ...details, [key]: value });
  return (
    <>
      <div className="form-grid">
        {fields.map((f) => (
          <label key={f.name}>
            {f.label}
            <input value={typed[f.name] ?? ""} inputMode={f.kind === "text" ? undefined : "decimal"} maxLength={f.kind === "text" ? f.maxLength : undefined}
              onChange={(e) => setT(f.name, e.target.value)} />
            {errors[f.name] ? <span className="field-error" role="alert">{errors[f.name]}</span> : null}
          </label>
        ))}
      </div>
      {extras.length ? (
        <fieldset className="form-grid">
          <legend className="muted small">Optional details for this category</legend>
          {extras.map((f) => (
            <label key={f.key}>
              {f.label}
              {f.kind === "bool" ? (
                <select value={details[f.key] ?? ""} onChange={(e) => setD(f.key, e.target.value)}>
                  <option value="">Not stated</option><option value="true">Yes</option><option value="false">No</option>
                </select>
              ) : f.kind === "choice" ? (
                <select value={details[f.key] ?? ""} onChange={(e) => setD(f.key, e.target.value)}>
                  <option value="">Not stated</option>
                  {f.choices.map((c) => <option key={c} value={c}>{c}</option>)}
                </select>
              ) : (
                <input value={details[f.key] ?? ""} maxLength={f.kind === "text" ? f.maxLength : undefined}
                  inputMode={f.kind === "text" ? undefined : "decimal"} onChange={(e) => setD(f.key, e.target.value)} />
              )}
              {errors[f.key] ? <span className="field-error" role="alert">{errors[f.key]}</span> : null}
            </label>
          ))}
        </fieldset>
      ) : null}
    </>
  );
}
