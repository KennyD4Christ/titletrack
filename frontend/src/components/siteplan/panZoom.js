// The geometry of the site plan viewer, as plain functions so it can be tested without a browser.
//
// A "box" is {w, h}. The plan is drawn in a content box `base` (the image fitted inside the viewport) and then
// scaled by `scale` and moved so that its top-left corner is at (x, y) in the viewport's own pixels:
//   on-screen size = base * scale,   on-screen top-left = (x, y).
// A transform is {scale, x, y}. Coordinates on the plan itself stay normalised (0 to 1), whatever the zoom.

export const MIN_SCALE = 1;
export const MAX_SCALE = 8;
export const ZOOM_STEP = 1.25;

export const clamp = (value, low, high) => Math.min(high, Math.max(low, value));

/** The largest box of the image's aspect ratio (width / height) that fits inside the viewport. */
export function fitSize(viewport, aspect) {
  if (!viewport.w || !viewport.h || !aspect) return { w: 0, h: 0 };
  const byWidth = { w: viewport.w, h: viewport.w / aspect };
  return byWidth.h <= viewport.h ? byWidth : { w: viewport.h * aspect, h: viewport.h };
}

/** Keep the transform legal: scale within its limits; an axis on which the plan is smaller than the viewport is
 *  centred; on an axis where it is larger, it cannot be dragged so far that the viewport shows empty space. */
export function constrain(transform, viewport, base) {
  const scale = clamp(transform.scale, MIN_SCALE, MAX_SCALE);
  const axis = (offset, view, content) => (content <= view ? (view - content) / 2 : clamp(offset, view - content, 0));
  return {
    scale,
    x: axis(transform.x, viewport.w, base.w * scale),
    y: axis(transform.y, viewport.h, base.h * scale),
  };
}

export const fitTransform = (viewport, base) => constrain({ scale: MIN_SCALE, x: 0, y: 0 }, viewport, base);

/** Zoom by `factor`, keeping the point under `anchor` (viewport pixels) where it is. */
export function zoomAt(transform, factor, anchor, viewport, base) {
  const scale = clamp(transform.scale * factor, MIN_SCALE, MAX_SCALE);
  const ratio = scale / transform.scale;
  return constrain({
    scale,
    x: anchor.x - (anchor.x - transform.x) * ratio,
    y: anchor.y - (anchor.y - transform.y) * ratio,
  }, viewport, base);
}

export const panBy = (transform, dx, dy, viewport, base) =>
  constrain({ ...transform, x: transform.x + dx, y: transform.y + dy }, viewport, base);

export const zoomPercent = (transform) => Math.round(transform.scale * 100);
export const canZoomIn = (transform) => transform.scale < MAX_SCALE - 1e-9;
export const canZoomOut = (transform) => transform.scale > MIN_SCALE + 1e-9;

/** Where a point of the plan (normalised 0 to 1) is on screen. For the region overlay that comes later, and tests. */
export const planToScreen = (point, transform, base) => ({
  x: transform.x + point.x * base.w * transform.scale,
  y: transform.y + point.y * base.h * transform.scale,
});

/** The reverse: a viewport pixel to a normalised plan point (null outside the plan). */
export function screenToPlan(pixel, transform, base) {
  const x = (pixel.x - transform.x) / (base.w * transform.scale);
  const y = (pixel.y - transform.y) / (base.h * transform.scale);
  return x < 0 || x > 1 || y < 0 || y > 1 ? null : { x, y };
}
