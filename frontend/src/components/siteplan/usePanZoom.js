import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ZOOM_STEP, canZoomIn, canZoomOut, constrain, fitSize, fitTransform, panBy, zoomAt, zoomPercent,
} from "./panZoom.js";

const KEY_PAN = 40;                       // pixels a cursor key moves the plan

/** Pan and zoom for the site plan stage, with no library: drag (or one finger) to move, pinch or Ctrl + scroll to
 *  zoom, double-click to zoom in, the buttons, and the keyboard when the stage has focus. The geometry is in
 *  panZoom.js; this hook only turns browser events into those calls.
 *
 *  `aspect` is the image's width / height. Give the returned `stageRef` to the viewport element. */
export default function usePanZoom(aspect) {
  const stageRef = useRef(null);
  const pointers = useRef(new Map());     // active pointers, in stage pixels
  const gesture = useRef(null);           // the last two-finger distance and midpoint
  const [viewport, setViewport] = useState({ w: 0, h: 0 });
  const [transform, setTransform] = useState({ scale: 1, x: 0, y: 0 });
  const [dragging, setDragging] = useState(false);
  const base = useMemo(() => fitSize(viewport, aspect), [viewport, aspect]);

  // Follow the stage's size.
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return undefined;
    const measure = () => {
      const box = stage.getBoundingClientRect();
      setViewport((old) => (old.w === box.width && old.h === box.height ? old : { w: box.width, h: box.height }));
    };
    measure();
    if (typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(measure);
    observer.observe(stage);
    return () => observer.disconnect();
  }, []);

  // A new size or aspect ratio: keep the scale, recentre or re-clamp.
  useEffect(() => {
    setTransform((old) => constrain(old, viewport, base));
  }, [viewport, base]);

  const centre = useCallback(() => ({ x: viewport.w / 2, y: viewport.h / 2 }), [viewport]);
  const zoomBy = useCallback((factor, anchor) => {
    setTransform((old) => zoomAt(old, factor, anchor || centre(), viewport, base));
  }, [centre, viewport, base]);
  const zoomIn = useCallback(() => zoomBy(ZOOM_STEP), [zoomBy]);
  const zoomOut = useCallback(() => zoomBy(1 / ZOOM_STEP), [zoomBy]);
  const reset = useCallback(() => setTransform(fitTransform(viewport, base)), [viewport, base]);

  // Ctrl (or Cmd) + scroll zooms; a plain scroll still scrolls the page. This needs a listener that may call
  // preventDefault, which React's onWheel cannot (it is passive).
  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return undefined;
    const onWheel = (event) => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      const box = stage.getBoundingClientRect();
      const factor = Math.min(2, Math.max(0.5, Math.exp(-event.deltaY * 0.01)));
      zoomBy(factor, { x: event.clientX - box.left, y: event.clientY - box.top });
    };
    stage.addEventListener("wheel", onWheel, { passive: false });
    return () => stage.removeEventListener("wheel", onWheel);
  }, [zoomBy]);

  const local = (event) => {
    const box = stageRef.current.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top };
  };

  const handlers = {
    onPointerDown(event) {
      if (event.pointerType === "mouse" && event.button !== 0) return;
      stageRef.current.setPointerCapture?.(event.pointerId);
      pointers.current.set(event.pointerId, local(event));
      gesture.current = null;
      setDragging(true);
    },
    onPointerMove(event) {
      const before = pointers.current.get(event.pointerId);
      if (!before) return;
      const now = local(event);
      pointers.current.set(event.pointerId, now);
      if (pointers.current.size === 1) {
        setTransform((old) => panBy(old, now.x - before.x, now.y - before.y, viewport, base));
      } else if (pointers.current.size === 2) {
        const [a, b] = [...pointers.current.values()];
        const distance = Math.hypot(a.x - b.x, a.y - b.y);
        const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
        const last = gesture.current;
        if (last && last.distance > 0) {
          setTransform((old) => panBy(zoomAt(old, distance / last.distance, mid, viewport, base),
            mid.x - last.mid.x, mid.y - last.mid.y, viewport, base));
        }
        gesture.current = { distance, mid };
      }
    },
    onPointerUp(event) {
      pointers.current.delete(event.pointerId);
      stageRef.current.releasePointerCapture?.(event.pointerId);
      gesture.current = null;
      if (pointers.current.size === 0) setDragging(false);
    },
    onDoubleClick(event) {
      if (canZoomIn(transform)) zoomBy(2, local(event));
      else reset();
    },
    onKeyDown(event) {
      const move = { ArrowLeft: [KEY_PAN, 0], ArrowRight: [-KEY_PAN, 0], ArrowUp: [0, KEY_PAN], ArrowDown: [0, -KEY_PAN] }[event.key];
      if (move) {
        setTransform((old) => panBy(old, move[0], move[1], viewport, base));
      } else if (event.key === "+" || event.key === "=") {
        zoomIn();
      } else if (event.key === "-" || event.key === "_") {
        zoomOut();
      } else if (event.key === "0") {
        reset();
      } else {
        return;
      }
      event.preventDefault();
    },
  };
  handlers.onPointerCancel = handlers.onPointerUp;

  return {
    stageRef, base, transform, dragging, handlers, zoomIn, zoomOut, reset,
    percent: zoomPercent(transform), canIn: canZoomIn(transform), canOut: canZoomOut(transform),
  };
}
