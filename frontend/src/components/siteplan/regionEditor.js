// The state of the outline editor, as a plain reducer: what the person is doing, and the corners they are working on.
//
//   idle      nothing in progress. An outline may be selected.
//   drawing   placing the corners of a new outline for one plot, one click at a time.
//   editing   moving, adding and removing the corners of an existing outline. The revision the person started from is
//             kept: it is what the save is checked against.
//
// Saving, removing and moving go to the server (useRegionActions.js); this holds only what is on the screen.
import { insertVertex, moveVertex, removeVertex } from "../../utils/region.js";

export const initialEditor = { mode: "idle", selectedId: null, plotId: null, regionId: null, revision: null, points: [], activeVertex: null };

export function editorReducer(state, action, { maxVertices = 64 } = {}) {
  switch (action.type) {
    case "select":
      return state.mode === "idle" ? { ...state, selectedId: action.id } : state;
    case "start-draw":
      return { ...initialEditor, mode: "drawing", plotId: action.plotId };
    case "add-point":
      if (state.mode !== "drawing" || state.points.length >= maxVertices) return state;
      return { ...state, points: [...state.points, action.point] };
    case "undo-point":
      return state.mode === "drawing" ? { ...state, points: state.points.slice(0, -1) } : state;
    case "start-edit":
      return {
        ...initialEditor, mode: "editing", selectedId: action.region.id, regionId: action.region.id,
        revision: action.region.revision, plotId: action.region.plot, points: action.region.points.map((p) => [...p]),
      };
    case "move-vertex":
      return state.mode === "editing" ? { ...state, points: moveVertex(state.points, action.index, action.point), activeVertex: action.index } : state;
    case "insert-vertex":
      if (state.mode !== "editing" || state.points.length >= maxVertices) return state;
      return { ...state, points: insertVertex(state.points, action.index), activeVertex: action.index + 1 };
    case "remove-vertex": {
      if (state.mode !== "editing") return state;
      const points = removeVertex(state.points, action.index);
      return points === state.points ? state : { ...state, points, activeVertex: null };
    }
    case "active-vertex":
      return state.mode === "editing" ? { ...state, activeVertex: action.index } : state;
    case "cancel":
      // Drawing is abandoned; editing goes back to the outline as it was saved, still selected.
      return state.mode === "editing" ? { ...initialEditor, selectedId: state.selectedId } : { ...initialEditor };
    case "reset":
      return initialEditor;
    default:
      return state;
  }
}
