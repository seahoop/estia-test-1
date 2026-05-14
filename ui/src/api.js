// api.js — Thin client for the Estia Capture FastAPI backend.

const BASE = import.meta.env.VITE_API_URL || "http://localhost:8000";

async function request(method, path, body) {
  const opts = {
    method,
    headers: { "Content-Type": "application/json" },
  };
  if (body !== undefined) {
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(`${BASE}${path}`, opts);
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = err.detail || detail;
    } catch {}
    throw new Error(detail);
  }
  return res.json();
}

// ── Session CRUD ──────────────────────────────────────────────────────────────

export function createSession(jobId) {
  return request("POST", "/api/sessions", { job_id: jobId });
}

export function getSession(sessionId) {
  return request("GET", `/api/sessions/${sessionId}`);
}

export function listSessions() {
  return request("GET", "/api/sessions");
}

// ── Session control ───────────────────────────────────────────────────────────

export function connectCamera(sessionId) {
  return request("POST", `/api/sessions/${sessionId}/connect`);
}

export function startRecording(sessionId) {
  return request("POST", `/api/sessions/${sessionId}/start`);
}

export function stopRecording(sessionId) {
  return request("POST", `/api/sessions/${sessionId}/stop`);
}

export function getStatus(sessionId) {
  return request("GET", `/api/sessions/${sessionId}/status`);
}

export function getClips(sessionId) {
  return request("GET", `/api/sessions/${sessionId}/clips`);
}

export function getProof(jobId) {
  return request("GET", `/api/jobs/${jobId}/proof`);
}
