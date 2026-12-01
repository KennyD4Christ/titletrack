// Plain functions for the site plan screens: wording, checks and the rules a component should not have to know.

export const MAPPING_NOTICE =
  "Site plan mapping is in progress. Some plots may not yet appear on the map. "
  + "Refer to the plot list for the complete inventory.";

const STATUS_LABELS = { active: "Active", draft: "Draft", retired: "Replaced" };
export const versionStatusLabel = (status) => STATUS_LABELS[status] || String(status);

export function formatBytes(count) {
  if (!Number.isFinite(count) || count < 0) return "";
  if (count < 1024) return `${count} B`;
  if (count < 1024 * 1024) return `${(count / 1024).toFixed(1)} KB`;
  return `${(count / (1024 * 1024)).toFixed(1)} MB`;
}

/** True when the map cannot yet show every plot of the estate. `mapped` is how many plots have a region on the
 *  plan; until plots can be mapped it is 0, so any estate with plots gets the notice. */
export const mappingIncomplete = ({ mapped, total }) => total > 0 && mapped < total;

export function describeLimits(limits) {
  if (!limits) return "";
  const megapixels = limits.max_pixels / 1_000_000;
  return `PNG or JPEG, up to ${formatBytes(limits.max_upload_bytes)}, `
    + `${limits.min_dimension} to ${limits.max_dimension.toLocaleString("en")} pixels on each side `
    + `(at most ${megapixels.toLocaleString("en", { maximumFractionDigits: 1 })} megapixels).`;
}

const IMAGE_TYPES = ["image/png", "image/jpeg"];

/** The checks that need only the file's name, type and size. The server repeats every check and is the authority:
 *  these exist to say so before a slow upload, not to replace it. Returns "" when the file looks usable. */
export function validateImageFile(file, limits) {
  if (!file) return "Choose an image file.";
  const typeOk = IMAGE_TYPES.includes(file.type) || (!file.type && /\.(png|jpe?g)$/i.test(file.name || ""));
  if (!typeOk) return "Choose a PNG or JPEG image.";
  if (!file.size) return "The file is empty.";
  if (limits?.max_upload_bytes && file.size > limits.max_upload_bytes) {
    return `The file is ${formatBytes(file.size)}, over the ${formatBytes(limits.max_upload_bytes)} limit. `
      + "Export it at a lower resolution and try again.";
  }
  return "";
}

/** The same size rules as the server, for an image whose dimensions the browser could read. */
export function validateImageSize({ width, height }, limits) {
  if (!limits) return "";
  if (Math.min(width, height) < limits.min_dimension) {
    return `The image is ${width} x ${height} pixels. Each side must be at least ${limits.min_dimension} pixels.`;
  }
  if (Math.max(width, height) > limits.max_dimension) {
    return `The image is ${width} x ${height} pixels. The longest side can be at most `
      + `${limits.max_dimension.toLocaleString("en")} pixels.`;
  }
  if (width * height > limits.max_pixels) {
    return `The image is ${width} x ${height} pixels (${(width * height).toLocaleString("en")} in total). `
      + `The limit is ${limits.max_pixels.toLocaleString("en")} pixels.`;
  }
  return "";
}

const READ_SIZE_TIMEOUT_MS = 5000;

/** The size the browser reads from the file, or null if it cannot (it cannot decode it, it has no way to try, or it
 *  takes too long). A null never blocks an upload: the server makes the real decision. */
export function readImageSize(file) {
  return new Promise((resolve) => {
    if (typeof URL === "undefined" || typeof URL.createObjectURL !== "function" || typeof Image === "undefined") {
      resolve(null);
      return;
    }
    let url = "";
    let timer = null;
    const done = (size) => {
      clearTimeout(timer);
      if (url) URL.revokeObjectURL(url);
      resolve(size);
    };
    try {
      url = URL.createObjectURL(file);
      const image = new Image();
      image.onload = () => done({ width: image.naturalWidth, height: image.naturalHeight });
      image.onerror = () => done(null);
      timer = setTimeout(() => done(null), READ_SIZE_TIMEOUT_MS);
      image.src = url;
    } catch {
      done(null);
    }
  });
}

const detailOf = (error) => (error?.data && typeof error.data === "object" && typeof error.data.detail === "string"
  ? error.data.detail : "");

/** A failure that says nothing about whether the server finished: a dropped connection, or a timeout or error from
 *  a proxy or the server. The upload (or the activation) may well have happened. */
export const isOutcomeUnknown = (error) => error?.status === 0 || error?.status >= 500;

const UNKNOWN_UPLOAD = "We could not confirm whether the upload finished. The version list has been refreshed: "
  + "check it before you try again, so the same plan is not added twice.";

/** An upload failure in words for the person, and what the screen should do about it. */
export function describeUploadError(error) {
  const status = error?.status;
  const detail = detailOf(error);
  if (isOutcomeUnknown(error)) return { message: UNKNOWN_UPLOAD, refresh: true };
  if (status === 409) return { message: detail || "The upload could not be added right now.", refresh: true };
  if (status === 413) return { message: detail || "The image is too large. Export it at a lower resolution.", refresh: false };
  if (status === 411) return { message: detail || "The upload did not say how large it is. Try again.", refresh: false };
  if (status === 415) return { message: "The upload was not sent as a file. Reload the page and try again.", refresh: false };
  if (status === 429) return { message: "Too many uploads in the last hour. Please try again later.", refresh: false };
  if (status === 403) return { message: "You are not allowed to upload site plans.", refresh: false };
  if (status === 404) return { message: "This estate was not found.", refresh: false };
  if (status === 400) {
    const fields = error.fieldErrors || {};
    const first = fields.image?.[0] || fields.estate?.[0] || fields.note?.[0];
    return { message: detail || first || error.message, refresh: false };
  }
  return { message: error?.message || "The upload failed.", refresh: false };
}

/** An activation failure in words, and what to do about it. */
export function describeActivateError(error) {
  const status = error?.status;
  const detail = detailOf(error);
  if (isOutcomeUnknown(error)) {
    return { message: "We could not confirm whether the change was made. The version list has been refreshed: "
      + "check which plan is active.", refresh: true };
  }
  if (status === 409) return { message: detail || "The active site plan changed. Reload and try again.", refresh: true };
  if (status === 404) return { message: "This version no longer exists. The list has been refreshed.", refresh: true };
  if (status === 403) return { message: "You are not allowed to change the active site plan.", refresh: false };
  return { message: error?.message || "The change could not be made.", refresh: false };
}

export const formatWhen = (iso) => {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short" });
};
