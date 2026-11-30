import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ApiError } from "../../api/client.js";
import { activateSitePlan, listRegions, listSitePlans, uploadSitePlan } from "../../api/sitePlans.js";
import { useAuth } from "../../context/AuthContext.jsx";
import { readImageSize } from "../../utils/sitePlan.js";
import SitePlanPanel from "./SitePlanPanel.jsx";

vi.mock("../../api/sitePlans.js", () => ({
  listSitePlans: vi.fn(),
  uploadSitePlan: vi.fn(),
  activateSitePlan: vi.fn(),
  listRegions: vi.fn(),
  createRegion: vi.fn(),
  editRegion: vi.fn(),
  removeRegion: vi.fn(),
  reassignRegion: vi.fn(),
  sitePlanImageUrl: (id) => `/api/site-plans/${id}/image/`,
}));
vi.mock("../../context/AuthContext.jsx", () => ({ useAuth: vi.fn() }));
// The real readImageSize needs an image decoder, which jsdom does not have. Everything else stays real.
vi.mock("../../utils/sitePlan.js", async (importOriginal) => ({ ...(await importOriginal()), readImageSize: vi.fn() }));

const ESTATE = { id: 7, name: "Green Valley", location: "Lekki" };
const LIMITS = { max_versions: 10, versions_used: 3, max_upload_bytes: 5 * 1024 * 1024, max_pixels: 12_000_000,
  max_dimension: 6000, min_dimension: 300 };
const NOTICE = "Site plan mapping is in progress. Some plots may not yet appear on the map. "
  + "Refer to the plot list for the complete inventory.";

const publicPlan = (id, version, status) => ({
  id, estate: 7, version, status, is_active: status === "active", width: 4000, height: 3000,
  activated_at: status === "draft" ? null : "2026-11-20T10:00:00Z",
});
const managerPlan = (id, version, status, extra = {}) => ({
  ...publicPlan(id, version, status), note: "", original_filename: `v${version}.png`, content_type: "image/png",
  byte_size: 1536000, uploaded_at: "2026-11-20T09:00:00Z", uploaded_by_name: "Ada Obi", ...extra,
});
const managerData = (statuses = { 103: "draft", 102: "active", 101: "retired" }, limits = LIMITS) => ({
  estate: ESTATE,
  plans: Object.entries(statuses).sort(([a], [b]) => b - a).map(([id, status]) => managerPlan(Number(id), Number(id) - 100, status)),
  limits,
});
const publicData = (plans = [publicPlan(102, 2, "active")]) => ({ estate: ESTATE, plans });

let client;
function renderPanel({ role = "md", data, plotCount = 12, onShowPlots } = {}) {
  useAuth.mockReturnValue({ user: { id: 1, role } });
  listSitePlans.mockResolvedValue(data);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <SitePlanPanel estate={ESTATE} plotCount={plotCount} onShowPlots={onShowPlots} />
    </QueryClientProvider>,
  );
}
const imageSrc = () => screen.getByRole("img").getAttribute("src");
const png = (name = "plan.png", size = 1000, type = "image/png") => {
  const file = new File([new Uint8Array(8)], name, { type });
  Object.defineProperty(file, "size", { value: size });
  return file;
};

beforeEach(() => {
  vi.clearAllMocks();
  readImageSize.mockResolvedValue({ width: 4000, height: 3000 });
  listRegions.mockResolvedValue({ site_plan: 102, regions: [], editable: true });      // no outlines drawn yet
});
afterEach(cleanup);

describe.each(["sales", "staff", "viewer"])("%s: a role that can only look", (role) => {
  it("sees the active plan and nothing about versions, uploads or drafts", async () => {
    renderPanel({ role, data: publicData() });
    expect(await screen.findByRole("img", { name: "Site plan of Green Valley, version 2" })).toBeInTheDocument();
    expect(imageSrc()).toBe("/api/site-plans/102/image/");
    expect(screen.queryByText("Versions")).not.toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Upload a site plan" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Site plan image")).not.toBeInTheDocument();
    expect(screen.queryByText(/draft/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /make version/i })).not.toBeInTheDocument();
  });

  it("is told, in the agreed words, that the map is not complete, and can go to the plot list", async () => {
    const onShowPlots = vi.fn();
    renderPanel({ role, data: publicData(), onShowPlots });
    const note = await screen.findByText((_, element) => element?.getAttribute("role") === "note" && element.textContent.startsWith(NOTICE));
    expect(note).toBeInTheDocument();
    await userEvent.click(within(note).getByRole("button", { name: "Show the plot list" }));
    expect(onShowPlots).toHaveBeenCalledTimes(1);
  });

  it("is simply told there is no plan when there is none", async () => {
    renderPanel({ role, data: publicData([]) });
    expect(await screen.findByText("No site plan has been uploaded for this estate yet.")).toBeInTheDocument();
    expect(screen.getByText("Use the plot list to see the plots of this estate.")).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Site plan image")).not.toBeInTheDocument();
  });
});

describe("the mapping notice", () => {
  it("is not shown for an estate with no plots", async () => {
    renderPanel({ role: "viewer", data: publicData(), plotCount: 0 });
    await screen.findByRole("img");
    expect(screen.queryByText(NOTICE, { exact: false })).not.toBeInTheDocument();
  });
});

describe.each(["md", "manager"])("%s: a role that manages site plans", (role) => {
  it("sees every version with its status in words, newest first, and the active one by default", async () => {
    renderPanel({ role, data: managerData() });
    await screen.findByRole("img");
    expect(imageSrc()).toBe("/api/site-plans/102/image/");
    const rows = within(screen.getByRole("table", { name: "Site plan versions" })).getAllByRole("row").slice(1);
    expect(rows.map((row) => row.cells[0].textContent)).toEqual(["v3", "v2", "v1"]);
    expect(rows.map((row) => row.cells[1].textContent)).toEqual(["Draft", "Active", "Replaced"]);
    expect(rows[0].cells[2].textContent).toContain("by Ada Obi");
    expect(rows[1].cells[4].textContent).toBe("4000 × 3000 px, 1.5 MB");
  });

  it("can open a draft to look at it, and is told only managers can see it", async () => {
    renderPanel({ role, data: managerData() });
    await screen.findByRole("img");
    await userEvent.click(screen.getByRole("button", { name: "View version 3" }));
    expect(imageSrc()).toBe("/api/site-plans/103/image/");
    expect(screen.getByText("Version 3 is a draft. Only managers can see it until it is made the active plan.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "View version 3" })).toHaveAttribute("aria-pressed", "true");
  });

  it("can open a replaced version, and is told it can be made active again", async () => {
    renderPanel({ role, data: managerData() });
    await screen.findByRole("img");
    await userEvent.click(screen.getByRole("button", { name: "View version 1" }));
    expect(imageSrc()).toBe("/api/site-plans/101/image/");
    expect(screen.getByText(/Version 1 was replaced by a newer plan\. It is kept for reference, and can be made active again\./)).toBeInTheDocument();
  });

  it("has no Make active button on the plan that is already active", async () => {
    renderPanel({ role, data: managerData() });
    await screen.findByRole("img");
    expect(screen.queryByRole("button", { name: "Make version 2 the active plan" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make version 3 the active plan" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Make version 1 the active plan" })).toBeInTheDocument();
  });

  it("states the upload limits it was given", async () => {
    renderPanel({ role, data: managerData() });
    expect(await screen.findByText("PNG or JPEG, up to 5.0 MB, 300 to 6,000 pixels on each side (at most 12 megapixels).")).toBeInTheDocument();
  });

  it("with no plan yet, explains that the first upload becomes active at once", async () => {
    renderPanel({ role, data: { estate: ESTATE, plans: [], limits: { ...LIMITS, versions_used: 0 } } });
    expect(await screen.findByText("Upload an image of the estate layout below.")).toBeInTheDocument();
    expect(screen.getByText("This estate has no site plan yet. The first one you upload becomes the active plan at once.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });
});

describe("loading and failing", () => {
  it("shows a loading state, then an error with a retry", async () => {
    useAuth.mockReturnValue({ user: { role: "viewer" } });
    listSitePlans.mockRejectedValueOnce(new ApiError(500, "boom")).mockResolvedValue(publicData());
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(<QueryClientProvider client={client}><SitePlanPanel estate={ESTATE} plotCount={3} /></QueryClientProvider>);
    expect(screen.getByText("Loading the site plan…")).toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Request failed (500).");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("img")).toBeInTheDocument();
  });

  it("asks for fresh data every time (it is live, not cached)", async () => {
    renderPanel({ role: "viewer", data: publicData() });
    await screen.findByRole("img");
    expect(listSitePlans).toHaveBeenCalledWith(7);
    expect(client.getQueryData(["site-plans", "7"])).toBeTruthy();
    expect(client.getQueryCache().find({ queryKey: ["site-plans", "7"] }).options.staleTime).toBe(0);
  });
});

describe("activation", () => {
  async function openDialog(version = 3) {
    await userEvent.click(await screen.findByRole("button", { name: `Make version ${version} the active plan` }));
  }
  const confirmButton = (version = 3) => screen.getByRole("button", { name: `Make version ${version} active` });

  it("asks first, says what will happen, and sends the id of the plan the person saw as active", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    expect(screen.getByText(/Everyone who can see this estate will see version 3 straight away\./)).toBeInTheDocument();
    expect(screen.getByText(/Version 2 stays in the history and can be made active again\./)).toBeInTheDocument();
    expect(activateSitePlan).not.toHaveBeenCalled();                      // nothing happens until it is confirmed
    activateSitePlan.mockResolvedValue({ plan: managerPlan(103, 3, "active"), changed: true, previous: { id: 102, version: 2 } });
    listSitePlans.mockResolvedValue(managerData({ 103: "active", 102: "retired", 101: "retired" }));
    await userEvent.click(confirmButton());
    expect(activateSitePlan).toHaveBeenCalledWith(103, 102);
    expect(await screen.findByText("Version 3 is now the active plan.")).toBeInTheDocument();
    await waitFor(() => expect(imageSrc()).toBe("/api/site-plans/103/image/"));
    const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
    expect(rows.map((row) => row.cells[1].textContent)).toEqual(["Active", "Replaced", "Replaced"]);
    expect(screen.queryByText(/Everyone who can see this estate/)).not.toBeInTheDocument();     // dialog closed
  });

  it("Cancel closes it and calls nothing", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByText(/Everyone who can see this estate/)).not.toBeInTheDocument();
    expect(activateSitePlan).not.toHaveBeenCalled();
  });

  it("sends the id that was active when the dialog opened, even if the list changed underneath it", async () => {
    renderPanel({ data: managerData() });
    await openDialog();                                                    // the person saw v2 as active
    listSitePlans.mockResolvedValue(managerData({ 103: "draft", 102: "retired", 101: "active" }));   // someone made v1 active
    await act(async () => { await client.invalidateQueries({ queryKey: ["site-plans"] }); });
    activateSitePlan.mockRejectedValue(new ApiError(409, { detail: "The active site plan changed since you opened this page. Reload to see the current version, then activate again if you still want to.", active_plan: { id: 101, version: 1 } }));
    await userEvent.click(confirmButton());
    expect(activateSitePlan).toHaveBeenCalledWith(103, 102);              // NOT 101: the server decides what to do about it
  });

  it("a stale activation (409) closes the dialog, says why, and refreshes the list", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    activateSitePlan.mockRejectedValue(new ApiError(409, { detail: "The active site plan changed since you opened this page. Reload to see the current version, then activate again if you still want to.", active_plan: { id: 101, version: 1 } }));
    listSitePlans.mockResolvedValue(managerData({ 103: "draft", 102: "retired", 101: "active" }));
    await userEvent.click(confirmButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("The active site plan changed since you opened this page.");
    expect(screen.queryByRole("button", { name: "Make version 3 active" })).not.toBeInTheDocument();
    await waitFor(() => expect(listSitePlans).toHaveBeenCalledTimes(2));
    await waitFor(() => {
      const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
      expect(rows.map((row) => row.cells[1].textContent)).toEqual(["Draft", "Replaced", "Active"]);
    });
  });

  it("a timeout is reported as not confirmed, and the list is refreshed", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    activateSitePlan.mockRejectedValue(new ApiError(504, "<html>Gateway Timeout</html>"));
    await userEvent.click(confirmButton());
    expect(await screen.findByRole("alert")).toHaveTextContent("We could not confirm whether the change was made");
    await waitFor(() => expect(listSitePlans).toHaveBeenCalledTimes(2));
  });

  it("a refusal (403) stays in the dialog, with nothing refreshed", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    activateSitePlan.mockRejectedValue(new ApiError(403, { detail: "You do not have permission." }));
    await userEvent.click(confirmButton());
    expect(await screen.findByText("You are not allowed to change the active site plan.")).toBeInTheDocument();
    expect(confirmButton()).toBeEnabled();                                 // still open, can be cancelled
    expect(listSitePlans).toHaveBeenCalledTimes(1);
  });

  it("cannot be confirmed twice while it is working", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    activateSitePlan.mockImplementation(() => new Promise(() => {}));
    await userEvent.click(confirmButton());
    expect(screen.getByRole("button", { name: "Working…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(activateSitePlan).toHaveBeenCalledTimes(1);
  });

  it("says so when the plan was already active (someone got there first with the same plan)", async () => {
    renderPanel({ data: managerData() });
    await openDialog();
    activateSitePlan.mockResolvedValue({ plan: managerPlan(103, 3, "active"), changed: false, previous: null });
    await userEvent.click(confirmButton());
    expect(await screen.findByText("Version 3 was already the active plan.")).toBeInTheDocument();
  });

  it("a replaced version can be made active again, naming the plan it replaces", async () => {
    renderPanel({ data: managerData() });
    await openDialog(1);
    expect(screen.getByText(/Everyone who can see this estate will see version 1 straight away\./)).toBeInTheDocument();
    activateSitePlan.mockResolvedValue({ plan: managerPlan(101, 1, "active"), changed: true, previous: { id: 102, version: 2 } });
    await userEvent.click(confirmButton(1));
    expect(activateSitePlan).toHaveBeenCalledWith(101, 102);
  });
});

describe("uploading", () => {
  const form = () => screen.getByRole("form", { name: "Upload a site plan" });
  const chooseFile = async (file, user = userEvent.setup()) => {
    await user.upload(await screen.findByLabelText("Site plan image"), file);
    return user;
  };
  const submit = (user) => user.click(within(form()).getByRole("button", { name: "Upload site plan" }));

  it("cannot be submitted until a file is chosen", async () => {
    renderPanel({ data: managerData() });
    await screen.findByLabelText("Site plan image");
    expect(within(form()).getByRole("button", { name: "Upload site plan" })).toBeDisabled();
  });

  it("uploads the file with its note, then shows the draft and says it is only visible to managers", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    await user.type(screen.getByLabelText("What is this version? (optional)"), "  Revised boundary ");
    uploadSitePlan.mockResolvedValue({ plan: managerPlan(104, 4, "draft"), activated: false });
    listSitePlans.mockResolvedValue({ ...managerData(), plans: [managerPlan(104, 4, "draft"), ...managerData().plans] });
    await submit(user);
    expect(uploadSitePlan).toHaveBeenCalledTimes(1);
    const sent = uploadSitePlan.mock.calls[0][0];
    expect(sent.estate).toBe(7);
    expect(sent.image.name).toBe("plan.png");
    expect(sent.note).toBe("Revised boundary");
    expect(await screen.findByText("Version 4 uploaded as a draft. Only managers can see it until you make it the active plan.")).toBeInTheDocument();
    await waitFor(() => expect(imageSrc()).toBe("/api/site-plans/104/image/"));     // the new version is shown
    expect(screen.getByLabelText("Site plan image").value).toBe("");                  // the form is ready for the next one
  });

  it("says the first plan became active", async () => {
    renderPanel({ data: { estate: ESTATE, plans: [], limits: { ...LIMITS, versions_used: 0 } } });
    const user = await chooseFile(png());
    uploadSitePlan.mockResolvedValue({ plan: managerPlan(101, 1, "active"), activated: true });
    listSitePlans.mockResolvedValue({ estate: ESTATE, plans: [managerPlan(101, 1, "active")], limits: LIMITS });
    await submit(user);
    expect(await screen.findByText("Version 1 uploaded. It is the first plan for this estate, so it is the active plan now.")).toBeInTheDocument();
  });

  it("refuses a file that is not a PNG or JPEG before uploading anything", async () => {
    renderPanel({ data: managerData() });
    const user = userEvent.setup({ applyAccept: false });
    await chooseFile(png("notes.pdf", 1000, "application/pdf"), user);
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Choose a PNG or JPEG image.");
    expect(uploadSitePlan).not.toHaveBeenCalled();
  });

  it("refuses a file over the size limit, saying by how much it is over", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png("big.png", LIMITS.max_upload_bytes + 1));
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("over the 5.0 MB limit");
    expect(uploadSitePlan).not.toHaveBeenCalled();
  });

  it("refuses an image whose pixels are out of range, when the browser can tell", async () => {
    readImageSize.mockResolvedValue({ width: 200, height: 900 });
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("Each side must be at least 300 pixels.");
    expect(uploadSitePlan).not.toHaveBeenCalled();
  });

  it("lets the server decide when the browser cannot read the image", async () => {
    readImageSize.mockResolvedValue(null);
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockResolvedValue({ plan: managerPlan(104, 4, "draft"), activated: false });
    await submit(user);
    expect(uploadSitePlan).toHaveBeenCalledTimes(1);
  });

  it("shows the server's own reason when it rejects the image, and does not refresh", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockRejectedValue(new ApiError(400, { detail: "The image file is damaged or incomplete." }));
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("The image file is damaged or incomplete.");
    expect(listSitePlans).toHaveBeenCalledTimes(1);
    expect(within(form()).getByRole("button", { name: "Upload site plan" })).toBeEnabled();          // can fix and retry
  });

  it("a duplicate is reported in the server's words, and the list is refreshed", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockRejectedValue(new ApiError(409, { detail: "This image is already version 2 of the estate's site plan, so nothing was added.", existing_plan: { id: 102, version: 2 } }));
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("This image is already version 2");
    await waitFor(() => expect(listSitePlans).toHaveBeenCalledTimes(2));
  });

  it("a 504 is NOT reported as a failure: it says it could not confirm, refreshes, and warns against a double upload", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockRejectedValue(new ApiError(504, "<html>Gateway Timeout</html>"));
    await submit(user);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("We could not confirm whether the upload finished.");
    expect(alert).toHaveTextContent("check it before you try again");
    expect(alert).not.toHaveTextContent(/failed/i);
    await waitFor(() => expect(listSitePlans).toHaveBeenCalledTimes(2));
  });

  it("a dropped connection is treated the same way", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockRejectedValue(new ApiError(0, null));
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("We could not confirm whether the upload finished.");
    await waitFor(() => expect(listSitePlans).toHaveBeenCalledTimes(2));
  });

  it("explains a missing Content-Length (411) and a throttle (429) plainly", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockRejectedValueOnce(new ApiError(411, { detail: "The upload did not say how large it is, so it was not read. Try again." }));
    await submit(user);
    expect(await screen.findByRole("alert")).toHaveTextContent("did not say how large it is");
    uploadSitePlan.mockRejectedValueOnce(new ApiError(429, { detail: "Request was throttled." }));
    await submit(user);
    expect(await screen.findByText("Too many uploads in the last hour. Please try again later.")).toBeInTheDocument();
  });

  it("works through the upload, once, however often the button is pressed while it is in progress", async () => {
    renderPanel({ data: managerData() });
    const user = await chooseFile(png());
    uploadSitePlan.mockImplementation(() => new Promise(() => {}));
    await submit(user);
    expect(await screen.findByText(/Uploading… a large image can take a minute/)).toBeInTheDocument();
    const button = within(form()).getByRole("button", { name: "Uploading…" });
    expect(button).toBeDisabled();
    await user.click(button);
    expect(uploadSitePlan).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("Site plan image")).toBeDisabled();
  });

  it("when the estate holds the most versions it can, says so and does not offer an upload", async () => {
    renderPanel({ data: managerData(undefined, { ...LIMITS, versions_used: 10 }) });
    expect(await screen.findByText(/already has 10 site plan versions, the most it can hold/)).toBeInTheDocument();
    expect(screen.getByLabelText("Site plan image")).toBeDisabled();
    expect(within(form()).getByRole("button", { name: "Upload site plan" })).toBeDisabled();
  });
});
