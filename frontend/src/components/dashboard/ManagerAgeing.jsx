import { Link } from "react-router-dom";
import { obligationsLink } from "../../utils/links.js";

/** The four ageing buckets as one segmented bar, with every exact count and filter link in the list under it. */
export default function ManagerAgeing({ ageing }) {
  const items = [
    { key: "d0_30", label: "0–30 days", value: ageing.d0_30, href: obligationsLink({ age_max: 30 }), tone: "age1" },
    { key: "d31_60", label: "31–60 days", value: ageing.d31_60, href: obligationsLink({ age_min: 31, age_max: 60 }), tone: "age2" },
    { key: "d61_90", label: "61–90 days", value: ageing.d61_90, href: obligationsLink({ age_min: 61, age_max: 90 }), tone: "age3" },
    { key: "d90_plus", label: "Over 90 days", value: ageing.d90_plus, href: obligationsLink({ age_min: 91 }), tone: "age4" },
  ];
  // Only used to size the bar (each part is its count out of the four together); this total is never shown.
  const total = items.reduce((sum, i) => sum + i.value, 0);
  return (
    <section className="mgr-card" aria-labelledby="ageing-title">
      <h2 id="ageing-title" className="mgr-card-title">How long documents have been outstanding</h2>
      <span className="mgr-seg" aria-hidden="true">
        {items.filter((i) => i.value > 0 && total > 0).map((i) => (
          <span key={i.key} className={`mgr-seg-part tone-${i.tone}`} style={{ width: `${Math.min(100, (i.value / total) * 100)}%` }} />
        ))}
      </span>
      <ul className="mgr-age-list" aria-label="Ageing">
        {items.map((i) => (
          <li key={i.key}>
            <span className={`mgr-swatch tone-${i.tone}`} aria-hidden="true" />
            <Link to={i.href}>{i.label}</Link>
            <span className="mgr-age-value">{i.value}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
