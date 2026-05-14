import { useState, useEffect, useRef, useCallback } from 'react';

const POLL_MS = 5000;

// Polls GET /api/sessions/:sid/telemetry every 5 seconds while the session
// is in a state where the camera adapter is alive (connected / recording / pipeline).
// Returns null until the first response arrives.
export function useTelemetry(apiBase, sessionId, active) {
  const [telemetry, setTelemetry] = useState(null);
  const timerRef = useRef(null);

  const fetch_ = useCallback(async () => {
    if (!sessionId || !active) return;
    try {
      const res = await fetch(`${apiBase}/api/sessions/${sessionId}/telemetry`);
      if (res.ok) setTelemetry(await res.json());
    } catch {
      // transient — keep showing last known value
    }
  }, [apiBase, sessionId, active]);

  useEffect(() => {
    if (!sessionId || !active) {
      setTelemetry(null);
      return;
    }
    fetch_();
    timerRef.current = setInterval(fetch_, POLL_MS);
    return () => clearInterval(timerRef.current);
  }, [sessionId, active, fetch_]);

  return telemetry;
}
