import { useCallback, useRef, useState } from "react";
import { createRegion, editRegion, reassignRegion, removeRegion } from "../../api/sitePlans.js";
import { describeRegionError } from "../../utils/region.js";

/** The four outline requests, with one rule applied to all: at most one in flight (a second press while one is
 *  running does nothing), the outlines and plans are reloaded after a success AND after any failure that leaves the
 *  outcome unknown or the screen out of date, and a failure is put into words.
 *
 *  Each call resolves to {ok: true, result} or {ok: false, keepEditing}: `keepEditing` is true when the person can fix
 *  their input and try again (the server said 400 or 403), false when what they were working from is out of date
 *  (someone else changed it, it is gone, or the outcome is unknown), so the screen should drop the draft. */
export default function useRegionActions({ plan, onChanged }) {
  const running = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = useCallback(async (call) => {
    if (running.current) return { ok: false, keepEditing: true };
    running.current = true;
    setBusy(true);
    setError("");
    try {
      const result = await call();
      await onChanged();
      return { ok: true, result };
    } catch (failure) {
      const described = describeRegionError(failure);
      setError(described.message);
      if (described.refresh) await onChanged();
      return { ok: false, keepEditing: failure?.status === 400 || failure?.status === 403 };
    } finally {
      running.current = false;
      setBusy(false);
    }
  }, [onChanged]);

  return {
    busy,
    error,
    clearError: () => setError(""),
    create: (plotId, points) => run(() => createRegion(plan.id, { plot: plotId, points })),
    edit: (region, points, expectedRevision) => run(() => editRegion(plan.id, region.id, { points, expectedRevision })),
    remove: (region) => run(() => removeRegion(plan.id, region.id, region.revision)),
    reassign: (region, plotId) => run(() => reassignRegion(plan.id, region.id, { plot: plotId, expectedRevision: region.revision })),
  };
}
