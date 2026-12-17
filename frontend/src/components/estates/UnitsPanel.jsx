import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { getUnitBoard, removeUnit, unlinkUnit } from "../../api/units.js";
import { listAllUnitsOfEstate } from "../../api/pagedLists.js";
import { hasPaymentDetail } from "../../utils/plotBoard.js";
import { plural } from "../../utils/format.js";
import {
  CATEGORIES, categoryLabel, filterUnits, mergeUnits, sortUnits, summariseUnits,
} from "../../utils/units.js";
import LoadingState from "../common/LoadingState.jsx";
import ErrorState from "../common/ErrorState.jsx";
import EmptyState from "../common/EmptyState.jsx";
import Pagination from "../obligations/Pagination.jsx";
import ExportButton from "../common/ExportButton.jsx";
import ReasonModal from "../sales/ReasonModal.jsx";
import UnitTable from "./UnitTable.jsx";
import UnitPanel from "./UnitPanel.jsx";
import RegisterUnitModal from "./RegisterUnitModal.jsx";
import EditUnitModal from "./EditUnitModal.jsx";
import LinkUnitModal from "./LinkUnitModal.jsx";

const PAGE_SIZE = 100;

/** The Units tab of an estate. Two reads, joined by unit id: the unit board (live status, one query) and the unit list
 *  (details and the linked plot's number, every page). Status always comes from the board; nothing is worked out from
 *  the absence of a sale. If either read is incomplete the screen says so rather than presenting it as the whole. */
export default function UnitsPanel({ estate, plots, canManage }) {
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [modal, setModal] = useState(null);
  const [notice, setNotice] = useState("");

  // Live, derived data: like the plot board, always read again when this tab opens.
  const board = useQuery({ queryKey: ["unit-board", String(estate.id)], queryFn: () => getUnitBoard(estate.id), staleTime: 0 });
  const list = useQuery({ queryKey: ["units", String(estate.id)], queryFn: () => listAllUnitsOfEstate(estate.id), staleTime: 0, enabled: board.isSuccess });

  const units = useMemo(
    () => (board.data ? sortUnits(mergeUnits(board.data.units, list.data?.results)) : []),
    [board.data, list.data],
  );
  const q = params.get("uq") || "";
  const category = params.get("ucat") || "";
  const status = params.get("ustatus") || "";
  const link = params.get("ulink") || "";
  const page = Math.max(1, Number(params.get("upage")) || 1);
  const rows = useMemo(() => filterUnits(units, { q, category, status, link }), [units, q, category, status, link]);
  const selected = units.find((u) => String(u.id) === params.get("unit")) || null;

  function update(patch, { keepPage = false } = {}) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(patch)) {
      if (value === "" || value === null || value === undefined) next.delete(key);
      else next.set(key, String(value));
    }
    if (!keepPage) next.delete("upage");
    setParams(next, { replace: true });
  }

  const refreshAll = () => Promise.all(
    ["unit-board", "units", "plot-board"].map((key) => queryClient.invalidateQueries({ queryKey: [key] })),
  );
  async function changed(message, nextUnitId) {
    setModal(null);
    setNotice(message);
    if (nextUnitId !== undefined) update({ unit: nextUnitId }, { keepPage: true });
    await refreshAll();
  }
  const close = () => setModal(null);

  if (board.isPending) return <LoadingState label="Loading the units…" />;
  if (board.isError && !board.data) {
    // The server answers 404 to every unit route while the feature is off. That is the only signal there is, so it is
    // reported as "unavailable" (not as "no units"), with no way to register or change anything. Any other failure
    // (a lost connection, a refusal, a server error) is shown as itself and can be retried.
    if (board.error?.status === 404) {
      return (
        <section className="card" aria-label="Units">
          <EmptyState title="Property-unit inventory is unavailable.">
            It may be switched off for this system, or this server may not support it yet. Plots and the site plan are not affected.
          </EmptyState>
        </section>
      );
    }
    return <section className="card" aria-label="Units"><ErrorState error={board.error} onRetry={() => board.refetch()} /></section>;
  }

  const data = board.data;
  const totals = summariseUnits(units);
  const showPayment = hasPaymentDetail(units);
  const listFailed = list.isError;
  const listLoading = list.isPending || list.isFetching && !list.data;
  const listComplete = Boolean(list.data) && list.data.count === list.data.results.length;
  const listCount = list.data?.count;
  const disagree = !data.truncated && listComplete && listCount !== data.units.length;
  const pageRows = rows.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const filtered = Boolean(q || category || status || link);

  return (
    <div className="stack">
      {notice ? <p className="banner banner-ok" role="status">{notice}</p> : null}
      {board.isError ? (
        <p className="banner banner-warn" role="status">
          {"The latest unit status could not be loaded, so what is shown may be out of date. "}
          <button type="button" className="linklike" onClick={() => board.refetch()}>Try again</button>
        </p>
      ) : null}
      {data.truncated ? (
        <p className="banner banner-warn" role="status">
          {`This estate has more units than can be shown at once. Only the first ${data.units.length}`}
          {listCount !== undefined ? ` of ${listCount}` : ""}
          {" are listed, and the totals, search and filters below cover those only."}
        </p>
      ) : null}
      {listFailed ? (
        <p className="banner banner-warn" role="status">
          {"The extra details of the units (such as each linked plot's number) could not be loaded. Status is still shown, but units cannot be edited until they load. "}
          <button type="button" className="linklike" onClick={() => list.refetch()}>Try again</button>
        </p>
      ) : null}
      {list.data && !listComplete ? (
        <p className="banner banner-warn" role="status">{`Only ${list.data.results.length} of ${list.data.count} units' details could be loaded, so some units cannot be edited.`}</p>
      ) : null}
      {disagree ? (
        <p className="banner banner-warn" role="status">
          {"The unit list and the unit board disagree, so units may have just been added or removed. "}
          <button type="button" className="linklike" onClick={refreshAll}>Reload</button>
        </p>
      ) : null}

      <section aria-label="Unit totals">
        <div className="tiles">
          <div className="tile static"><span className="tile-count">{totals.total}</span><span className="tile-label">Units</span></div>
          <div className="tile static ok"><span className="tile-count">{totals.available}</span><span className="tile-label">Available</span></div>
          <div className="tile static"><span className="tile-count">{totals.sold}</span><span className="tile-label">Sold</span></div>
          {showPayment ? (
            <>
              <div className="tile static"><span className="tile-count">{totals.partPaid}</span><span className="tile-label">Part paid</span></div>
              <div className="tile static"><span className="tile-count">{totals.fullyPaid}</span><span className="tile-label">Fully paid</span></div>
            </>
          ) : null}
          <div className="tile static"><span className="tile-count">{totals.housesLinked}</span><span className="tile-label">Houses linked to a plot</span></div>
          <div className="tile static"><span className="tile-count">{totals.housesUnlinked}</span><span className="tile-label">Houses not linked</span></div>
        </div>
        {totals.total > 0 ? (
          <ul className="category-counts" aria-label="Units by category">
            {totals.byCategory.filter((c) => c.count > 0).map((c) => <li key={c.code}>{`${c.label}: ${c.count}`}</li>)}
          </ul>
        ) : null}
      </section>

      {units.length === 0 ? (
        <section className="card">
          <EmptyState title="No units registered yet.">
            {canManage ? "Register this estate's apartments, houses, shops and offices one at a time." : "Units appear here once they have been registered."}
          </EmptyState>
          {canManage ? (
            <div className="form-actions">
              <button type="button" className="btn btn-primary" onClick={() => setModal({ type: "register" })}>Register unit</button>
            </div>
          ) : null}
        </section>
      ) : (
        <div className="plot-layout">
          <section className="card" aria-label="Units">
            <form className="filters" role="search" onSubmit={(e) => e.preventDefault()}>
              <label>
                Search unit identifier
                <input type="search" value={q} onChange={(e) => update({ uq: e.target.value })} />
              </label>
              <label>
                Category
                <select value={category} onChange={(e) => update({ ucat: e.target.value })}>
                  <option value="">All</option>
                  {CATEGORIES.map((code) => <option key={code} value={code}>{categoryLabel(code)}</option>)}
                </select>
              </label>
              <label>
                Status
                <select value={status} onChange={(e) => update({ ustatus: e.target.value })}>
                  <option value="">All</option>
                  <option value="available">Available</option>
                  <option value="sold">Sold</option>
                </select>
              </label>
              <label>
                Plot link
                <select value={link} onChange={(e) => update({ ulink: e.target.value })}>
                  <option value="">All</option>
                  <option value="linked">Houses linked to a plot</option>
                  <option value="unlinked">Houses not linked</option>
                </select>
              </label>
              <div className="filter-actions">
                <button type="button" className="btn" onClick={() => update({ uq: "", ucat: "", ustatus: "", ulink: "" })}>Clear filters</button>
                <ExportButton path="/api/exports/units/" params={{ estate: estate.id }} label="Download units CSV"
                  fallbackName="titletrack-units.csv" needs={["view_plot_board"]} className="btn"
                  title="Downloads every unit of this estate, not only the rows the filters show." />
                {canManage ? <button type="button" className="btn btn-primary" onClick={() => setModal({ type: "register" })}>Register unit</button> : null}
              </div>
            </form>
            {rows.length === 0 ? (
              <EmptyState title="No units match these filters." />
            ) : (
              <>
                <UnitTable estateName={estate.name} rows={pageRows} plots={plots} selectedId={selected?.id}
                  onSelect={(id) => update({ unit: id }, { keepPage: true })} />
                <Pagination page={page} pageSize={PAGE_SIZE} count={rows.length} onPage={(p) => update({ upage: p }, { keepPage: true })} />
              </>
            )}
            {filtered && rows.length > 0 ? <p className="muted small">{`${plural(rows.length, "unit")} match these filters.`}</p> : null}
          </section>
          {selected ? (
            <UnitPanel estate={estate} unit={selected} plots={plots} canManage={canManage}
              onClose={() => update({ unit: "" }, { keepPage: true })}
              onEdit={() => setModal({ type: "edit" })} onRename={() => setModal({ type: "rename" })}
              onLink={() => setModal({ type: "link" })} onUnlink={() => setModal({ type: "unlink" })}
              onRemove={() => setModal({ type: "remove" })} />
          ) : (
            <aside className="card muted plot-hint">
              {listLoading ? "Select a unit to see its details (loading the rest…)." : `Select a unit to see its details. ${plural(units.length, "unit")} in this estate.`}
            </aside>
          )}
        </div>
      )}

      {modal?.type === "register" ? (
        <RegisterUnitModal estate={estate} onClose={close}
          onDone={(unit) => changed(`Unit ${unit.identifier} registered.`, unit.id)} />
      ) : null}
      {modal?.type === "edit" && selected ? (
        <EditUnitModal unit={selected} mode="edit" onClose={close} onDone={(unit) => changed(`Unit ${unit.identifier} saved.`)} />
      ) : null}
      {modal?.type === "rename" && selected ? (
        <EditUnitModal unit={selected} mode="rename" onClose={close} onDone={(unit) => changed(`Unit renamed to ${unit.identifier}.`)} />
      ) : null}
      {modal?.type === "link" && selected ? (
        <LinkUnitModal unit={selected} plots={plots} units={units} onClose={close}
          onDone={(unit, plot) => changed(`Unit ${unit.identifier} linked to plot ${plot?.plot_number ?? unit.underlying_plot_number}.`)} />
      ) : null}
      {modal?.type === "unlink" && selected ? (
        <ReasonModal
          title={`Unlink ${selected.identifier} from its plot`}
          intro="The house and the plot go back to being separate records. Once a unit has had a sale, even a cancelled one, its plot link can no longer change."
          label="Reason for unlinking it"
          placeholder="e.g. Linked to the wrong plot"
          submitLabel="Unlink from plot"
          danger
          onClose={close}
          onSubmit={async (reason) => {
            await unlinkUnit(selected.id, { reason });
            await changed(`Unit ${selected.identifier} unlinked from its plot.`);
          }}
        />
      ) : null}
      {modal?.type === "remove" && selected ? (
        <ReasonModal
          title={`Remove unit ${selected.identifier}`}
          intro="Only a unit that never had a sale can be removed, and a cancelled sale counts. The record of the removal is kept."
          label="Reason for removing it"
          placeholder="e.g. Registered under the wrong category"
          submitLabel="Remove unit"
          danger
          onClose={close}
          onSubmit={async (reason) => {
            await removeUnit(selected.id, { reason });
            update({ unit: "" }, { keepPage: true });
            await changed(`Unit ${selected.identifier} removed.`);
          }}
        />
      ) : null}
    </div>
  );
}
