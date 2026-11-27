import { useState } from "react";
import { sitePlanImageUrl } from "../../api/sitePlans.js";
import usePanZoom from "./usePanZoom.js";
import "./SitePlan.css";

/** One version of the site plan: the image, with pan and zoom, under an SVG layer for the plots.
 *
 *  The SVG has the plan's own coordinate system, viewBox "0 0 1 1" stretched over the image, so a plot's polygon is
 *  stored and drawn as numbers between 0 and 1 and lands on the same spot of the picture at any zoom and on any
 *  screen. The layer is empty for now: the regions that go in it arrive with the mapping phase.
 *
 *  The picture is loaded by the browser itself (<img src>), which sends the session cookie and revalidates with the
 *  ETag, so coming back to a plan costs a 304, not a download. */
export default function SitePlanViewer({ plan, estateName }) {
  const zoom = usePanZoom(plan.width / plan.height);
  const [imageState, setImageState] = useState("loading");     // loading, ready or failed
  const [attempt, setAttempt] = useState(0);
  const label = `Site plan of ${estateName}, version ${plan.version}`;
  const { base, transform } = zoom;
  const src = sitePlanImageUrl(plan.id) + (attempt ? `?retry=${attempt}` : "");

  return (
    <div className="siteplan-viewer">
      <div className="siteplan-toolbar" role="toolbar" aria-label="Site plan view controls">
        <button type="button" className="btn" aria-label="Zoom in" onClick={zoom.zoomIn} disabled={!zoom.canIn}>+</button>
        <button type="button" className="btn" aria-label="Zoom out" onClick={zoom.zoomOut} disabled={!zoom.canOut}>−</button>
        <button type="button" className="btn" onClick={zoom.reset} disabled={!zoom.canOut}>Reset view</button>
        <span className="siteplan-zoom muted small" role="status" aria-live="polite">{`Zoom ${zoom.percent}%`}</span>
      </div>
      <div
        ref={zoom.stageRef}
        className={`siteplan-stage${zoom.dragging ? " is-dragging" : ""}`}
        role="group"
        aria-label={`${label}. Plus and minus zoom, arrow keys move, zero resets.`}
        tabIndex={0}
        {...zoom.handlers}
      >
        <div
          className="siteplan-content"
          data-testid="siteplan-content"
          style={{ width: base.w, height: base.h, transform: `translate(${transform.x}px, ${transform.y}px) scale(${transform.scale})` }}
        >
          <img key={attempt} className="siteplan-image" src={src} alt={label} draggable={false}
            onLoad={() => setImageState("ready")} onError={() => setImageState("failed")} />
          <svg className="siteplan-overlay" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true" focusable="false">
            <g data-layer="regions" />
          </svg>
        </div>
        {imageState === "loading" ? <p className="siteplan-overlay-note muted" role="status">Loading the site plan…</p> : null}
        {imageState === "failed" ? (
          <div className="siteplan-overlay-note" role="alert">
            <p>The site plan image could not be loaded.</p>
            <button type="button" className="btn" onClick={() => { setImageState("loading"); setAttempt((n) => n + 1); }}>Try again</button>
          </div>
        ) : null}
      </div>
      <p className="muted small">Drag to move. Zoom with the buttons, pinch, or Ctrl and scroll.</p>
    </div>
  );
}
