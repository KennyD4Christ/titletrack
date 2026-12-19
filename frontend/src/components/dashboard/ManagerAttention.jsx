import { Link } from "react-router-dom";
import { obligationsLink } from "../../utils/links.js";

// The same six categories, filters and tones as the AttentionPanel that the other pages use.
const TILES = [
  { key: "overdue", label: "Overdue", params: { overdue: 1 }, tone: "danger" },
  { key: "due_soon", label: "Due this week", params: { due_within: 7 }, tone: "warn" },
  { key: "stale", label: "Not updated in 14+ days", params: { stale: 1 }, tone: "warn" },
  { key: "awaiting_external", label: "Waiting on others", params: { status: "awaiting_external" }, tone: "" },
  { key: "incomplete", label: "Need an owner or next action", params: { incomplete: 1 }, tone: "warn" },
  { key: "open", label: "All open", params: { open: 1 }, tone: "" },
];

export default function ManagerAttention({ attention }) {
  return (
    <section className="mgr-card" aria-labelledby="attention-title">
      <h2 id="attention-title" className="mgr-card-title">What needs attention</h2>
      <div className="mgr-tiles">
        {TILES.map((t) => {
          const tone = attention[t.key] > 0 ? t.tone : "";
          return (
            <Link key={t.key} to={obligationsLink(t.params)} className={`mgr-tile ${t.key === "overdue" ? "is-lead" : ""} ${tone ? `tone-${tone}` : ""}`}>
              <span className="mgr-tile-count">{attention[t.key]}</span>
              <span className="mgr-tile-label"><span className="mgr-dot" aria-hidden="true" />{t.label}</span>
            </Link>
          );
        })}
      </div>
    </section>
  );
}
