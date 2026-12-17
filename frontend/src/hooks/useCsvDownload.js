import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client.js";
import { saveBlob } from "../utils/download.js";

const IDLE = { busy: false, error: null, saved: null };

/** One CSV download at a time. `start(path, params, fallbackName)` asks the API for the file through the same
 *  authenticated client as every other call, saves it under the name the server chose (or `fallbackName` when the server
 *  sent none), and never navigates. A second call while one is running is ignored, including one made in the same
 *  instant (the ref is set before anything is awaited), so a double click cannot start two downloads. State:
 *  `busy`, `error` (an ApiError or Error) and `saved` (the file name). `reset()` clears a finished result, never a
 *  running one. */
export function useCsvDownload() {
  const [state, setState] = useState(IDLE);
  const running = useRef(false);
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; };
  }, []);

  const start = useCallback(async (path, params, fallbackName) => {
    if (running.current) return;
    running.current = true;
    setState({ busy: true, error: null, saved: null });
    try {
      const { blob, filename } = await api.download(path, params);
      const name = filename || fallbackName;
      saveBlob(name, blob);
      if (alive.current) setState({ busy: false, error: null, saved: name });
    } catch (error) {
      if (alive.current) setState({ busy: false, error, saved: null });
    } finally {
      running.current = false;
    }
  }, []);

  const reset = useCallback(() => {
    if (!running.current) setState((current) => (current.error || current.saved ? IDLE : current));
  }, []);

  return { ...state, start, reset };
}
