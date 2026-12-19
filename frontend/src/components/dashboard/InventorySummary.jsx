import { useQuery } from "@tanstack/react-query";
import { getInventory } from "../../api/dashboard.js";
import { formatNumber, plural } from "../../utils/format.js";
import ExportButton from "../common/ExportButton.jsx";
import LoadingState from "../common/LoadingState.jsx";
import ErrorState from "../common/ErrorState.jsx";

const COUNTS = [
  ["total", "Total"], ["available", "Available"], ["sold", "Sold"], ["part_paid", "Part paid"], ["fully_paid", "Fully paid"],
];

/** Counts of one kind of inventory. Part paid and fully paid are shown only when the backend sent them (it sends them
 *  to roles that may see sales); nothing is worked out here. */
function Counts({ block, factsClass }) {
  return (
    <dl className={factsClass}>
      {COUNTS.filter(([key]) => block[key] !== undefined).map(([key, label]) => (
        <div key={key}><dt>{label}</dt><dd>{formatNumber(block[key])}</dd></div>
      ))}
    </dl>
  );
}

// Class names per presentation. The default (no variant) is the markup the page always had; the executive and Manager
// variants keep the same elements and text and only change class names.
const CLASSES = {
  exec: { card: "dash-card", title: "dash-card-title", table: "dash-table", facts: "dash-facts", grid: "dash-grid-2" },
  manager: { card: "mgr-card", title: "mgr-card-title", table: "mgr-table", facts: "mgr-facts", grid: "mgr-grid-2" },
};
const DEFAULT_CLASSES = { card: "card", title: undefined, table: undefined, facts: "facts", grid: "grid-2" };

/** The dashboard's inventory summary. Plots and property units are different inventory: each has its own counts and
 *  they are never added into one total. A package sale (a house sold with the plot it stands on) is one sale, so it
 *  is mentioned once, as a count of sales, not as a third kind of inventory. */
export default function InventorySummary({ variant }) {
  // `variant` is "exec" (Managing Director / Viewer) or "manager": same elements and text, different class names.
  // Without a variant the markup is exactly what it always was.
  const cls = CLASSES[variant] ?? DEFAULT_CLASSES;
  const cardClass = cls.card;
  const tableClass = cls.table;
  const query = useQuery({ queryKey: ["dashboard", "inventory"], queryFn: getInventory });
  if (query.isPending) {
    return <section className={cardClass} aria-labelledby="inventory-title"><h2 id="inventory-title" className={cls.title}>Inventory</h2><LoadingState /></section>;
  }
  if (query.isError) {
    return <section className={cardClass} aria-labelledby="inventory-title"><h2 id="inventory-title" className={cls.title}>Inventory</h2><ErrorState error={query.error} onRetry={() => query.refetch()} /></section>;
  }
  const { plots, units, by_estate: estates } = query.data;
  return (
    <section className={cardClass} aria-labelledby="inventory-title">
      <div className="card-heading">
        <h2 id="inventory-title" className={cls.title}>Inventory</h2>
        <div className="export-group">
          <ExportButton path="/api/exports/inventory/" label="Download inventory CSV" fallbackName="titletrack-inventory.csv"
            needs={["view_plot_board"]} title="Plot and unit counts for every estate." />
          {/* Only when the unit feature is on: the dashboard sends no unit block while it is off. */}
          {units ? (
            <ExportButton path="/api/exports/units/" label="Download units CSV" fallbackName="titletrack-units.csv"
              needs={["view_plot_board"]} title="Every unit in every estate: identifier, category, status and linked plot." />
          ) : null}
        </div>
      </div>
      <div className={units ? cls.grid : undefined}>
        <div>
          <h3>Plots</h3>
          <Counts block={plots} factsClass={cls.facts} />
        </div>
        {units ? (
          <div>
            <h3>Property units</h3>
            <Counts block={units} factsClass={cls.facts} />
            {units.houses.total > 0 ? (
              <p className="muted small">{`Houses: ${formatNumber(units.houses.linked)} linked to a plot, ${formatNumber(units.houses.unlinked)} not linked.`}</p>
            ) : null}
          </div>
        ) : null}
      </div>
      {units && units.by_category.length ? (
        <div className="table-wrap">
          <table className={tableClass}>
            <caption className="sr-only">Property units by category</caption>
            <thead>
              <tr>
                <th>Category</th><th className="num">Total</th><th className="num">Available</th><th className="num">Sold</th>
                {units.by_category[0].part_paid !== undefined ? <><th className="num">Part paid</th><th className="num">Fully paid</th></> : null}
              </tr>
            </thead>
            <tbody>
              {units.by_category.map((c) => (
                <tr key={c.category}>
                  <td>{c.label}</td>
                  <td className="num">{formatNumber(c.total)}</td>
                  <td className="num">{formatNumber(c.available)}</td>
                  <td className="num">{formatNumber(c.sold)}</td>
                  {c.part_paid !== undefined ? <><td className="num">{formatNumber(c.part_paid)}</td><td className="num">{formatNumber(c.fully_paid)}</td></> : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {units && units.packages_sold > 0 ? (
        <p className="muted small">
          {`${plural(units.packages_sold, "package sale")} (a house sold together with its plot). Each is one sale: it counts once in Plots sold and once in Property units sold.`}
        </p>
      ) : null}
      {estates.length ? (
        <div className="table-wrap">
          <table className={tableClass}>
            <caption className="sr-only">Inventory by estate</caption>
            <thead>
              <tr>
                <th>Estate</th><th className="num">Plots available</th><th className="num">Plots sold</th>
                {units ? <><th className="num">Units available</th><th className="num">Units sold</th></> : null}
              </tr>
            </thead>
            <tbody>
              {estates.map((e) => (
                <tr key={e.estate_id}>
                  <td>{e.estate}</td>
                  <td className="num">{formatNumber(e.plots.available)}</td>
                  <td className="num">{formatNumber(e.plots.sold)}</td>
                  {units && e.units ? <><td className="num">{formatNumber(e.units.available)}</td><td className="num">{formatNumber(e.units.sold)}</td></> : null}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
