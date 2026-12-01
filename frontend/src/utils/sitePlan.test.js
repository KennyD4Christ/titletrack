import { describe, expect, it } from "vitest";
import {
  MAPPING_NOTICE, describeActivateError, describeLimits, describeUploadError, formatBytes, isOutcomeUnknown,
  mappingIncomplete, validateImageFile, validateImageSize, versionStatusLabel,
} from "./sitePlan.js";
import { ApiError } from "../api/client.js";

const limits = { max_versions: 10, versions_used: 3, max_upload_bytes: 5 * 1024 * 1024, max_pixels: 12_000_000,
  max_dimension: 6000, min_dimension: 300 };
const file = (props) => ({ name: "plan.png", type: "image/png", size: 1000, ...props });

describe("wording", () => {
  it("labels the statuses", () => {
    expect(versionStatusLabel("active")).toBe("Active");
    expect(versionStatusLabel("draft")).toBe("Draft");
    expect(versionStatusLabel("retired")).toBe("Replaced");
    expect(versionStatusLabel("odd")).toBe("odd");
  });
  it("formats sizes", () => {
    expect(formatBytes(512)).toBe("512 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MB");
    expect(formatBytes(-1)).toBe("");
  });
  it("states the limits in one sentence", () => {
    expect(describeLimits(limits)).toBe(
      "PNG or JPEG, up to 5.0 MB, 300 to 6,000 pixels on each side (at most 12 megapixels).");
    expect(describeLimits(null)).toBe("");
  });
  it("uses the agreed mapping notice, word for word", () => {
    expect(MAPPING_NOTICE).toBe("Site plan mapping is in progress. Some plots may not yet appear on the map. "
      + "Refer to the plot list for the complete inventory.");
  });
});

describe("mappingIncomplete", () => {
  it("is true while any plot is unmapped, and never for an estate with no plots", () => {
    expect(mappingIncomplete({ mapped: 0, total: 12 })).toBe(true);
    expect(mappingIncomplete({ mapped: 11, total: 12 })).toBe(true);
    expect(mappingIncomplete({ mapped: 12, total: 12 })).toBe(false);
    expect(mappingIncomplete({ mapped: 0, total: 0 })).toBe(false);
  });
});

describe("validateImageFile", () => {
  it("accepts a PNG and a JPEG, by type or (with no type) by extension", () => {
    expect(validateImageFile(file(), limits)).toBe("");
    expect(validateImageFile(file({ type: "image/jpeg", name: "a.jpg" }), limits)).toBe("");
    expect(validateImageFile(file({ type: "", name: "scan.JPEG" }), limits)).toBe("");
  });
  it("refuses other types, an empty file and none at all", () => {
    expect(validateImageFile(file({ type: "image/gif", name: "a.gif" }), limits)).toMatch(/PNG or JPEG/);
    expect(validateImageFile(file({ type: "application/pdf", name: "a.pdf" }), limits)).toMatch(/PNG or JPEG/);
    expect(validateImageFile(file({ type: "", name: "notes.txt" }), limits)).toMatch(/PNG or JPEG/);
    expect(validateImageFile(file({ size: 0 }), limits)).toMatch(/empty/);
    expect(validateImageFile(null, limits)).toMatch(/Choose/);
  });
  it("applies the size limit exactly at its boundary", () => {
    expect(validateImageFile(file({ size: limits.max_upload_bytes }), limits)).toBe("");
    expect(validateImageFile(file({ size: limits.max_upload_bytes + 1 }), limits)).toMatch(/over the 5.0 MB limit/);
  });
  it("does not invent a limit it was not given", () => {
    expect(validateImageFile(file({ size: 999_999_999 }), null)).toBe("");
  });
});

describe("validateImageSize", () => {
  it("mirrors the server's three rules at their boundaries", () => {
    expect(validateImageSize({ width: 4000, height: 3000 }, limits)).toBe("");              // exactly 12 MP
    expect(validateImageSize({ width: 4000, height: 3001 }, limits)).toMatch(/limit is 12,000,000/);
    expect(validateImageSize({ width: 6000, height: 2000 }, limits)).toBe("");
    expect(validateImageSize({ width: 6001, height: 100 + 200 }, limits)).toMatch(/at most 6,000/);
    expect(validateImageSize({ width: 300, height: 300 }, limits)).toBe("");
    expect(validateImageSize({ width: 299, height: 900 }, limits)).toMatch(/at least 300/);
    expect(validateImageSize({ width: 10, height: 10 }, null)).toBe("");
  });
});

describe("describeUploadError", () => {
  const error = (status, data) => new ApiError(status, data);
  it("says an unreachable server or a proxy timeout is NOT a failure, and asks for a refresh", () => {
    for (const status of [0, 500, 502, 503, 504]) {
      const result = describeUploadError(error(status, status === 504 ? "<html>timeout</html>" : null));
      expect(result.refresh, status).toBe(true);
      expect(result.message, status).toMatch(/could not confirm whether the upload finished/);
      expect(isOutcomeUnknown(error(status, null))).toBe(true);
    }
  });
  it("passes the server's own words for conflicts, and refreshes", () => {
    const result = describeUploadError(error(409, { detail: "This image is already version 2.", existing_plan: { id: 5, version: 2 } }));
    expect(result).toEqual({ message: "This image is already version 2.", refresh: true });
  });
  it("covers the other statuses", () => {
    expect(describeUploadError(error(413, { detail: "The upload is larger than the 5.0 MB limit." })).message)
      .toBe("The upload is larger than the 5.0 MB limit.");
    expect(describeUploadError(error(413, "Request Entity Too Large")).message).toMatch(/too large/);
    expect(describeUploadError(error(411, { detail: "Did not say." })).message).toBe("Did not say.");
    expect(describeUploadError(error(415, { detail: "x" })).message).toMatch(/not sent as a file/);
    expect(describeUploadError(error(429, { detail: "Throttled" })).message).toMatch(/Too many uploads/);
    expect(describeUploadError(error(403, { detail: "no" })).message).toMatch(/not allowed/);
    expect(describeUploadError(error(404, { detail: "no" })).message).toMatch(/estate was not found/);
  });
  it("uses the reason for a rejected image, or the field's own message", () => {
    expect(describeUploadError(error(400, { detail: "The file is not a PNG or JPEG image." })).message)
      .toBe("The file is not a PNG or JPEG image.");
    expect(describeUploadError(error(400, { image: ["No file was submitted."] })).message).toBe("No file was submitted.");
    expect(describeUploadError(error(400, { note: ["Too long."] })).message).toBe("Too long.");
  });
  it("never throws on odd input", () => {
    expect(describeUploadError(undefined).message).toBeTruthy();
    expect(describeUploadError(new Error("boom")).message).toBe("boom");
  });
});

describe("describeActivateError", () => {
  const error = (status, data) => new ApiError(status, data);
  it("refreshes on a stale expectation and keeps the server's words", () => {
    const result = describeActivateError(error(409, { detail: "The active site plan changed since you opened this page." }));
    expect(result.refresh).toBe(true);
    expect(result.message).toMatch(/changed since you opened/);
  });
  it("treats a timeout as unknown, and a vanished version as a reason to refresh", () => {
    expect(describeActivateError(error(504, "")).message).toMatch(/could not confirm whether the change was made/);
    expect(describeActivateError(error(404, {})).refresh).toBe(true);
    expect(describeActivateError(error(403, {})).refresh).toBe(false);
  });
});
