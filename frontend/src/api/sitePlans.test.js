import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "./client.js";
import { activateSitePlan, listSitePlans, sitePlanImageUrl, uploadSitePlan } from "./sitePlans.js";

vi.mock("./client.js", () => ({ api: { get: vi.fn(), post: vi.fn() } }));

beforeEach(() => vi.clearAllMocks());

describe("site plan API calls", () => {
  it("lists the versions of one estate", async () => {
    api.get.mockResolvedValue({ plans: [] });
    await listSitePlans(7);
    expect(api.get).toHaveBeenCalledWith("/api/site-plans/", { estate: 7 });
  });

  it("uploads as multipart: the estate id as text, the file, and the note only when there is one", async () => {
    api.post.mockResolvedValue({});
    const image = new File([new Uint8Array(4)], "plan.png", { type: "image/png" });
    await uploadSitePlan({ estate: 7, image, note: "Revised" });
    const [path, body] = api.post.mock.calls[0];
    expect(path).toBe("/api/site-plans/");
    expect(body).toBeInstanceOf(FormData);
    expect(body.get("estate")).toBe("7");
    expect(body.get("image")).toBe(image);
    expect(body.get("note")).toBe("Revised");

    await uploadSitePlan({ estate: 7, image, note: "" });
    expect(api.post.mock.calls[1][1].has("note")).toBe(false);
    await uploadSitePlan({ estate: 7, image });
    expect(api.post.mock.calls[2][1].has("note")).toBe(false);
  });

  it("activates with the id the person saw as active, or null when they saw none", async () => {
    api.post.mockResolvedValue({});
    await activateSitePlan(103, 102);
    expect(api.post).toHaveBeenLastCalledWith("/api/site-plans/103/activate/", { expected_active_id: 102 });
    await activateSitePlan(103, null);
    expect(api.post).toHaveBeenLastCalledWith("/api/site-plans/103/activate/", { expected_active_id: null });
  });

  it("points an <img> at the image endpoint (same origin, so the session cookie goes with it)", () => {
    expect(sitePlanImageUrl(5)).toBe("/api/site-plans/5/image/");
  });
});
