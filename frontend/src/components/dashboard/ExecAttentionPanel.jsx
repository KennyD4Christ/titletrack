import { Link } from "react-router-dom";
import { obligationsLink } from "../../utils/links.js";

// Same six tiles, same filters and the same tones as the AttentionPanel that the Manager's home still uses.
const TILES = [
  { key: "overdue", label: "Overdue", params: { overdue: 1 }, tone: "danger" },
  { key: "due_soon", label: "Due this week", params: { due_within: 7 }, tone: "warn" },
  { key: "stale", label: "Not updated in 14+ days", params: { stale: 1 }, tone: "warn" },
  { key: "awaiting_external", label: "Waiting on others", params: { status: "awaiting_external" }, tone: "" },
  { key: "incomplete", label: "Need an owner or next action", params: { incomplete: 1 }, tone: "warn" },
  { key: "open", label: "All open", params: { open: 1 }, tone: "" },
];

export default function ExecAttentionPanel({ attention }) {
  return (
    <section className="dash-card" aria-labelledby="attention-title">
      <h2 id="attention-title" className="dash-card-title">What needs attention</h2>
      <div className="dash-tiles">
        {TILES.map((t) => {
          const tone = attention[t.key] > 0 ? t.tone : "";
          return (
            <Link key={t.key} to={obligationsLink(t.params)} className={`dash-tile ${t.key === "overdue" ? "is-lead" : ""} ${t.key === "open" ? "is-wide" : ""} ${tone ? `tone-${tone}` : ""}`}>
              <span className="dash-tile-count">{attention[t.key]}</span>
              <span className="dash-tile-label"><span className="dash-dot" aria-hidden="true" />{t.label}</span>
            </Link>
          );
        })}
      </div>
      <p className="dash-note">These counts can overlap: one case may appear in several of them, so do not add them up.</p>
    </section>
  );
}
