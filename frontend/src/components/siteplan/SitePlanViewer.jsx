import { useRef, useState } from "react";
import { sitePlanImageUrl } from "../../api/sitePlans.js";
import { centroid, clampUnit, MIN_CLICK_TRAVEL, pointsAttribute, roundCoordinate } from "../../utils/region.js";
import { screenToPlan } from "./panZoom.js";
import usePanZoom from "./usePanZoom.js";
import "./SitePlan.css";

const KEY_STEP = 0.002;                     // how far an arrow key moves a corner (a fraction of the plan)
const KEY_STEP_BIG = 0.01;

// A position on the plan (0 to 1) as a CSS percentage, without floating-point tails ("20%", not "19.999999999999996%").
const percent = (fraction) => `${Math.round(fraction * 1e6) / 1e4}%`;

/** One version of the site plan: the image, with pan and zoom, and on top of it the outlines of the plots.
 *
 *  Everything on the plan is in the plan's own coordinates, 0 to 1 from the top-left corner of the image, so an
 *  outline lands on the same spot of the picture at any zoom and on any screen. Outlines are SVG polygons in a
 *  viewBox of "0 0 1 1" stretched over the image. Plot numbers and the corner handles are HTML placed by percentage
 *  and shrunk by the zoom (--zoom), so they stay the same size on screen while the plan zooms beneath them.
 *
 *  The editor's state is passed in (`editor`) and its actions come back as callbacks; this component draws and
 *  reports, and decides nothing about saving.
 *
 *  Props: plan, estateName; regions [{id, plot, plot_number, points, revision}]; selectedId; showLabels; editor
 *  ({mode, regionId, points, activeVertex}, see regionEditor.js); and the callbacks onPlanClick(point),
 *  onVertexMove(index, point), onVertexInsert(index), onVertexRemove(index), onActiveVertex(index).
 *
 *  Optional, for the plot status overlay: `statusOf(region)` returns the state to draw the outline in (available,
 *  sold, part_paid, fully_paid or unknown; see utils/sitePlanStatus.js); without it the outlines are drawn as before.
 *  `selectedKind` says what `selectedId` means: an outline being edited ("outline", the default) or the plot whose
 *  details are open ("plot"). */
export default function SitePlanViewer({
  plan, estateName, regions = [], selectedId = null, showLabels = true, editor = null,
  onPlanClick, onVertexMove, onVertexInsert, onVertexRemove, onActiveVertex,
  statusOf = null, selectedKind = "outline",
}) {
  const zoom = usePanZoom(plan.width / plan.height);
  const [imageState, setImageState] = useState("loading");     // loading, ready or failed
  const [attempt, setAttempt] = useState(0);
  const press = useRef(null);                                  // the press in progress: where, how far it travelled
  const down = useRef(new Set());                              // pointers currently down (two means a pinch)
  const label = `Site plan of ${estateName}, version ${plan.version}`;
  const { base, transform } = zoom;
  const src = sitePlanImageUrl(plan.id) + (attempt ? `?retry=${attempt}` : "");
  const drawing = editor?.mode === "drawing";
  const editing = editor?.mode === "editing";

  // A point on the screen as a point on the plan. `clamp` keeps a dragged corner on the plan; without it a point
  // off the plan is null (a click beside the picture is not a click on it).
  const toPlan = (clientX, clientY, clamp = false) => {
    const stage = zoom.stageRef.current;
    if (!stage || !base.w) return null;
    const box = stage.getBoundingClientRect();
    const pixel = { x: clientX - box.left, y: clientY - box.top };
    if (!clamp) return screenToPlan(pixel, transform, base);
    return [
      clampUnit((pixel.x - transform.x) / (base.w * transform.scale)),
      clampUnit((pixel.y - transform.y) / (base.h * transform.scale)),
    ];
  };

  const handlers = {
    ...zoom.handlers,
    onPointerDown(event) {
      down.current.add(event.pointerId);
      press.current = down.current.size === 1 ? { x: event.clientX, y: event.clientY, travel: 0 } : null;
      zoom.handlers.onPointerDown(event);
    },
    onPointerMove(event) {
      if (press.current) {
        press.current.travel = Math.max(press.current.travel, Math.hypot(event.clientX - press.current.x, event.clientY - press.current.y));
      }
      zoom.handlers.onPointerMove(event);
    },
    onPointerUp(event) {
      const finished = press.current;
      press.current = null;
      down.current.delete(event.pointerId);
      zoom.handlers.onPointerUp(event);
      if (finished && finished.travel < MIN_CLICK_TRAVEL && onPlanClick) {
        const point = toPlan(event.clientX, event.clientY);
        if (point) onPlanClick([point.x, point.y]);
      }
    },
    onPointerCancel(event) {
      press.current = null;
      down.current.delete(event.pointerId);
      zoom.handlers.onPointerCancel(event);
    },
    // Two quick clicks are two corners when drawing, not a zoom.
    onDoubleClick: drawing ? undefined : zoom.handlers.onDoubleClick,
  };

  const shown = regions.filter((r) => !(editing && r.id === editor.regionId));
  const corners = editor?.points || [];
  const selectedClass = selectedKind === "plot" ? " is-plot-selected" : " is-selected";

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
        className={`siteplan-stage${zoom.dragging ? " is-dragging" : ""}${drawing ? " is-drawing" : ""}`}
        role="group"
        aria-label={`${label}. Plus and minus zoom, arrow keys move, zero resets.`}
        tabIndex={0}
        {...handlers}
      >
        <div
          className="siteplan-content"
          data-testid="siteplan-content"
          style={{
            width: base.w, height: base.h, "--zoom": transform.scale,
            transform: `translate(${transform.x}px, ${transform.y}px) scale(${transform.scale})`,
          }}
        >
          <img key={attempt} className="siteplan-image" src={src} alt={label} draggable={false}
            onLoad={() => setImageState("ready")} onError={() => setImageState("failed")} />
          <svg className="siteplan-overlay" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true" focusable="false">
            <g data-layer="regions">
              {shown.map((region) => (
                <polygon key={region.id} data-region-id={region.id} points={pointsAttribute(region.points)}
                  data-status={statusOf ? statusOf(region) : undefined}
                  className={`siteplan-region${statusOf ? ` status-${statusOf(region)}` : ""}${region.id === selectedId ? selectedClass : ""}`} />
              ))}
              {editing ? <polygon data-testid="editing-outline" points={pointsAttribute(corners)} className="siteplan-region is-editing" /> : null}
            </g>
            <g data-layer="draft">
              {drawing && corners.length >= 3 ? <polygon data-testid="draft-outline" points={pointsAttribute(corners)} className="siteplan-draft is-closed" /> : null}
              {drawing && corners.length === 2 ? <polyline data-testid="draft-line" points={pointsAttribute(corners)} className="siteplan-draft" /> : null}
            </g>
          </svg>

          {showLabels ? shown.map((region) => {
            const [x, y] = centroid(region.points);
            return (
              <span key={region.id} aria-hidden="true" data-label-for={region.id}
                className={`siteplan-label${region.id === selectedId ? selectedClass : ""}`}
                style={{ left: percent(x), top: percent(y) }}>{region.plot_number}</span>
            );
          }) : null}

          {drawing ? corners.map(([x, y], i) => (
            <span key={`dot-${i}`} aria-hidden="true" className="siteplan-dot" data-testid="draft-corner"
              style={{ left: percent(x), top: percent(y) }} />
          )) : null}

          {editing ? (
            <>
              {corners.map((point, i) => {
                const [nx, ny] = corners[(i + 1) % corners.length];
                return (
                  <button key={`add-${i}`} type="button" className="siteplan-add" data-testid="add-corner"
                    aria-label={`Add a corner between corner ${i + 1} and corner ${((i + 1) % corners.length) + 1}`}
                    style={{ left: percent((point[0] + nx) / 2), top: percent((point[1] + ny) / 2) }}
                    onPointerDown={(e) => e.stopPropagation()} onClick={() => onVertexInsert?.(i)}>+</button>
                );
              })}
              {corners.map((point, i) => (
                <Handle key={`corner-${i}`} index={i} count={corners.length} point={point}
                  active={editor.activeVertex === i} toPlan={toPlan}
                  onMove={onVertexMove} onRemove={onVertexRemove} onActive={onActiveVertex} />
              ))}
            </>
          ) : null}
        </div>
        {imageState === "loading" ? <p className="siteplan-overlay-note muted" role="status">Loading the site plan…</p> : null}
        {imageState === "failed" ? (
          <div className="siteplan-overlay-note" role="alert">
            <p>The site plan image could not be loaded.</p>
            <button type="button" className="btn" onClick={() => { setImageState("loading"); setAttempt((n) => n + 1); }}>Try again</button>
          </div>
        ) : null}
      </div>
      <p className="muted small">
        {drawing ? "Click the plan to place each corner."
          : "Drag to move. Zoom with the buttons, pinch, or Ctrl and scroll."}
      </p>
    </div>
  );
}

/** One corner of the outline being edited: drag it, or focus it and use the arrow keys (Shift for bigger steps);
 *  Delete takes it away. Pressing it must not pan the plan underneath, so its events stop here. */
function Handle({ index, count, point, active, toPlan, onMove, onRemove, onActive }) {
  const dragging = useRef(false);
  const stop = (event) => event.stopPropagation();
  return (
    <button
      type="button"
      className={`siteplan-handle${active ? " is-active" : ""}`}
      data-testid="corner-handle"
      aria-label={`Corner ${index + 1} of ${count}. Drag it, or use the arrow keys to move it. Delete removes it.`}
      style={{ left: percent(point[0]), top: percent(point[1]) }}
      onPointerDown={(event) => {
        stop(event);
        dragging.current = true;
        event.currentTarget.setPointerCapture?.(event.pointerId);
        onActive?.(index);
      }}
      onPointerMove={(event) => {
        if (!dragging.current) return;
        stop(event);
        onMove?.(index, toPlan(event.clientX, event.clientY, true));
      }}
      onPointerUp={(event) => { stop(event); dragging.current = false; event.currentTarget.releasePointerCapture?.(event.pointerId); }}
      onPointerCancel={(event) => { stop(event); dragging.current = false; }}
      onFocus={() => onActive?.(index)}
      onKeyDown={(event) => {
        const step = event.shiftKey ? KEY_STEP_BIG : KEY_STEP;
        const move = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
        if (move) onMove?.(index, [roundCoordinate(point[0] + move[0]), roundCoordinate(point[1] + move[1])]);
        else if (event.key === "Delete" || event.key === "Backspace") onRemove?.(index);
        else return;
        event.preventDefault();
        event.stopPropagation();                                   // the stage must not also pan or zoom
      }}
    />
  );
}
