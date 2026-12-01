import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { ApiError } from "../../api/client.js";
import { createRegion, editRegion, reassignRegion, removeRegion } from "../../api/sitePlans.js";
import useRegionActions from "./useRegionActions.js";

vi.mock("../../api/sitePlans.js", () => ({
  createRegion: vi.fn(), editRegion: vi.fn(), removeRegion: vi.fn(), reassignRegion: vi.fn(),
}));

const PLAN = { id: 102 };
const REGION = { id: 501, revision: 3 };
let onChanged;
const setup = () => renderHook(() => useRegionActions({ plan: PLAN, onChanged }));

beforeEach(() => {
  vi.clearAllMocks();
  onChanged = vi.fn().mockResolvedValue();
});

describe("the four requests", () => {
  it("send what the API expects, with the revision the person read", async () => {
    createRegion.mockResolvedValue({ id: 1 });
    editRegion.mockResolvedValue({ id: 1 });
    removeRegion.mockResolvedValue({});
    reassignRegion.mockResolvedValue({ id: 2 });
    const { result } = setup();
    await act(() => result.current.create(11, [[0.1, 0.1]]));
    await act(() => result.current.edit(REGION, [[0.2, 0.2]], 2));                 // the revision the EDIT started from
    await act(() => result.current.remove(REGION));
    await act(() => result.current.reassign(REGION, 12));
    expect(createRegion).toHaveBeenCalledWith(102, { plot: 11, points: [[0.1, 0.1]] });
    expect(editRegion).toHaveBeenCalledWith(102, 501, { points: [[0.2, 0.2]], expectedRevision: 2 });
    expect(removeRegion).toHaveBeenCalledWith(102, 501, 3);
    expect(reassignRegion).toHaveBeenCalledWith(102, 501, { plot: 12, expectedRevision: 3 });
  });

  it("report success with the result, and reload the outlines and plans afterwards", async () => {
    createRegion.mockResolvedValue({ id: 77 });
    const { result } = setup();
    let outcome;
    await act(async () => { outcome = await result.current.create(11, []); });
    expect(outcome).toEqual({ ok: true, result: { id: 77 } });
    expect(onChanged).toHaveBeenCalledTimes(1);
    expect(result.current.error).toBe("");
    expect(result.current.busy).toBe(false);
  });
});

describe("failures", () => {
  const fail = async (status, data) => {
    editRegion.mockRejectedValue(new ApiError(status, data));
    const { result } = setup();
    let outcome;
    await act(async () => { outcome = await result.current.edit(REGION, [], 1); });
    return { outcome, result };
  };

  it("a refusal the person can fix (400, 403) keeps the draft and reloads nothing", async () => {
    for (const status of [400, 403]) {
      onChanged.mockClear();
      const { outcome, result } = await fail(status, { detail: "The outline is too small. Zoom in and draw it larger." });
      expect(outcome).toEqual({ ok: false, keepEditing: true });
      expect(onChanged).not.toHaveBeenCalled();
      expect(result.current.error).toBeTruthy();
    }
  });

  it("out of date or unknown (409, 404, a timeout, no connection) drops the draft and reloads", async () => {
    for (const [status, data] of [[409, { detail: "This outline was changed by someone else." }], [404, {}], [504, "<html>"], [500, null], [0, null]]) {
      onChanged.mockClear();
      const { outcome } = await fail(status, data);
      expect(outcome, status).toEqual({ ok: false, keepEditing: false });
      expect(onChanged, status).toHaveBeenCalledTimes(1);
    }
  });

  it("puts the failure in words, and clearError clears it", async () => {
    const { result } = await fail(409, { detail: "This outline was changed by someone else after you opened it." });
    expect(result.current.error).toBe("This outline was changed by someone else after you opened it.");
    act(() => result.current.clearError());
    expect(result.current.error).toBe("");
  });

  it("a new request clears the last failure", async () => {
    editRegion.mockRejectedValueOnce(new ApiError(400, { detail: "bad" })).mockResolvedValue({ id: 1 });
    const { result } = setup();
    await act(() => result.current.edit(REGION, [], 1));
    expect(result.current.error).toBe("bad");
    await act(() => result.current.edit(REGION, [], 1));
    expect(result.current.error).toBe("");
  });
});

describe("one request at a time", () => {
  it("a second request while one is running does nothing, and the first still completes normally", async () => {
    let finish;
    createRegion.mockImplementation(() => new Promise((resolve) => { finish = resolve; }));
    const { result } = setup();
    let first;
    let second;
    await act(async () => {
      first = result.current.create(11, []);
      second = await result.current.create(12, []);                       // pressed again while the first is in flight
    });
    expect(second).toEqual({ ok: false, keepEditing: true });
    expect(createRegion).toHaveBeenCalledTimes(1);
    expect(result.current.busy).toBe(true);
    await act(async () => { finish({ id: 5 }); await first; });
    expect(await first).toEqual({ ok: true, result: { id: 5 } });
    expect(result.current.busy).toBe(false);
  });

  it("is free again after a failure", async () => {
    createRegion.mockRejectedValueOnce(new ApiError(500, null)).mockResolvedValue({ id: 1 });
    const { result } = setup();
    await act(() => result.current.create(11, []));
    let outcome;
    await act(async () => { outcome = await result.current.create(11, []); });
    expect(outcome.ok).toBe(true);
  });
});
