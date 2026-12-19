import { Link } from "react-router-dom";
import { obligationsLink } from "../../utils/links.js";
import SegmentedBar from "./SegmentedBar.jsx";

/** The ageing buckets as one segmented bar plus the same linked list the Manager's AgeingChart has. */
export default function ExecAgeing({ ageing }) {
  const items = [
    { key: "d0_30", label: "0–30 days", value: ageing.d0_30, href: obligationsLink({ age_max: 30 }), tone: "age1" },
    { key: "d31_60", label: "31–60 days", value: ageing.d31_60, href: obligationsLink({ age_min: 31, age_max: 60 }), tone: "age2" },
    { key: "d61_90", label: "61–90 days", value: ageing.d61_90, href: obligationsLink({ age_min: 61, age_max: 90 }), tone: "age3" },
    { key: "d90_plus", label: "Over 90 days", value: ageing.d90_plus, href: obligationsLink({ age_min: 91 }), tone: "age4" },
  ];
  const total = items.reduce((sum, i) => sum + i.value, 0);
  return (
    <section className="dash-card" aria-labelledby="ageing-title">
      <h2 id="ageing-title" className="dash-card-title">How long documents have been outstanding</h2>
      <SegmentedBar segments={items} total={total} />
      <ul className="dash-age-list" aria-label="Ageing">
        {items.map((i) => (
          <li key={i.key}>
            <span className={`dash-swatch tone-${i.tone}`} aria-hidden="true" />
            <Link to={i.href}>{i.label}</Link>
            <span className="dash-age-value">{i.value}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
