/** A ranked list of reasons with a bar under each label. Rows stay in the order the API sent them; nothing is re-sorted or
 *  recalculated. Bars are scaled to the largest count. */
export default function RankedBars({ items, label }) {
  const max = Math.max(1, ...items.map((i) => i.value));
  return (
    <ul className="dash-ranked" aria-label={label}>
      {items.map((item) => (
        <li key={item.key ?? item.label} className="dash-ranked-row">
          <span className="dash-ranked-label">{item.label}</span>
          <span className="dash-ranked-value">{item.value}</span>
          <span className="dash-ranked-track" aria-hidden="true">
            <span className="dash-ranked-fill" style={{ width: `${(item.value / max) * 100}%` }} />
          </span>
        </li>
      ))}
    </ul>
  );
}
