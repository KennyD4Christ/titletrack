import { describe, expect, it } from "vitest";
import { editorReducer, initialEditor } from "./regionEditor.js";

const step = (state, action, options) => editorReducer(state, action, options);
const region = { id: 9, plot: 4, plot_number: "A4", revision: 3, points: [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.5]] };

describe("selecting", () => {
  it("selects and clears while idle", () => {
    const selected = step(initialEditor, { type: "select", id: 9 });
    expect(selected.selectedId).toBe(9);
    expect(step(selected, { type: "select", id: null }).selectedId).toBeNull();
  });
  it("cannot change the selection in the middle of drawing or editing", () => {
    const drawing = step(initialEditor, { type: "start-draw", plotId: 4 });
    expect(step(drawing, { type: "select", id: 9 })).toBe(drawing);
    const editing = step(initialEditor, { type: "start-edit", region });
    expect(step(editing, { type: "select", id: 2 })).toBe(editing);
  });
});

describe("drawing a new outline", () => {
  const start = step(initialEditor, { type: "start-draw", plotId: 4 });
  it("starts empty, for one plot, with nothing selected", () => {
    expect(start).toMatchObject({ mode: "drawing", plotId: 4, points: [], selectedId: null });
  });
  it("adds corners in order and undoes the last one", () => {
    let state = step(start, { type: "add-point", point: [0.1, 0.1] });
    state = step(state, { type: "add-point", point: [0.5, 0.1] });
    state = step(state, { type: "add-point", point: [0.5, 0.5] });
    expect(state.points).toEqual([[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]]);
    state = step(state, { type: "undo-point" });
    expect(state.points).toEqual([[0.1, 0.1], [0.5, 0.1]]);
    expect(step(step(step(state, { type: "undo-point" }), { type: "undo-point" }), { type: "undo-point" }).points).toEqual([]);
  });
  it("stops adding at the maximum number of corners", () => {
    let state = start;
    for (let i = 0; i < 6; i += 1) state = step(state, { type: "add-point", point: [i / 10, 0.1] }, { maxVertices: 4 });
    expect(state.points).toHaveLength(4);
  });
  it("ignores corner actions when not drawing", () => {
    expect(step(initialEditor, { type: "add-point", point: [0.1, 0.1] })).toBe(initialEditor);
    expect(step(initialEditor, { type: "undo-point" })).toBe(initialEditor);
  });
  it("cancel abandons the drawing", () => {
    const state = step(step(start, { type: "add-point", point: [0.1, 0.1] }), { type: "cancel" });
    expect(state).toEqual(initialEditor);
  });
  it("starting a new drawing discards an old one", () => {
    const state = step(step(start, { type: "add-point", point: [0.1, 0.1] }), { type: "start-draw", plotId: 7 });
    expect(state).toMatchObject({ plotId: 7, points: [] });
  });
});

describe("editing an outline", () => {
  const start = step(initialEditor, { type: "start-edit", region });
  it("starts from a copy of the saved corners and remembers the revision it started from", () => {
    expect(start).toMatchObject({ mode: "editing", regionId: 9, revision: 3, plotId: 4, selectedId: 9, points: region.points });
    expect(start.points).not.toBe(region.points);
    expect(start.points[0]).not.toBe(region.points[0]);
  });
  it("moves a corner, keeping it on the plan, and marks it active", () => {
    const state = step(start, { type: "move-vertex", index: 2, point: [0.7, 1.4] });
    expect(state.points[2]).toEqual([0.7, 1]);
    expect(state.activeVertex).toBe(2);
    expect(region.points[2]).toEqual([0.5, 0.5]);                       // the saved outline is untouched
  });
  it("adds a corner after a given one and makes it the active one", () => {
    const state = step(start, { type: "insert-vertex", index: 0 });
    expect(state.points).toHaveLength(5);
    expect(state.points[1]).toEqual([0.3, 0.1]);
    expect(state.activeVertex).toBe(1);
  });
  it("will not add beyond the maximum", () => {
    expect(step(start, { type: "insert-vertex", index: 0 }, { maxVertices: 4 })).toBe(start);
  });
  it("removes a corner, but not below three", () => {
    const four = step(start, { type: "remove-vertex", index: 1 });
    expect(four.points).toHaveLength(3);
    expect(step(four, { type: "remove-vertex", index: 0 })).toBe(four);
  });
  it("cancel goes back to the saved outline, still selected", () => {
    const edited = step(start, { type: "move-vertex", index: 0, point: [0.2, 0.2] });
    expect(step(edited, { type: "cancel" })).toEqual({ ...initialEditor, selectedId: 9 });
  });
  it("ignores corner actions when not editing", () => {
    expect(step(initialEditor, { type: "move-vertex", index: 0, point: [0.1, 0.1] })).toBe(initialEditor);
    expect(step(initialEditor, { type: "insert-vertex", index: 0 })).toBe(initialEditor);
    expect(step(initialEditor, { type: "remove-vertex", index: 0 })).toBe(initialEditor);
    expect(step(initialEditor, { type: "active-vertex", index: 1 })).toBe(initialEditor);
  });
});

it("reset returns to nothing in progress, and unknown actions change nothing", () => {
  const state = step(initialEditor, { type: "start-edit", region });
  expect(step(state, { type: "reset" })).toEqual(initialEditor);
  expect(step(state, { type: "whatever" })).toBe(state);
});
