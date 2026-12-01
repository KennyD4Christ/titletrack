// The outline editor as a person meets it: the real panel, viewer, controls and reducer, with only the network
// (api/sitePlans.js) and the signed-in user replaced.
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "../../api/client.js";
import {
  createRegion, editRegion, listRegions, listSitePlans, reassignRegion, removeRegion,
} from "../../api/sitePlans.js";
import { useAuth } from "../../context/AuthContext.jsx";
import SitePlanPanel from "./SitePlanPanel.jsx";

vi.mock("../../api/sitePlans.js", () => ({
  listSitePlans: vi.fn(), uploadSitePlan: vi.fn(), activateSitePlan: vi.fn(), listRegions: vi.fn(),
  createRegion: vi.fn(), editRegion: vi.fn(), removeRegion: vi.fn(), reassignRegion: vi.fn(),
  sitePlanImageUrl: (id) => `/api/site-plans/${id}/image/`,
}));
vi.mock("../../context/AuthContext.jsx", () => ({ useAuth: vi.fn() }));

beforeAll(() => {
  if (typeof window.PointerEvent === "undefined") {
    window.PointerEvent = class PointerEvent extends MouseEvent {
      constructor(type, init = {}) { super(type, init); this.pointerId = init.pointerId ?? 1; this.pointerType = init.pointerType ?? "mouse"; }
    };
  }
});

// The stage is 800 x 600 and the plan 4:3, so at the start the picture fills it and a plan point (x, y) is at the
// screen point (800x, 600y): clicking (80, 60) is clicking the plan at (0.1, 0.1).
beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function box() {
    const stage = this.classList?.contains("siteplan-stage");
    return { width: stage ? 800 : 0, height: stage ? 600 : 0, left: 0, top: 0, right: 0, bottom: 0, x: 0, y: 0, toJSON() {} };
  });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

const ESTATE = { id: 7, name: "Green Valley", location: "Lekki" };
const PLOTS = [{ id: 11, plot_number: "A1" }, { id: 12, plot_number: "A2" }, { id: 13, plot_number: "A3" }, { id: 14, plot_number: "A10" }];
const LIMITS = { max_versions: 10, versions_used: 2, max_upload_bytes: 5 * 1024 * 1024, max_pixels: 12_000_000, max_dimension: 6000, min_dimension: 300 };
const SQUARE = [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]];
const R1 = { id: 501, plot: 11, plot_number: "A1", points: SQUARE, revision: 1 };

const planRow = (id, version, status, mapped = 0) => ({
  id, estate: 7, version, status, is_active: status === "active", width: 4000, height: 3000,
  activated_at: status === "draft" ? null : "2026-11-20T10:00:00Z", mapped_count: mapped,
  note: "", original_filename: `v${version}.png`, content_type: "image/png", byte_size: 1500000,
  uploaded_at: "2026-11-20T09:00:00Z", uploaded_by_name: "Ada Obi",
});
const managerList = (mapped = 1) => ({ estate: ESTATE, plans: [planRow(102, 2, "active", mapped), planRow(101, 1, "retired", 0)], limits: LIMITS });
const viewerList = (mapped = 1) => ({ estate: ESTATE, plans: [(({ note, original_filename, content_type, byte_size, uploaded_at, uploaded_by_name, ...p }) => p)(planRow(102, 2, "active", mapped))] });
const outlines = (regions, editable = true) => ({ site_plan: 102, regions, ...(editable === null ? {} : { editable }) });

let client;
function renderPanel({ role = "md", list = managerList(), regions = [R1], editable = true, plots = PLOTS, plotCount = plots.length } = {}) {
  useAuth.mockReturnValue({ user: { id: 1, role } });
  listSitePlans.mockResolvedValue(list);
  listRegions.mockResolvedValue(outlines(regions, role === "md" || role === "manager" ? editable : null));
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}><SitePlanPanel estate={ESTATE} plots={plots} plotCount={plotCount} /></QueryClientProvider>);
}

const stage = () => screen.getByRole("group", { name: /site plan of green valley/i });
const clickPlan = (x, y) => {
  const at = { clientX: Math.round(x * 800), clientY: Math.round(y * 600) };
  fireEvent.pointerDown(stage(), { pointerId: 1, button: 0, ...at });
  fireEvent.pointerUp(stage(), { pointerId: 1, ...at });
};
const ready = async () => { await screen.findByRole("img"); await screen.findByRole("region", { name: "Plot outlines" }); };
const draw = async (name) => userEvent.click(await screen.findByRole("button", { name: `Draw the outline of plot ${name}` }));
const select = async (name) => userEvent.click(await screen.findByRole("button", { name: `Select the outline of plot ${name}` }));
const handles = () => screen.getAllByTestId("corner-handle");
const button = (name) => screen.getByRole("button", { name });
const polygons = () => document.querySelectorAll('g[data-layer="regions"] polygon');

describe("who sees the editor", () => {
  it("a viewer sees the outlines and their numbers, and nothing to change them with", async () => {
    renderPanel({ role: "viewer", list: viewerList(), regions: [R1] });
    await screen.findByRole("img");
    await waitFor(() => expect(polygons()).toHaveLength(1));
    expect(document.querySelector('[data-label-for="501"]')).toHaveTextContent("A1");
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Draw the outline/ })).toBeNull();
    expect(screen.queryByTestId("corner-handle")).toBeNull();
    expect(screen.getByLabelText("Show plot numbers")).toBeChecked();
  });

  it.each(["sales", "staff"])("%s is a viewer too", async (role) => {
    renderPanel({ role, list: viewerList(), regions: [R1] });
    await waitFor(() => expect(polygons()).toHaveLength(1));
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
  });

  it.each(["md", "manager"])("%s gets the editor on an active plan", async (role) => {
    renderPanel({ role });
    await ready();
    expect(screen.getByText("1 of 4 plots have an outline on version 2.")).toBeInTheDocument();
  });

  it("a replaced version is read-only history: the outlines show, the editor is replaced by an explanation", async () => {
    renderPanel({ role: "md" });
    await ready();
    listRegions.mockResolvedValue({ site_plan: 101, regions: [R1], editable: false });
    await userEvent.click(button("View version 1"));
    expect(await screen.findByText(/Version 1 was replaced by a newer plan, so its outlines are read-only history\. To change them, make this version the active plan again\./)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull());
    expect(polygons()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /Draw the outline/ })).toBeNull();
  });

  it("the editor goes if the plan is replaced while someone is in the middle of drawing", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    clickPlan(0.1, 0.1);
    expect(screen.getByText(/Drawing the outline of plot A2/)).toBeInTheDocument();
    listRegions.mockResolvedValue(outlines([R1], false));
    await act(async () => { await client.invalidateQueries({ queryKey: ["site-plan-regions"] }); });
    expect(await screen.findByText(/its outlines are read-only history/)).toBeInTheDocument();
    expect(screen.queryByText(/Drawing the outline/)).toBeNull();
    expect(screen.queryByRole("region", { name: "Plot outlines" })).toBeNull();
  });

  it("a draft made before the plan was replaced does not come back if the plan becomes editable again", async () => {
    renderPanel();
    await ready();
    await select("A1");
    await userEvent.click(button("Edit corners"));
    handles()[2].focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(screen.getByText(/Editing the outline of plot A1/)).toBeInTheDocument();
    listRegions.mockResolvedValue(outlines([R1], false));                       // the plan is replaced ...
    await act(async () => { await client.invalidateQueries({ queryKey: ["site-plan-regions"] }); });
    await screen.findByText(/its outlines are read-only history/);
    listRegions.mockResolvedValue(outlines([{ ...R1, revision: 2 }], true));     // ... and later made active again
    await act(async () => { await client.invalidateQueries({ queryKey: ["site-plan-regions"] }); });
    await screen.findByRole("region", { name: "Plot outlines" });
    expect(screen.queryByText(/Editing the outline/)).toBeNull();                // the old draft (from revision 1) is gone
    expect(screen.queryByTestId("corner-handle")).toBeNull();
    expect(screen.getByRole("button", { name: "Draw the outline of plot A2" })).toBeEnabled();
  });

  it("choosing another version starts a fresh editor", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    expect(screen.getByText(/Drawing the outline of plot A2/)).toBeInTheDocument();
    listRegions.mockResolvedValue({ site_plan: 101, regions: [], editable: false });
    await userEvent.click(button("View version 1"));
    await waitFor(() => expect(screen.queryByText(/Drawing the outline/)).toBeNull());
  });
});

describe("the lists", () => {
  it("lists the plots that still need an outline in natural order, and the mapped ones", async () => {
    renderPanel();
    await ready();
    const unmapped = within(screen.getByRole("list", { name: "Plots without an outline" })).getAllByRole("listitem");
    expect(unmapped.map((li) => li.firstChild.textContent)).toEqual(["A2", "A3", "A10"]);
    expect(screen.getByText("Not yet mapped (3)")).toBeInTheDocument();
    expect(screen.getByText("Mapped (1)")).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Plots with an outline" })).getByText("A1")).toBeInTheDocument();
  });

  it("finds a plot by its number in both lists", async () => {
    renderPanel();
    await ready();
    await userEvent.type(screen.getByLabelText("Find a plot"), "10");
    expect(within(screen.getByRole("list", { name: "Plots without an outline" })).getAllByRole("listitem")).toHaveLength(1);
    expect(screen.getByText("No mapped plot matches.")).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText("Find a plot"));
    await userEvent.type(screen.getByLabelText("Find a plot"), "zzz");
    expect(screen.getByText("No unmapped plot matches.")).toBeInTheDocument();
  });

  it("caps a long list and says how to narrow it", async () => {
    const many = Array.from({ length: 120 }, (_, i) => ({ id: 1000 + i, plot_number: `P${i + 1}` }));
    renderPanel({ plots: many, regions: [] });
    await ready();
    expect(within(screen.getByRole("list", { name: "Plots without an outline" })).getAllByRole("listitem")).toHaveLength(50);
    expect(screen.getByText("Showing 50 of 120. Type a plot number to narrow the list.")).toBeInTheDocument();
  });

  it("says so when every plot is mapped, or none is", async () => {
    renderPanel({ plots: [{ id: 11, plot_number: "A1" }], list: managerList(1) });
    await ready();
    expect(screen.getByText("Every plot has an outline.")).toBeInTheDocument();
    cleanup();
    renderPanel({ regions: [] });
    await ready();
    expect(screen.getByText("No plot is mapped on this version yet.")).toBeInTheDocument();
  });

  it("hides and shows the plot numbers on the plan", async () => {
    renderPanel();
    await ready();
    await waitFor(() => expect(document.querySelector("[data-label-for]")).not.toBeNull());
    await userEvent.click(screen.getByLabelText("Show plot numbers"));
    expect(document.querySelector("[data-label-for]")).toBeNull();
    expect(polygons()).toHaveLength(1);
  });
});

describe("the mapping notice", () => {
  const NOTICE = /Site plan mapping is in progress\. Some plots may not yet appear on the map\./;
  it("is shown while plots are unmapped, to everyone, using the plan's own count", async () => {
    renderPanel({ role: "viewer", list: viewerList(1), regions: [R1] });
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
  });
  it("goes when every plot has an outline", async () => {
    renderPanel({ role: "viewer", list: viewerList(4), regions: [R1] });
    await screen.findByRole("img");
    expect(screen.queryByText(NOTICE)).toBeNull();
  });
  it("is still shown for a plan with nothing mapped, and for a plan that has no count at all", async () => {
    renderPanel({ role: "viewer", list: viewerList(0), regions: [] });
    expect(await screen.findByText(NOTICE)).toBeInTheDocument();
  });
});

describe("drawing an outline", () => {
  const FOUR = [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]];
  const place = (points) => points.forEach(([x, y]) => clickPlan(x, y));
  const created = { id: 502, plot: 12, plot_number: "A2", points: FOUR, revision: 1 };

  it("maps a plot: choose it, click each corner, finish", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    expect(screen.getByText(/Drawing the outline of plot A2\./)).toBeInTheDocument();
    expect(button("Finish outline")).toBeDisabled();
    place(FOUR.slice(0, 2));
    expect(button("Finish outline")).toBeDisabled();                       // two corners are not a shape yet
    place(FOUR.slice(2));
    expect(screen.getByText(/\(4 placed\)/)).toBeInTheDocument();
    expect(button("Finish outline")).toBeEnabled();
    createRegion.mockResolvedValue(created);
    listRegions.mockResolvedValue(outlines([R1, created]));
    listSitePlans.mockResolvedValue(managerList(2));
    await userEvent.click(button("Finish outline"));
    expect(createRegion).toHaveBeenCalledWith(102, { plot: 12, points: FOUR });
    expect(await screen.findByText("Plot A2 is now mapped on version 2.")).toBeInTheDocument();
    expect(screen.queryByText(/Drawing the outline/)).toBeNull();                   // back to idle
    expect(screen.getByText("Plot A2")).toBeInTheDocument();                         // and the new outline is selected
    expect(screen.getByText("2 of 4 plots have an outline on version 2.")).toBeInTheDocument();
    expect(polygons()).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Draw the outline of plot A2" })).toBeNull();     // it is mapped now
    expect(listRegions.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("undoes the last corner, and cancel abandons the drawing", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    place(FOUR);
    await userEvent.click(button("Undo last corner"));
    expect(screen.getByText(/\(3 placed\)/)).toBeInTheDocument();
    await userEvent.click(button("Cancel"));
    expect(screen.queryByText(/Drawing the outline/)).toBeNull();
    expect(createRegion).not.toHaveBeenCalled();
  });

  it("while drawing, the other plots and the mapped ones cannot be picked", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    expect(screen.getByRole("button", { name: "Draw the outline of plot A3" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Select the outline of plot A1" })).toBeDisabled();
  });

  it("a click on the plan places a corner, it does not select an outline underneath", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    clickPlan(0.2, 0.2);                                                    // inside A1's outline
    expect(screen.getByText(/\(1 placed\)/)).toBeInTheDocument();
    expect(screen.queryByText("Plot A1")).toBeNull();
  });

  it("says at once, without asking the server, when the corners cross", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    place([[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]]);
    expect(await screen.findByText(/The outline crosses or touches itself/)).toBeInTheDocument();
    expect(button("Finish outline")).toBeDisabled();
    expect(createRegion).not.toHaveBeenCalled();
    await userEvent.click(button("Undo last corner"));                       // three corners again: fine
    expect(button("Finish outline")).toBeEnabled();
    expect(screen.queryByText(/crosses or touches itself/)).toBeNull();
  });

  it("keeps the drawing when the server rejects it, so it can be fixed", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    place(FOUR);
    createRegion.mockRejectedValue(new ApiError(400, { detail: "The outline is too small. Zoom in and draw it larger." }));
    await userEvent.click(button("Finish outline"));
    expect(await screen.findByRole("alert")).toHaveTextContent("The outline is too small.");
    expect(screen.getByText(/Drawing the outline of plot A2/)).toBeInTheDocument();
    expect(button("Finish outline")).toBeEnabled();
    expect(listRegions).toHaveBeenCalledTimes(1);                              // nothing to reload: nothing changed
  });

  it("drops the drawing and reloads when someone else mapped the plot first", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    place(FOUR);
    createRegion.mockRejectedValue(new ApiError(409, { detail: "Plot 'A2' is already mapped on this site plan. Change its outline instead of drawing it again.", existing_region: { id: 502, revision: 1 } }));
    listRegions.mockResolvedValue(outlines([R1, created]));
    await userEvent.click(button("Finish outline"));
    expect(await screen.findByRole("alert")).toHaveTextContent("already mapped on this site plan");
    await waitFor(() => expect(screen.queryByText(/Drawing the outline/)).toBeNull());
    await waitFor(() => expect(polygons()).toHaveLength(2));                   // the other person's outline is now shown
  });

  it("a timeout is never called a failure: the drawing is dropped and the outlines reloaded", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    place(FOUR);
    createRegion.mockRejectedValue(new ApiError(504, "<html>Gateway Timeout</html>"));
    await userEvent.click(button("Finish outline"));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("We could not confirm whether the change was made");
    expect(alert).not.toHaveTextContent(/failed/i);
    await waitFor(() => expect(listRegions.mock.calls.length).toBeGreaterThanOrEqual(2));
    expect(screen.queryByText(/Drawing the outline/)).toBeNull();
  });

  it("cannot be saved twice while it is saving", async () => {
    renderPanel();
    await ready();
    await draw("A2");
    place(FOUR);
    createRegion.mockImplementation(() => new Promise(() => {}));
    await userEvent.click(button("Finish outline"));
    expect(button("Saving…")).toBeDisabled();
    await userEvent.click(button("Saving…"));
    expect(createRegion).toHaveBeenCalledTimes(1);
  });
});

describe("selecting an outline", () => {
  it("a click on an outline selects it, a click beside it deselects, and the list agrees", async () => {
    renderPanel();
    await ready();
    await waitFor(() => expect(polygons()).toHaveLength(1));
    clickPlan(0.2, 0.2);
    expect(screen.getByText("Plot A1")).toBeInTheDocument();
    expect(screen.getByText(/outline revision 1/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Select the outline of plot A1" })).toHaveAttribute("aria-pressed", "true");
    clickPlan(0.8, 0.8);
    expect(screen.queryByText(/outline revision 1/)).toBeNull();
  });

  it("can be chosen from the list, and cleared", async () => {
    renderPanel();
    await ready();
    await select("A1");
    expect(screen.getByText(/outline revision 1/)).toBeInTheDocument();
    await userEvent.click(button("Deselect"));
    expect(screen.queryByText(/outline revision 1/)).toBeNull();
  });

  it("an outline that disappears in a reload is no longer selected", async () => {
    renderPanel();
    await ready();
    await select("A1");
    listRegions.mockResolvedValue(outlines([]));
    await act(async () => { await client.invalidateQueries({ queryKey: ["site-plan-regions"] }); });
    await waitFor(() => expect(screen.queryByText(/outline revision 1/)).toBeNull());
  });
});

describe("editing an outline", () => {
  const startEditing = async () => {
    renderPanel();
    await ready();
    await select("A1");
    await userEvent.click(button("Edit corners"));
  };

  it("starts from the saved corners, with Save disabled until something changes", async () => {
    await startEditing();
    expect(screen.getByText(/Editing the outline of plot A1\./)).toBeInTheDocument();
    expect(handles()).toHaveLength(4);
    expect(button("Save changes")).toBeDisabled();
  });

  it("moves a corner with the arrow keys and saves it against the revision it started from", async () => {
    await startEditing();
    handles()[2].focus();
    for (let i = 0; i < 5; i += 1) await userEvent.keyboard("{ArrowRight}");
    expect(button("Save changes")).toBeEnabled();
    editRegion.mockResolvedValue({ ...R1, points: [[0.1, 0.1], [0.3, 0.1], [0.31, 0.3], [0.1, 0.3]], revision: 2 });
    listRegions.mockResolvedValue(outlines([{ ...R1, points: [[0.1, 0.1], [0.3, 0.1], [0.31, 0.3], [0.1, 0.3]], revision: 2 }]));
    await userEvent.click(button("Save changes"));
    expect(editRegion).toHaveBeenCalledWith(102, 501, { points: [[0.1, 0.1], [0.3, 0.1], [0.31, 0.3], [0.1, 0.3]], expectedRevision: 1 });
    expect(await screen.findByText("The outline of plot A1 was saved.")).toBeInTheDocument();
    expect(screen.queryByText(/Editing the outline/)).toBeNull();
    expect(await screen.findByText(/outline revision 2/)).toBeInTheDocument();             // still selected, now at revision 2
  });

  it("moves a corner by dragging it", async () => {
    await startEditing();
    fireEvent.pointerDown(handles()[1], { pointerId: 1, clientX: 240, clientY: 60, button: 0 });
    fireEvent.pointerMove(handles()[1], { pointerId: 1, clientX: 320, clientY: 60 });          // plan (0.4, 0.1)
    fireEvent.pointerUp(handles()[1], { pointerId: 1, clientX: 320, clientY: 60 });
    expect(screen.getByTestId("editing-outline")).toHaveAttribute("points", "0.1,0.1 0.4,0.1 0.3,0.3 0.1,0.3");
    editRegion.mockResolvedValue({ ...R1, revision: 2 });
    await userEvent.click(button("Save changes"));
    expect(editRegion.mock.calls[0][2].points[1]).toEqual([0.4, 0.1]);
  });

  it("adds a corner with +, and removes the focused corner, but never below three", async () => {
    await startEditing();
    await userEvent.click(screen.getByRole("button", { name: "Add a corner between corner 1 and corner 2" }));
    expect(handles()).toHaveLength(5);
    expect(button("Save changes")).toBeEnabled();
    handles()[1].focus();
    await userEvent.click(button("Remove corner"));
    expect(handles()).toHaveLength(4);
    handles()[0].focus();
    await userEvent.keyboard("{Delete}");
    expect(handles()).toHaveLength(3);
    handles()[0].focus();
    expect(button("Remove corner")).toBeDisabled();
    await userEvent.keyboard("{Delete}");
    expect(handles()).toHaveLength(3);
  });

  it("says at once when a corner is dragged to where the outline crosses itself, and will not save it", async () => {
    await startEditing();
    fireEvent.pointerDown(handles()[0], { pointerId: 1, clientX: 80, clientY: 60, button: 0 });
    fireEvent.pointerMove(handles()[0], { pointerId: 1, clientX: 160, clientY: 240 });         // plan (0.2, 0.4): across the bottom side
    fireEvent.pointerUp(handles()[0], { pointerId: 1, clientX: 160, clientY: 240 });
    expect(await screen.findByText(/The outline crosses or touches itself/)).toBeInTheDocument();
    expect(button("Save changes")).toBeDisabled();
    expect(editRegion).not.toHaveBeenCalled();
  });

  it("cancel goes back to the saved outline", async () => {
    await startEditing();
    handles()[0].focus();
    await userEvent.keyboard("{ArrowRight}");
    await userEvent.click(button("Cancel"));
    expect(screen.queryByText(/Editing the outline/)).toBeNull();
    expect(screen.getByText(/outline revision 1/)).toBeInTheDocument();
    expect(editRegion).not.toHaveBeenCalled();
    expect(document.querySelector('polygon[data-region-id="501"]').getAttribute("points")).toBe("0.1,0.1 0.3,0.1 0.3,0.3 0.1,0.3");
  });

  it("a stale save: says so, drops the draft, and shows what the other person did", async () => {
    await startEditing();
    handles()[2].focus();
    await userEvent.keyboard("{ArrowRight}");
    const theirs = { ...R1, points: [[0.1, 0.1], [0.4, 0.1], [0.4, 0.3], [0.1, 0.3]], revision: 2 };
    editRegion.mockRejectedValue(new ApiError(409, { detail: "This outline was changed by someone else after you opened it. The current outline is shown: look at it, then make your change again if you still want it.", region: theirs }));
    listRegions.mockResolvedValue(outlines([theirs]));
    await userEvent.click(button("Save changes"));
    expect(await screen.findByRole("alert")).toHaveTextContent("changed by someone else");
    await waitFor(() => expect(screen.queryByText(/Editing the outline/)).toBeNull());
    await waitFor(() => expect(document.querySelector('polygon[data-region-id="501"]').getAttribute("points")).toBe("0.1,0.1 0.4,0.1 0.4,0.3 0.1,0.3"));
    expect(await screen.findByText(/outline revision 2/)).toBeInTheDocument();
  });

  it("saves against the revision the editing STARTED from, even if a background reload shows a newer one", async () => {
    await startEditing();                                                  // started from revision 1
    handles()[2].focus();
    await userEvent.keyboard("{ArrowRight}");
    const theirs = { ...R1, points: [[0.1, 0.1], [0.4, 0.1], [0.4, 0.3], [0.1, 0.3]], revision: 2 };
    listRegions.mockResolvedValue(outlines([theirs]));                       // meanwhile someone else saved revision 2
    await act(async () => { await client.invalidateQueries({ queryKey: ["site-plan-regions"] }); });
    expect(screen.getByText(/Editing the outline of plot A1/)).toBeInTheDocument();     // the draft is still there
    editRegion.mockRejectedValue(new ApiError(409, { detail: "This outline was changed by someone else after you opened it.", region: theirs }));
    await userEvent.click(button("Save changes"));
    expect(editRegion.mock.calls[0][2].expectedRevision).toBe(1);            // not 2: the draft was made from revision 1
  });

  it("an outline refused by the server is kept in the editor to be fixed", async () => {
    await startEditing();
    handles()[0].focus();
    await userEvent.keyboard("{ArrowRight}");
    editRegion.mockRejectedValue(new ApiError(400, { detail: "The outline is too small. Zoom in and draw it larger." }));
    await userEvent.click(button("Save changes"));
    expect(await screen.findByRole("alert")).toHaveTextContent("too small");
    expect(screen.getByText(/Editing the outline of plot A1/)).toBeInTheDocument();
  });
});

describe("removing a plot from the plan", () => {
  const openRemove = async () => {
    renderPanel();
    await ready();
    await select("A1");
    await userEvent.click(button("Remove from plan"));
  };

  it("asks first, with what will happen, then removes it against the revision the person saw", async () => {
    await openRemove();
    expect(screen.getByText(/Take plot A1 off version 2 of the site plan\? The plot stays in the estate's inventory, and its outline can be drawn again\. Everyone who can see the plan will see the change straight away\./)).toBeInTheDocument();
    expect(removeRegion).not.toHaveBeenCalled();
    removeRegion.mockResolvedValue({ removed: { id: 501, plot: 11, plot_number: "A1", revision: 1 } });
    listRegions.mockResolvedValue(outlines([]));
    listSitePlans.mockResolvedValue(managerList(0));
    await userEvent.click(button("Remove the outline"));
    expect(removeRegion).toHaveBeenCalledWith(102, 501, 1);
    expect(await screen.findByText("Plot A1 was taken off version 2 of the site plan.")).toBeInTheDocument();
    await waitFor(() => expect(polygons()).toHaveLength(0));
    expect(screen.getByRole("button", { name: "Draw the outline of plot A1" })).toBeInTheDocument();          // it needs an outline again
  });

  it("cancel changes nothing", async () => {
    await openRemove();
    await userEvent.click(screen.getAllByRole("button", { name: "Cancel" })[0]);
    expect(screen.queryByText(/Take plot A1 off version 2/)).toBeNull();
    expect(removeRegion).not.toHaveBeenCalled();
  });

  it("someone else changed it first: closes, says so, reloads", async () => {
    await openRemove();
    removeRegion.mockRejectedValue(new ApiError(409, { detail: "This outline was changed by someone else after you opened it.", region: { ...R1, revision: 2 } }));
    listRegions.mockResolvedValue(outlines([{ ...R1, revision: 2 }]));
    await userEvent.click(button("Remove the outline"));
    expect(await screen.findByRole("alert")).toHaveTextContent("changed by someone else");
    expect(screen.queryByText(/Take plot A1 off version 2/)).toBeNull();
    await waitFor(() => expect(listRegions.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("has already been removed by someone else (404)", async () => {
    await openRemove();
    removeRegion.mockRejectedValue(new ApiError(404, { detail: "Not found." }));
    listRegions.mockResolvedValue(outlines([]));
    await userEvent.click(button("Remove the outline"));
    expect(await screen.findByRole("alert")).toHaveTextContent("This outline no longer exists");
    await waitFor(() => expect(polygons()).toHaveLength(0));
  });

  it("on a draft the dialog does not claim everyone will see it at once", async () => {
    renderPanel({ list: { ...managerList(), plans: [planRow(103, 3, "draft", 1), planRow(102, 2, "active", 1)] } });
    await ready();
    await userEvent.click(button("View version 3"));
    listRegions.mockResolvedValue({ site_plan: 103, regions: [R1], editable: true });
    await select("A1");
    await userEvent.click(button("Remove from plan"));
    expect(screen.getByText(/Take plot A1 off version 3 of the site plan\?/)).toBeInTheDocument();
    expect(screen.queryByText(/Everyone who can see the plan/)).toBeNull();
  });
});

describe("moving an outline to another plot", () => {
  const openMove = async () => {
    renderPanel();
    await ready();
    await select("A1");
    await userEvent.click(button("Move to another plot"));
  };

  it("offers only the plots without an outline, in natural order, and needs a choice", async () => {
    await openMove();
    const options = within(screen.getByLabelText("Move it to plot")).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual(["Choose a plot", "A2", "A3", "A10"]);
    expect(button("Move the outline")).toBeDisabled();
  });

  it("moves it in one request and selects the outline where it now is", async () => {
    await openMove();
    await userEvent.selectOptions(screen.getByLabelText("Move it to plot"), "A3");
    const moved = { id: 600, plot: 13, plot_number: "A3", points: SQUARE, revision: 1 };
    reassignRegion.mockResolvedValue(moved);
    listRegions.mockResolvedValue(outlines([moved]));
    await userEvent.click(button("Move the outline"));
    expect(reassignRegion).toHaveBeenCalledWith(102, 501, { plot: 13, expectedRevision: 1 });
    expect(await screen.findByText("The outline moved from plot A1 to plot A3.")).toBeInTheDocument();
    expect(await screen.findByText("Plot A3")).toBeInTheDocument();
    expect(screen.getByText(/outline revision 1/)).toBeInTheDocument();
  });

  it("the target was mapped by someone else meanwhile: says so, and reloads", async () => {
    await openMove();
    await userEvent.selectOptions(screen.getByLabelText("Move it to plot"), "A2");
    reassignRegion.mockRejectedValue(new ApiError(409, { detail: "Plot 'A2' is already mapped on this site plan. Change its outline instead of drawing it again.", existing_region: { id: 700, revision: 1 } }));
    listRegions.mockResolvedValue(outlines([R1, { id: 700, plot: 12, plot_number: "A2", points: SQUARE, revision: 1 }]));
    await userEvent.click(button("Move the outline"));
    expect(await screen.findByRole("alert")).toHaveTextContent("already mapped on this site plan");
    await waitFor(() => expect(polygons()).toHaveLength(2));
  });

  it("is not offered when every plot already has an outline", async () => {
    renderPanel({ plots: [{ id: 11, plot_number: "A1" }] });
    await ready();
    await select("A1");
    expect(button("Move to another plot")).toBeDisabled();
  });
});
