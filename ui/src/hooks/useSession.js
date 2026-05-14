// useSession — React hook for driving a capture session through the API.

import { useState, useEffect, useRef, useCallback } from "react";
import * as api from "../api";

const POLL_INTERVAL_MS = 2000;

// States that are "in progress" and warrant polling
const POLLING_STATES = new Set([
  "stopping",
  "discovering_clips",
  "downloading",
  "queued_for_upload",
  "uploading",
]);

const TERMINAL_STATES = new Set(["complete", "failed"]);

export function useSession(jobId) {
  const [session, setSession] = useState(null);
  const [clips, setClips] = useState([]);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const pollRef = useRef(null);

  const clearError = useCallback(() => setError(null), []);

  // ── Polling ───────────────────────────────────────────────────────────────

  const startPolling = useCallback((sessionId) => {
    if (pollRef.current) return;
    pollRef.current = setInterval(async () => {
      try {
        const s = await api.getStatus(sessionId);
        setSession(s);
        if (TERMINAL_STATES.has(s.state) || !POLLING_STATES.has(s.state)) {
          stopPolling();
        }
        if (TERMINAL_STATES.has(s.state)) {
          const c = await api.getClips(sessionId);
          setClips(c);
        }
      } catch {
        // swallow poll errors — don't surface to user on every tick
      }
    }, POLL_INTERVAL_MS);
  }, []);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
  }, []);

  useEffect(() => () => stopPolling(), [stopPolling]);

  // ── Actions ───────────────────────────────────────────────────────────────

  const createAndConnect = useCallback(
    async () => {
      setLoading(true);
      setError(null);
      try {
        const s = await api.createSession(jobId);
        const connected = await api.connectCamera(s.session_id);
        setSession(connected);
        return connected;
      } catch (err) {
        setError(err.message);
        throw err;
      } finally {
        setLoading(false);
      }
    },
    [jobId]
  );

  const startRecording = useCallback(async () => {
    if (!session) return;
    setLoading(true);
    setError(null);
    try {
      const s = await api.startRecording(session.session_id);
      setSession(s);
      return s;
    } catch (err) {
      setError(err.message);
      throw err;
    } finally {
      setLoading(false);
    }
  }, [session]);

  const stopRecording = useCallback(async () => {
    if (!session) return;
    setLoading(true);
    setError(null);
    try {
      const s = await api.stopRecording(session.session_id);
      setSession(s);
      // Start polling while post-stop pipeline runs in the background
      startPolling(session.session_id);
      return s;
    } catch (err) {
      setError(err.message);
      throw err;
    } finally {
      setLoading(false);
    }
  }, [session, startPolling]);

  const reset = useCallback(() => {
    stopPolling();
    setSession(null);
    setClips([]);
    setError(null);
    setLoading(false);
  }, [stopPolling]);

  return {
    session,
    clips,
    error,
    loading,
    clearError,
    createAndConnect,
    startRecording,
    stopRecording,
    reset,
  };
}
