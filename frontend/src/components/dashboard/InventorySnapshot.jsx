import { useQuery } from "@tanstack/react-query";
import { getInventory } from "../../api/dashboard.js";
import { formatNumber } from "../../utils/format.js";
import SegmentedBar from "./SegmentedBar.jsx";

/** One kind of inventory as a bar and its legend. The counts are exactly the ones the API sent; part paid and fully paid are
 *  used only when the API sent them (it does not send them to every role). Plots and property units are separate blocks and
 *  are never added together. */
function Block({ title, block }) {
  const split = block.part_paid !== undefined && block.fully_paid !== undefined;
  const parts = split
    ? [
        { key: "fully_paid", label: "Fully paid", value: block.fully_paid, tone: "paid" },
        { key: "part_paid", label: "Part paid", value: block.part_paid, tone: "part" },
        { key: "available", label: "Available", value: block.available, tone: "free" },
      ]
    : [
        { key: "sold", label: "Sold", value: block.sold, tone: "paid" },
        { key: "available", label: "Available", value: block.available, tone: "free" },
      ];
  return (
    <div className="dash-snap-block">
      <p className="dash-snap-title"><span>{title}</span><span className="dash-snap-total">{formatNumber(block.total)} in total</span></p>
      <SegmentedBar segments={parts} total={block.total} />
      <ul className="dash-legend">
        {parts.map((p) => (
          <li key={p.key}><span className={`dash-swatch tone-${p.tone}`} aria-hidden="true" /><span>{p.label}</span><strong>{formatNumber(p.value)}</strong></li>
        ))}
      </ul>
    </div>
  );
}

/** A compact inventory view for the top of the dashboard. It reads the same query as the detailed Inventory section lower
 *  down (same key, so there is still one request) and stays out of the way while that is loading or if it failed: the
 *  detailed section is the one that shows the error and the retry. */
export default function InventorySnapshot() {
  const query = useQuery({ queryKey: ["dashboard", "inventory"], queryFn: getInventory });
  if (!query.isSuccess) return null;
  const { plots, units } = query.data;
  return (
    <section className="dash-card" aria-labelledby="inventory-snapshot-title">
      <h2 id="inventory-snapshot-title" className="dash-card-title">Inventory snapshot</h2>
      <div className={units ? "dash-grid-2" : undefined}>
        <Block title="Plots" block={plots} />
        {units ? <Block title="Property units" block={units} /> : null}
      </div>
    </section>
  );
}
