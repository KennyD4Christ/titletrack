import RankedBars from "./RankedBars.jsx";

// Used only by the Managing Director's (and Viewer's) home.
export default function DelayReasons({ rows }) {
  if (!rows.length) return null;
  return (
    <section className="dash-card" aria-labelledby="reasons-title">
      <h2 id="reasons-title" className="dash-card-title">Why things are stuck</h2>
      <RankedBars label="Delay reasons" items={rows.map((r) => ({ key: r.reason, label: r.reason, value: r.count }))} />
    </section>
  );
}
