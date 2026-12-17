import { useEffect, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { listAllEstates } from "../../api/pagedLists.js";
import { getPlotBoard } from "../../api/inventory.js";
import { getUnitBoard } from "../../api/units.js";
import { CATEGORIES, HOUSE_CATEGORIES, categoryLabel } from "../../utils/units.js";
import { SALE_KIND_PACKAGE, describeUnit, linkedPlot, saleChoices } from "../../utils/saleUnits.js";

/**
 * Estate and unit selection for a sale of a unit on its own (kind "unit") or of a house together with its plot
 * (kind "package"). The unit list is the live unit board; a unit is offered only if the board says it is available.
 * Houses linked to a plot are offered only as a package (the server refuses them as a unit on its own). In a package
 * the plot is not chosen: it is the plot the house stands on, shown read-only and sent with the house.
 *
 * It reports upward through onSelectionChange(valid, packagePlotNumber): valid only when the estate is known, the
 * board is fully loaded and the chosen unit is currently offered (and, for a package, its plot is identified).
 */
export default function SaleUnitFields({
  kind, estateChoice, setEstateChoice, unitId, setUnitId, fieldError, onSelectionChange,
}) {
  const [category, setCategory] = useState("");
  const isPackage = kind === SALE_KIND_PACKAGE;

  const estatesQuery = useQuery({ queryKey: ["new-sale", "estates"], queryFn: listAllEstates, retry: false });
  const boardQuery = useQuery({
    queryKey: ["unit-board", String(estateChoice)],
    queryFn: () => getUnitBoard(estateChoice),
    enabled: Boolean(estateChoice),
    staleTime: 0,
    retry: false,
  });
  // Only a package needs the plot board: the unit board carries the linked plot's id, not its number.
  const plotQuery = useQuery({
    queryKey: ["plot-board", estateChoice],
    queryFn: () => getPlotBoard(estateChoice),
    enabled: Boolean(estateChoice) && isPackage,
    staleTime: 0,
    retry: false,
  });

  useEffect(() => setCategory(""), [kind]);        // a category of one kind of sale is not one of the other

  const board = boardQuery.data;
  const boardReady = boardQuery.isSuccess && !boardQuery.isFetching;
  const plotsReady = !isPackage || (plotQuery.isSuccess && !plotQuery.isFetching);
  const choices = useMemo(() => saleChoices(board?.units, kind), [board, kind]);
  const shown = choices.offered.filter((u) => !category || u.category === category);
  const shownBlocked = choices.blocked.filter((u) => !category || u.category === category);
  const chosen = choices.offered.find((u) => String(u.id) === String(unitId)) || null;
  const plot = isPackage && chosen ? linkedPlot(chosen, plotQuery.data?.plots) : null;

  const estates = estatesQuery.data?.results || [];
  const estateListComplete = estatesQuery.isSuccess && estatesQuery.data.count === estatesQuery.data.results.length;
  const estateKnown = estateListComplete && estates.some((e) => String(e.id) === estateChoice);
  const valid = Boolean(estateKnown && boardReady && plotsReady && chosen && (!isPackage || plot));
  const planNumber = plot ? plot.plot_number : "";

  useEffect(() => {
    onSelectionChange(valid, planNumber);
  }, [valid, planNumber, onSelectionChange]);

  // A choice the live board no longer offers (sold since, or no longer linked) is dropped rather than kept.
  useEffect(() => {
    if (boardReady && unitId && !chosen) setUnitId("");
  }, [boardReady, unitId, chosen, setUnitId]);

  function changeEstate(event) {
    setEstateChoice(event.target.value);
    setUnitId("");
    setCategory("");
    onSelectionChange(false, "");
  }

  const unavailable = boardQuery.isError && boardQuery.error?.status === 404;
  const categories = (isPackage ? HOUSE_CATEGORIES : CATEGORIES)
    .filter((code) => [...choices.offered, ...choices.blocked].some((u) => u.category === code));

  let message = null;
  if (!estateChoice) {
    message = <p className="muted small">Choose an estate to see its units that can be sold.</p>;
  } else if (boardQuery.isPending) {
    message = <p className="muted small">Loading units…</p>;
  } else if (unavailable) {
    message = (
      <p className="banner banner-warn" role="status">
        Selling property units is unavailable. Property-unit inventory may be switched off for this system, or this
        server may not support it yet. Plot sales are not affected.
      </p>
    );
  } else if (boardQuery.isError) {
    message = (
      <p className="field-error" role="alert">
        {`Could not load this estate's units: ${boardQuery.error?.message || "unknown error"}`}{" "}
        <button type="button" className="btn btn-quiet" onClick={() => boardQuery.refetch()}>Retry</button>
      </p>
    );
  } else if (isPackage && plotQuery.isError) {
    message = (
      <p className="field-error" role="alert">
        {"Could not load this estate's plots, so a house's plot cannot be identified. "}
        <button type="button" className="btn btn-quiet" onClick={() => plotQuery.refetch()}>Retry</button>
      </p>
    );
  } else if (boardReady && board) {
    if (board.truncated) {
      message = (
        <p className="banner banner-warn" role="status">
          Only part of this estate&apos;s units are shown, so the list below may be incomplete.
        </p>
      );
    } else if (choices.offered.length === 0 && choices.blocked.length === 0) {
      message = (
        <p className="muted small">
          {board.units.length === 0
            ? "No units have been registered for this estate yet. "
            : isPackage
              ? "No available house is linked to a plot. Link a house to the plot it stands on first. "
              : "No unit is currently available to sell. "}
          <Link to={`/estates/${estateChoice}?view=units`}>Open this estate&apos;s units</Link>
        </p>
      );
    }
  }

  return (
    <>
      <label>
        Estate
        <select value={estateChoice} onChange={changeEstate} disabled={estatesQuery.isPending || estatesQuery.isError}>
          <option value="">Choose an estate…</option>
          {estates.map((estate) => <option key={estate.id} value={String(estate.id)}>{estate.name}</option>)}
        </select>
        {fieldError("estate")}
        {estatesQuery.isPending ? <span className="muted small">Loading estates…</span> : null}
        {estatesQuery.isError ? (
          <span className="field-error" role="alert">
            Could not load estates. <button type="button" className="btn btn-quiet" onClick={() => estatesQuery.refetch()}>Retry</button>
          </span>
        ) : null}
        {estatesQuery.isSuccess && !estateListComplete ? (
          <span className="field-error" role="alert">The estate list could not be loaded completely. Refresh before recording a sale.</span>
        ) : null}
      </label>

      {estateChoice && boardReady && board && !unavailable && (choices.offered.length > 0 || choices.blocked.length > 0) ? (
        <>
          {categories.length > 1 ? (
            <label>
              Category
              <select value={category} onChange={(e) => setCategory(e.target.value)}>
                <option value="">All categories</option>
                {categories.map((code) => <option key={code} value={code}>{categoryLabel(code)}</option>)}
              </select>
            </label>
          ) : null}
          <label className="wide">
            {isPackage ? "House to sell with its plot" : "Available unit"}
            <select value={unitId} onChange={(e) => setUnitId(e.target.value)} disabled={shown.length === 0}>
              <option value="">{isPackage ? "Choose a house…" : "Choose an available unit…"}</option>
              {shown.map((unit) => {
                const stands = isPackage ? linkedPlot(unit, plotQuery.data?.plots) : null;
                return (
                  <option key={unit.id} value={String(unit.id)}>
                    {`${unit.identifier} · ${describeUnit(unit)}${isPackage ? ` · ${stands ? `Plot ${stands.plot_number}` : "plot not identified"}` : ""}`}
                  </option>
                );
              })}
              {shownBlocked.map((unit) => (
                <option key={unit.id} value={String(unit.id)} disabled>
                  {`${unit.identifier} · ${describeUnit(unit)} (stands on a plot: sell it as a package)`}
                </option>
              ))}
            </select>
            {fieldError("unit")}
            {fieldError("sale_type")}
          </label>
          {choices.notOffered > 0 ? (
            <p className="muted small wide">{`${choices.notOffered} other unit${choices.notOffered === 1 ? " is" : "s are"} not offered: already sold${isPackage ? ", not a house, or not linked to a plot" : ""}.`}</p>
          ) : null}
        </>
      ) : null}
      {message ? <div className="wide">{message}</div> : null}

      {isPackage && chosen ? (
        <div className="banner wide" role="status">
          {plot ? (
            <>
              <strong>One package sale.</strong>{" "}
              {`House ${chosen.identifier} is sold together with Plot ${plot.plot_number}, the plot it stands on. This records a single sale covering both, and the price is for the whole package.`}
            </>
          ) : (
            <>{`The plot House ${chosen.identifier} stands on could not be identified, so it cannot be sold as a package yet. Reload and try again.`}</>
          )}
        </div>
      ) : null}
    </>
  );
}
