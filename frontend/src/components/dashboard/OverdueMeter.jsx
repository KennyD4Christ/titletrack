import { share } from "./dashFormat.js";

/** A thin bar beside an overdue count: how much of the open work is overdue. Decorative only (the counts are in the table),
 *  so it carries no text and is hidden from assistive technology. */
export default function OverdueMeter({ overdue, open }) {
  if (!(open > 0)) return null;
  return (
    <span className="dash-meter" aria-hidden="true">
      <span className="dash-meter-fill" style={{ width: `${share(overdue, open)}%` }} />
    </span>
  );
}
