import { describe, expect, it, vi } from "vitest";
import { ApiError, api, filenameFromDisposition, setUnauthorizedHandler } from "./client.js";
import { json, mockApi } from "../test/helpers.jsx";

const csv = (body = "\ufeffa,b\r\n1,2\r\n", disposition = 'attachment; filename="titletrack-sales-2026-12-14.csv"') =>
  new Response(body, {
    status: 200,
    headers: { "Content-Type": "text/csv; charset=utf-8", ...(disposition ? { "Content-Disposition": disposition } : {}) },
  });

describe("filenameFromDisposition", () => {
  it("reads a quoted, an unquoted and an extended filename", () => {
    expect(filenameFromDisposition('attachment; filename="titletrack-sales-2026-12-14.csv"')).toBe("titletrack-sales-2026-12-14.csv");
    expect(filenameFromDisposition("attachment; filename=plain.csv")).toBe("plain.csv");
    expect(filenameFromDisposition("attachment; filename*=UTF-8''Ad%C3%A9b%C3%A1y%C3%B2.csv")).toBe("Adébáyò.csv");
    expect(filenameFromDisposition("attachment; filename=\"old.csv\"; filename*=UTF-8''new.csv")).toBe("new.csv");
  });

  it("gives null when there is nothing usable", () => {
    expect(filenameFromDisposition(null)).toBeNull();
    expect(filenameFromDisposition("")).toBeNull();
    expect(filenameFromDisposition("attachment")).toBeNull();
    expect(filenameFromDisposition('attachment; filename=""')).toBeNull();
  });

  it("never lets the header choose a folder", () => {
    expect(filenameFromDisposition('attachment; filename="../../etc/passwd"')).toBe("passwd");
    expect(filenameFromDisposition('attachment; filename="C:\\\\Windows\\\\x.csv"')).toBe("x.csv");
    expect(filenameFromDisposition('attachment; filename="a\u0001b.csv"')).toBe("ab.csv");
  });
});

describe("api.download", () => {
  it("sends the session cookie, a plain GET with its query, and no CSRF header", async () => {
    const { calls } = mockApi({ "GET /api/exports/sales/": csv() });
    await api.download("/api/exports/sales/", { status: "active", q: "", estate: 3 });
    expect(calls).toHaveLength(1);
    expect(calls[0].method).toBe("GET");
    expect(calls[0].url).toBe("/api/exports/sales/?status=active&estate=3");
    expect(calls[0].init.credentials).toBe("include");
    expect(calls[0].init.headers["X-CSRFToken"]).toBeUndefined();
  });

  it("resolves the file's bytes and the server's name; the byte-order mark survives", async () => {
    mockApi({ "GET /api/exports/sales/": csv() });
    const { blob, filename } = await api.download("/api/exports/sales/");
    expect(filename).toBe("titletrack-sales-2026-12-14.csv");
    const bytes = new Uint8Array(await blob.arrayBuffer());
    expect([...bytes.slice(0, 3)]).toEqual([0xef, 0xbb, 0xbf]);
    expect(new TextDecoder().decode(bytes.slice(3))).toBe("a,b\r\n1,2\r\n");
  });

  it("gives a null name when the server sent none", async () => {
    mockApi({ "GET /api/exports/sales/": csv("x\r\n", null) });
    expect((await api.download("/api/exports/sales/")).filename).toBeNull();
  });

  it("turns refusals into ApiErrors with the server's message", async () => {
    mockApi({
      "GET /api/exports/sales/": json({ detail: "This export has more than 5000 rows. Narrow it with a filter and try again.", code: "export_too_large", limit: 5000 }, 413),
      "GET /api/exports/units/": json({ detail: "Not found." }, 404),
      "GET /api/exports/exposure/": json({ detail: "You do not have permission to perform this action." }, 403),
    });
    const big = await api.download("/api/exports/sales/").catch((e) => e);
    expect(big).toBeInstanceOf(ApiError);
    expect(big.status).toBe(413);
    expect(big.message).toMatch(/Narrow it with a filter/);
    expect(big.data.code).toBe("export_too_large");
    await expect(api.download("/api/exports/units/")).rejects.toMatchObject({ status: 404 });
    await expect(api.download("/api/exports/exposure/")).rejects.toMatchObject({ status: 403, message: "You do not have permission to perform this action." });
  });

  it("refuses a successful answer that is not a CSV (for example the app's own HTML page)", async () => {
    mockApi({ "GET /api/exports/sales/": new Response("<html></html>", { status: 200, headers: { "Content-Type": "text/html" } }) });
    await expect(api.download("/api/exports/sales/")).rejects.toMatchObject({ status: 200, message: "The server did not send a CSV file." });
  });

  it("reports a lost connection like every other call", async () => {
    mockApi({ "GET /api/exports/sales/": () => { throw new TypeError("Failed to fetch"); } });
    await expect(api.download("/api/exports/sales/")).rejects.toMatchObject({ status: 0, message: "Could not reach the server. Check your connection." });
  });

  it("sends the person back to sign in when the session has expired, as other calls do", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    mockApi({ "GET /api/exports/sales/": json({ detail: "Authentication credentials were not provided." }, 403) });
    await expect(api.download("/api/exports/sales/")).rejects.toMatchObject({ status: 403 });
    expect(handler).toHaveBeenCalledTimes(1);
    setUnauthorizedHandler(null);
  });

  it("leaves api.get exactly as it was: a CSV answered to get() is still read as text", async () => {
    mockApi({ "GET /api/x/": csv("a,b\r\n") });
    expect(await api.get("/api/x/")).toBe("a,b\r\n");
  });
});
