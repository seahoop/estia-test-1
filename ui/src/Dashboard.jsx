import { useState, useEffect, useRef, useCallback } from 'react';
import { Loader2 } from 'lucide-react';
import { useStartupAudio } from './hooks/useStartupAudio';
import { useTelemetry }    from './hooks/useTelemetry';

// ─── Constants ────────────────────────────────────────────────────────────────

const API_BASE          = import.meta.env.VITE_API_URL || 'http://localhost:8000';
const POLL_MS           = 2000;
const DESIGNATED_CAMERA = 'GoPro 3073';
const DESIGNATED_BLE_ID = 'B07677CA-3AEF-AA80-4C4E-B91A8EF5C7BB';

const PIPELINE_STATES = new Set([
  'stopping', 'discovering_clips', 'downloading', 'queued_for_upload', 'uploading',
]);
const TERMINAL_STATES = new Set(['complete', 'failed']);

const AUTO_STATES = new Set([
  'stopping', 'discovering_clips', 'downloading', 'queued_for_upload', 'uploading', 'complete',
]);

const STATE_LABEL = {
  created:           'Initialized',
  connecting:        'Connecting…',
  connected:         'Camera Online',
  recording:         'Recording',
  stopping:          'Stopping…',
  discovering_clips: 'Discovering Clips…',
  downloading:       'Downloading…',
  queued_for_upload: 'Queued for Upload',
  uploading:         'Uploading…',
  complete:          'Complete',
  failed:            'Failed',
};

const STATE_ORDER = [
  'created', 'connecting', 'connected', 'recording', 'stopping',
  'discovering_clips', 'downloading', 'queued_for_upload', 'uploading', 'complete', 'failed',
];

const PIPELINE_STEPS = [
  { key: 'connected',         label: 'Camera Connected'  },
  { key: 'recording',         label: 'Recording Started' },
  { key: 'stopping',          label: 'Recording Stopped' },
  { key: 'discovering_clips', label: 'Clips Discovered'  },
  { key: 'downloading',       label: 'Clips Downloaded'  },
  { key: 'queued_for_upload', label: 'Queued for Upload' },
  { key: 'uploading',         label: 'Uploading'         },
  { key: 'complete',          label: 'Complete'          },
];

// ─── API helpers ──────────────────────────────────────────────────────────────

async function apiFetch(method, path, body) {
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers: { 'Content-Type': 'application/json' },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  if (!res.ok) {
    let message = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      if (body.detail && typeof body.detail === 'object' && body.detail.message) {
        // Structured 503 from BLE failure — join instructions into the message
        const instrs = (body.detail.instructions || []).map((s, i) => `${i + 1}. ${s}`).join('\n');
        message = body.detail.message + (instrs ? '\n\n' + instrs : '');
      } else {
        message = body.detail || message;
      }
    } catch {}
    throw new Error(message);
  }
  return res.json();
}

const api = {
  health:        ()         => apiFetch('GET',  '/api/health'),
  createSession: (jobId)    => apiFetch('POST', '/api/sessions', { job_id: jobId }),
  connect:       (sid)      => apiFetch('POST', `/api/sessions/${sid}/connect`),
  start:         (sid)      => apiFetch('POST', `/api/sessions/${sid}/start`),
  stop:          (sid)      => apiFetch('POST', `/api/sessions/${sid}/stop`),
  status:        (sid)      => apiFetch('GET',  `/api/sessions/${sid}/status`),
  clips:         (sid)      => apiFetch('GET',  `/api/sessions/${sid}/clips`),
  sessions:      ()         => apiFetch('GET',  '/api/sessions'),
};

// ─── Error diagnosis ──────────────────────────────────────────────────────────

function diagnoseError(msg) {
  if (!msg) return null;
  if (/not found|ble scan|no device/i.test(msg)) return {
    code: 'CAMERA_NOT_FOUND',
    title: 'Camera not detected on Bluetooth',
    steps: [
      `Power on ${DESIGNATED_CAMERA} — hold the Mode button until the screen turns on`,
      'Keep the camera within 3 m of this Mac',
      'Enable Bluetooth: Apple menu → System Settings → Bluetooth',
      'Close GoPro Quik app if open — it holds the BLE connection slot',
    ],
  };
  if (/timeout|timed out/i.test(msg)) return {
    code: 'BLE_TIMEOUT',
    title: 'Bluetooth connection timed out',
    steps: [
      'Power cycle the GoPro — hold Mode 3 s to turn off, then power back on',
      `Open Bluetooth preferences and remove ${DESIGNATED_CAMERA} from known devices`,
      'Ensure no phone or tablet is currently paired to the camera',
      'Retry — first connection after power-on sometimes needs two attempts',
    ],
  };
  if (/wifi|network|networksetup/i.test(msg)) return {
    code: 'WIFI_JOIN_FAILED',
    title: 'Failed to join camera WiFi AP',
    steps: [
      'Wait 5 s after BLE pairs — the GoPro AP can be slow to start',
      'Confirm Mac WiFi is enabled and not in Airplane mode',
      'Disconnect from any active VPN before retrying',
      'Verify SSID and password in capture/adapters/gopro.py',
    ],
  };
  if (/battery|overheating|overheat|sd card|sd free|preflight/i.test(msg)) return {
    code: 'PREFLIGHT_FAILED',
    title: 'Camera preflight check failed',
    steps: [
      'Charge battery — minimum 20% required to begin recording',
      'Insert SD card and verify free space is greater than 4 GB',
      'Allow camera to cool down if it has been recording recently',
      'Hard reset: hold Mode and Shutter simultaneously for 10 s',
    ],
  };
  return {
    code: 'CONNECTION_FAILED',
    title: 'Connection failed',
    steps: [
      'Confirm the capture service is running on localhost:8000',
      'Power cycle the GoPro camera',
      'Toggle Bluetooth off and on in Mac System Settings',
      'Check the event log and terminal output for more detail',
    ],
  };
}

// ─── Primitive visual components ──────────────────────────────────────────────

function StatusBar({ status }) {
  const color = {
    ok:     'bg-emerald-500',
    error:  'bg-red-600',
    warn:   'bg-amber-500',
    active: 'bg-blue-500',
    idle:   'bg-zinc-800',
  }[status] || 'bg-zinc-800';
  return <div className={`h-[2px] w-full ${color}`} />;
}

function FieldLabel({ children }) {
  return (
    <p className="text-[9px] tracking-[0.22em] text-zinc-700 font-mono uppercase">
      {children}
    </p>
  );
}

function CmdButton({ label, onClick, disabled, loading = false, variant = 'default', full = false }) {
  const base = `
    inline-flex items-center justify-center gap-2 px-5 py-2.5
    text-[9px] tracking-[0.2em] uppercase font-mono border
    transition-colors disabled:cursor-not-allowed
    ${full ? 'w-full' : ''}
  `;
  const v = {
    default: 'border-zinc-700 text-zinc-400 hover:border-zinc-400 hover:text-white disabled:border-zinc-800 disabled:text-zinc-700',
    primary: 'border-zinc-400 text-white hover:border-white hover:bg-white hover:text-black disabled:border-zinc-800 disabled:text-zinc-700',
    danger:  'border-red-900  text-red-500  hover:border-red-600  hover:text-red-300 disabled:border-zinc-800 disabled:text-zinc-700',
    ghost:   'border-transparent text-zinc-600 hover:text-zinc-400 disabled:text-zinc-800',
  }[variant];
  return (
    <button onClick={onClick} disabled={disabled || loading} className={`${base} ${v}`}>
      {loading && <Loader2 className="w-3 h-3 animate-spin" />}
      {loading ? 'WORKING…' : label}
    </button>
  );
}

// Error panel with diagnosis code, human title, raw message, and numbered fix steps
function ErrorPanel({ error, onDismiss, onRetry }) {
  const diag = diagnoseError(error);
  if (!diag) return null;
  return (
    <div className="border border-[#3a1a1a] bg-[#0e0808]">
      {/* Header row */}
      <div className="px-5 py-3 border-b border-[#3a1a1a] flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="w-1.5 h-1.5 rounded-full bg-red-600 flex-shrink-0" />
          <span className="text-[9px] tracking-[0.22em] text-red-500 font-mono">{diag.code}</span>
        </div>
        <button
          onClick={onDismiss}
          className="text-[8px] text-zinc-700 hover:text-zinc-500 font-mono tracking-widest transition-colors"
        >
          DISMISS
        </button>
      </div>

      {/* Title + raw error */}
      <div className="px-5 pt-4 pb-4 border-b border-[#2a1212]">
        <p className="text-sm font-bold text-red-400 mb-2">{diag.title}</p>
        <p className="text-[10px] font-mono text-red-400/50 leading-relaxed break-all">{error}</p>
      </div>

      {/* Numbered remediation steps */}
      <div className="p-5">
        <p className="text-[8px] tracking-[0.22em] text-zinc-700 font-mono mb-4">REMEDIATION STEPS</p>
        <div>
          {diag.steps.map((step, i) => (
            <div
              key={i}
              className={`flex items-start gap-4 py-2.5 ${i < diag.steps.length - 1 ? 'border-b border-[#1e1e1e]' : ''}`}
            >
              <span className="text-[8px] text-zinc-800 font-mono w-4 flex-shrink-0 mt-0.5">
                {String(i + 1).padStart(2, '0')}
              </span>
              <span className="w-2 h-2 border border-red-900/40 flex-shrink-0 mt-[3px]" />
              <span className="text-[10px] font-mono text-zinc-500 leading-relaxed">{step}</span>
            </div>
          ))}
        </div>
      </div>

      {onRetry && (
        <div className="px-5 pb-5 pt-1">
          <CmdButton label="RETRY CONNECTION" onClick={onRetry} full />
        </div>
      )}
    </div>
  );
}

// Formats a duration in seconds to MM:SS
function fmtDuration(s) {
  if (s < 0) return '—';
  const m = Math.floor(s / 60);
  const sec = s % 60;
  return `${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`;
}

// Formats MB as "X.X GB" or "X MB"
function fmtStorage(mb) {
  if (mb < 0) return '—';
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
  return `${mb} MB`;
}

// Live camera telemetry monitoring panel — refreshes every 5 s
function TelemetryMonitor({ telemetry }) {
  if (!telemetry) {
    return (
      <div className="border border-[#1e1e1e] bg-[#0d0d0d]">
        <div className="px-5 py-3 border-b border-[#1e1e1e] flex items-center gap-3">
          <Loader2 className="w-2.5 h-2.5 animate-spin text-zinc-700" />
          <span className="text-[9px] tracking-[0.22em] text-zinc-700 font-mono">CAMERA MONITOR — AWAITING DATA</span>
        </div>
      </div>
    );
  }

  if (!telemetry.connected) {
    return (
      <div className="border border-[#1e1e1e] bg-[#0d0d0d]">
        <div className="px-5 py-3 border-b border-[#1e1e1e] flex items-center gap-3">
          <span className="w-1.5 h-1.5 rounded-full bg-zinc-700 flex-shrink-0" />
          <span className="text-[9px] tracking-[0.22em] text-zinc-700 font-mono">CAMERA MONITOR — DISCONNECTED</span>
        </div>
      </div>
    );
  }

  const battColor =
    telemetry.battery_pct < 0   ? 'text-zinc-600' :
    telemetry.battery_pct <= 20 ? 'text-red-400'  :
    telemetry.battery_pct <= 40 ? 'text-amber-400':
                                   'text-emerald-400';

  const battBarWidth =
    telemetry.battery_pct < 0 ? 0 : Math.min(100, telemetry.battery_pct);

  const battBarColor =
    telemetry.battery_pct <= 20 ? 'bg-red-500'   :
    telemetry.battery_pct <= 40 ? 'bg-amber-500' :
                                   'bg-emerald-500';

  const stats = [
    {
      label: 'BATTERY',
      value: telemetry.battery_pct >= 0 ? `${telemetry.battery_pct}%` : '—',
      valueClass: battColor,
      extra: (
        <div className="mt-2 h-[2px] w-full bg-[#1e1e1e]">
          <div
            className={`h-full transition-all duration-700 ${battBarColor}`}
            style={{ width: `${battBarWidth}%` }}
          />
        </div>
      ),
    },
    {
      label: 'STATUS',
      value: telemetry.encoding ? 'RECORDING' : telemetry.busy ? 'BUSY' : 'STANDBY',
      valueClass:
        telemetry.encoding ? 'text-red-400' :
        telemetry.busy     ? 'text-blue-400' :
                              'text-zinc-500',
    },
    {
      label: 'THERMAL',
      value: telemetry.overheating ? 'OVERHEATING' : 'NOMINAL',
      valueClass: telemetry.overheating ? 'text-red-400 animate-pulse' : 'text-emerald-500',
    },
    {
      label: 'REC DURATION',
      value: fmtDuration(telemetry.recording_duration_s),
      valueClass: telemetry.encoding ? 'text-red-400' : 'text-zinc-500',
    },
    {
      label: 'SD FREE',
      value: fmtStorage(telemetry.sd_free_mb),
      valueClass: telemetry.sd_free_mb >= 0 && telemetry.sd_free_mb < 2048
        ? 'text-amber-400'
        : 'text-zinc-400',
    },
    {
      label: 'TIME REMAINING',
      value: telemetry.remaining_video_s >= 0
        ? fmtDuration(telemetry.remaining_video_s)
        : '—',
      valueClass: telemetry.remaining_video_s >= 0 && telemetry.remaining_video_s < 300
        ? 'text-amber-400'
        : 'text-zinc-400',
    },
  ];

  return (
    <div className="border border-[#1e1e1e] bg-[#0d0d0d]">
      {/* Header */}
      <div className="px-5 py-3 border-b border-[#1e1e1e] flex items-center justify-between">
        <div className="flex items-center gap-3">
          <span className="w-1.5 h-1.5 rounded-full bg-emerald-600 flex-shrink-0 animate-pulse" />
          <span className="text-[9px] tracking-[0.22em] text-zinc-500 font-mono">CAMERA MONITOR</span>
        </div>
        <span className="text-[8px] tracking-[0.18em] text-zinc-700 font-mono">LIVE · 5 s REFRESH</span>
      </div>

      {/* Stats grid */}
      <div className="grid grid-cols-6 divide-x divide-[#1a1a1a]">
        {stats.map(({ label, value, valueClass, extra }) => (
          <div key={label} className="p-4">
            <p className="text-[7px] tracking-[0.25em] text-zinc-700 font-mono mb-2">{label}</p>
            <p className={`text-sm font-bold font-mono leading-none ${valueClass}`}>{value}</p>
            {extra}
          </div>
        ))}
      </div>
    </div>
  );
}

function MissionPipeline({ state }) {
  const stateIdx = STATE_ORDER.indexOf(state);
  return (
    <div>
      {PIPELINE_STEPS.map((step, i) => {
        const stepIdx = STATE_ORDER.indexOf(step.key);
        const done    = (stateIdx > stepIdx) || state === 'complete';
        const active  = stateIdx === stepIdx;
        const failed  = state === 'failed' && active;
        const isLast  = i === PIPELINE_STEPS.length - 1;

        return (
          <div key={step.key}>
            <div className="flex items-center gap-4 py-2">
              <div className="w-20 text-right flex-shrink-0">
                {done ? (
                  <span className="text-[8px] tracking-[0.15em] text-emerald-500 font-mono">DONE</span>
                ) : failed ? (
                  <span className="text-[8px] tracking-[0.15em] text-red-500 font-mono">FAIL</span>
                ) : active ? (
                  <span className="text-[8px] tracking-[0.15em] text-blue-400 font-mono flex items-center justify-end gap-1">
                    <Loader2 className="w-2.5 h-2.5 animate-spin" /> RUN
                  </span>
                ) : (
                  <span className="text-[8px] text-zinc-800 font-mono">WAIT</span>
                )}
              </div>
              <div className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
                done   ? 'bg-emerald-500' :
                failed ? 'bg-red-500'     :
                active ? 'bg-blue-400'    :
                         'bg-zinc-800'
              }`} />
              <span className={`text-[10px] font-mono tracking-wide ${
                done   ? 'text-zinc-400' :
                active ? 'text-white'    :
                failed ? 'text-red-400'  :
                         'text-zinc-700'
              }`}>
                {step.label.toUpperCase()}
              </span>
            </div>
            {!isLast && <div className="ml-[104px] w-px h-3 bg-[#1e1e1e]" />}
          </div>
        );
      })}
    </div>
  );
}

function EventLog({ entries }) {
  const ref = useRef(null);
  useEffect(() => {
    if (ref.current) ref.current.scrollTop = ref.current.scrollHeight;
  }, [entries]);

  return (
    <div
      ref={ref}
      className="h-40 overflow-y-auto bg-black border border-[#1a1a1a] p-3 font-mono text-[10px] space-y-1"
    >
      {entries.length === 0 ? (
        <span className="text-zinc-800">// awaiting events</span>
      ) : (
        entries.map((e, i) => (
          <div key={i} className="flex gap-3 leading-relaxed">
            <span className="text-zinc-700 flex-shrink-0">{e.time}</span>
            <span className={
              e.level === 'error' ? 'text-red-400'   :
              e.level === 'warn'  ? 'text-amber-500' :
                                    'text-zinc-500'
            }>
              {e.msg}
            </span>
          </div>
        ))
      )}
    </div>
  );
}

// ─── Main dashboard ───────────────────────────────────────────────────────────

export default function Dashboard() {
  const { audioStatus, play: playAudio } = useStartupAudio();

  const [serviceOnline, setServiceOnline] = useState(null);
  const [session, setSession]             = useState(null);
  const [clips, setClips]                 = useState([]);
  const [error, setError]                 = useState(null);
  const [loading, setLoading]             = useState(false);
  const [connectElapsed, setConnectElapsed] = useState(0);

  const [log, setLog]                     = useState([]);
  const connectTimerRef                   = useRef(null);

  // Telemetry is live when a session exists and the camera adapter is active
  const telemetryActive = Boolean(
    session && ['connected', 'recording', 'stopping', 'discovering_clips', 'downloading'].includes(session.state)
  );
  const telemetry = useTelemetry(API_BASE, session?.session_id ?? null, telemetryActive);

  const addLog = useCallback((msg, level = 'info') => {
    const time = new Date().toLocaleTimeString('en-US', { hour12: false });
    setLog(prev => [...prev.slice(-99), { time, msg, level }]);
  }, []);

  const pollRef = useRef(null);

  // Health check on mount — resume any in-progress session
  useEffect(() => {
    let cancelled = false;
    async function check() {
      try {
        await api.health();
        if (!cancelled) {
          setServiceOnline(true);
          addLog('Capture service connected.');
          const sessions = await api.sessions();
          const active = sessions.find(s => !TERMINAL_STATES.has(s.state));
          if (active && !cancelled) {
            setSession(active);
            addLog(`Resumed session ${active.session_id.slice(0, 8)} (${active.state}).`);
            if (PIPELINE_STATES.has(active.state)) startPoll(active.session_id);
          }
        }
      } catch {
        if (!cancelled) {
          setServiceOnline(false);
          addLog('Capture service unreachable.', 'warn');
        }
      }
    }
    check();
    return () => { cancelled = true; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const stopPoll = useCallback(() => {
    if (pollRef.current) { clearInterval(pollRef.current); pollRef.current = null; }
  }, []);

  const lastLoggedStateRef = useRef(null);

  const startPoll = useCallback((sid) => {
    if (pollRef.current) return;
    lastLoggedStateRef.current = null;
    pollRef.current = setInterval(async () => {
      try {
        const s = await api.status(sid);
        setSession(s);

        // Log each state transition once
        if (s.state !== lastLoggedStateRef.current) {
          lastLoggedStateRef.current = s.state;
          const stateMessages = {
            discovering_clips: '  Pipeline: encoding done — discovering new clips…',
            downloading:       '  Pipeline: clips discovered — downloading to disk…',
            queued_for_upload: '  Pipeline: download complete — queued for upload…',
            uploading:         '  Pipeline: uploading clips…',
            complete:          null, // handled below
            failed:            null, // handled below
          };
          if (stateMessages[s.state]) addLog(stateMessages[s.state]);
        }

        if (TERMINAL_STATES.has(s.state) || !PIPELINE_STATES.has(s.state)) stopPoll();
        if (s.state === 'complete') {
          const c = await api.clips(sid);
          setClips(c);
          addLog(`✓ Pipeline complete — ${c.length} clip(s) synced.`);
        }
        if (s.state === 'failed') {
          addLog(`✗ Pipeline failed: ${s.error_message || 'unknown error'}`, 'error');
        }
      } catch { /* swallow transient poll errors */ }
    }, POLL_MS);
  }, [stopPoll, addLog]);

  useEffect(() => () => stopPoll(), [stopPoll]);

  // ── Actions ───────────────────────────────────────────────────────────────────

  // One-click connect: creates session then immediately connects to camera
  const handleOneClickConnect = useCallback(async () => {
    setLoading(true); setError(null); setConnectElapsed(0);

    const startTs = Date.now();
    clearInterval(connectTimerRef.current);
    connectTimerRef.current = setInterval(() => {
      setConnectElapsed(Math.floor((Date.now() - startTs) / 1000));
    }, 1000);

    try {
      const jobId = `JOB-${Date.now().toString(36).toUpperCase()}`;
      addLog(`Creating session — job ${jobId}`);
      const s = await api.createSession(jobId);
      setSession(s); setClips([]);
      addLog(`Session ${s.session_id.slice(0, 8)} created — starting BLE connect…`);
      const s2 = await api.connect(s.session_id);
      setSession(s2);
      addLog(`✓ Connected: ${s2.camera_model || DESIGNATED_CAMERA}  battery=${s2.battery_pct_start ?? '?'}%  SD=${s2.sd_free_mb_start != null ? Math.round(s2.sd_free_mb_start / 1024) + ' GB' : '?'}`);
    } catch (e) {
      setError(e.message);
      setSession(null);
      addLog(`✗ Connection failed: ${e.message}`, 'error');
    } finally {
      clearInterval(connectTimerRef.current);
      connectTimerRef.current = null;
      setConnectElapsed(0);
      setLoading(false);
    }
  }, [addLog]); // eslint-disable-line react-hooks/exhaustive-deps

  // Connect an already-created session (used when session.state === 'created')
  const handleConnect = useCallback(async () => {
    if (!session) return;
    setLoading(true); setError(null);
    try {
      addLog('Connecting to camera…');
      const s2 = await api.connect(session.session_id);
      setSession(s2);
      addLog(`Connected: ${s2.camera_model || DESIGNATED_CAMERA} — battery ${s2.battery_pct_start ?? '?'}%`);
    } catch (e) {
      setError(e.message);
      addLog(`Connect failed: ${e.message}`, 'error');
    } finally {
      setLoading(false);
    }
  }, [session, addLog]);

  const handleStart = useCallback(async () => {
    if (!session) return;
    setLoading(true); setError(null);
    try {
      addLog('▶ Sending shutter ON to camera…');
      const s = await api.start(session.session_id);
      setSession(s);
      addLog('✓ Recording started — camera is capturing.');
    } catch (e) { setError(e.message); addLog(`✗ Start failed: ${e.message}`, 'error'); }
    finally { setLoading(false); }
  }, [session, addLog]);

  const handleStop = useCallback(async () => {
    if (!session) return;
    setLoading(true); setError(null);
    try {
      addLog('■ Sending shutter OFF to camera…');
      const s = await api.stop(session.session_id);
      setSession(s);
      addLog('✓ Recording stopped.');
      startPoll(session.session_id);
    } catch (e) { setError(e.message); addLog(`✗ Stop failed: ${e.message}`, 'error'); }
    finally { setLoading(false); }
  }, [session, startPoll, addLog]);

  const handleReset = useCallback(() => {
    stopPoll(); setSession(null); setClips([]); setError(null); setLoading(false);
    addLog('Session cleared.');
  }, [stopPoll, addLog]);

  // Reset existing session then re-attempt the full connect flow
  const handleRetry = useCallback(async () => {
    stopPoll(); setSession(null); setClips([]); setError(null);
    addLog('Retrying connection…');
    await handleOneClickConnect();
  }, [stopPoll, addLog, handleOneClickConnect]);

  // ── Derived state ─────────────────────────────────────────────────────────────

  const st       = session?.state || 'none';
  const canStart = st === 'connected';
  const canStop  = st === 'recording';
  const isAuto   = AUTO_STATES.has(st);
  const camera   = session?.camera_model || null;
  const battPct  = session?.battery_pct_start ?? null;
  const sdFreeMb = session?.sd_free_mb_start  ?? null;
  const cloudConfigured = Boolean(import.meta.env.VITE_R2_BUCKET || import.meta.env.VITE_S3_BUCKET);

  // ── Render ────────────────────────────────────────────────────────────────────

  return (
    <div className="min-h-screen bg-[#080808] text-white">

      {/* ── Navigation ── */}
      <nav className="fixed top-0 inset-x-0 z-50 bg-[#080808] border-b border-[#181818]">
        <div className="max-w-6xl mx-auto px-6 h-14 flex items-center justify-between">

          {/* Brand */}
          <span className="text-[11px] font-bold tracking-[0.3em] text-white">ESTIA</span>

          {/* Right cluster: nav links + audio status + reload */}
          <div className="flex items-center gap-6">


            {/* Audio status indicator */}
            <div className="flex items-center gap-2 border-l border-[#1e1e1e] pl-6">
              {audioStatus === 'checking' && (
                <span className="text-[8px] tracking-[0.2em] text-zinc-700 font-mono flex items-center gap-1.5">
                  <Loader2 className="w-2.5 h-2.5 animate-spin" />
                  AUDIO INIT
                </span>
              )}

              {audioStatus === 'ready' && (
                <span className="text-[8px] tracking-[0.2em] text-emerald-600 font-mono flex items-center gap-1.5">
                  <span className="w-1 h-1 rounded-full bg-emerald-600 flex-shrink-0" />
                  AUDIO READY
                </span>
              )}

              {audioStatus === 'blocked' && (
                <button
                  onClick={playAudio}
                  className="text-[8px] tracking-[0.2em] text-amber-500 font-mono flex items-center gap-1.5 hover:text-amber-300 transition-colors border border-amber-900/40 px-2.5 py-1"
                >
                  <span className="w-1 h-1 rounded-full bg-amber-500 flex-shrink-0" />
                  AUDIO BLOCKED — CLICK TO ENABLE
                </button>
              )}

              {audioStatus === 'missing' && (
                <span className="text-[8px] tracking-[0.2em] text-zinc-700 font-mono flex items-center gap-1.5" title="Add estia-startup.mp3 to ui/public/audio/">
                  <span className="w-1 h-1 rounded-full bg-zinc-700 flex-shrink-0" />
                  AUDIO FILE MISSING
                </span>
              )}
            </div>

            {/* Reload button */}
            <button
              onClick={() => window.location.reload()}
              className="text-[8px] tracking-[0.2em] font-mono border border-zinc-700 text-zinc-400 px-3 py-1.5 hover:border-zinc-400 hover:text-white transition-colors"
            >
              RELOAD SYSTEM
            </button>
          </div>

        </div>
      </nav>

      <main className="max-w-6xl mx-auto px-6 pt-24 pb-20 space-y-10">

        {/* ── Hero ── */}
        <div className="flex items-start justify-between border-b border-[#181818] pb-8">
          <div>
            <h1 className="text-3xl font-bold tracking-[0.06em] text-white uppercase mb-2">
              Capture Dashboard
            </h1>
          </div>

          <div className="flex items-center gap-2 mt-1">
            <span className={`w-1.5 h-1.5 rounded-full flex-shrink-0 ${
              serviceOnline === true  ? 'bg-emerald-500'      :
              serviceOnline === false ? 'bg-red-600'          :
                                        'bg-zinc-700 animate-pulse'
            }`} />
            <span className={`text-[9px] tracking-[0.22em] font-mono ${
              serviceOnline === true  ? 'text-emerald-500' :
              serviceOnline === false ? 'text-red-500'     :
                                        'text-zinc-600'
            }`}>
              {serviceOnline === null  ? 'CHECKING…'      :
               serviceOnline === true  ? 'SERVICE ONLINE' :
                                          'SERVICE OFFLINE'}
            </span>
          </div>
        </div>

        {/* ── Service offline panel ── */}
        {serviceOnline === false && (
          <div className="border border-[#2c1a1a] bg-[#0e0808]">
            <div className="px-5 py-3 border-b border-[#2c1a1a] flex items-center gap-3">
              <span className="w-1.5 h-1.5 rounded-full bg-red-600 flex-shrink-0" />
              <span className="text-[9px] tracking-[0.22em] text-red-500 font-mono">SERVICE OFFLINE</span>
            </div>
            <div className="p-6 space-y-4">
              <p className="text-sm text-zinc-400">Capture service is not running.</p>
              <div className="bg-black border border-[#1e1e1e] p-4 space-y-2">
                <p className="text-[8px] tracking-[0.2em] text-zinc-700 font-mono">START BACKEND</p>
                <code className="block text-xs font-mono text-zinc-300 leading-loose">
                  source venv/bin/activate &amp;&amp; uvicorn capture.api.server:app --port 8000
                </code>
              </div>
              <p className="text-xs text-zinc-700 font-mono">
                Camera controls are disabled until the service is online.
              </p>
            </div>
          </div>
        )}

        {/* ── System Readiness ── */}
        <div>
          <FieldLabel>System Readiness</FieldLabel>
          <div className="grid grid-cols-4 gap-3 mt-3">
            {[
              {
                label:  'CAPTURE SERVICE',
                status: serviceOnline === true ? 'ok' : serviceOnline === false ? 'error' : 'idle',
                value:  serviceOnline === true ? 'ONLINE' : serviceOnline === false ? 'OFFLINE' : 'CHECKING',
                detail: 'localhost:8000',
              },
              {
                label:  'GOPRO CAMERA',
                status: st === 'connecting' ? 'active' : (st === 'connected' || isAuto) ? 'ok' : 'idle',
                value:  st === 'connecting' ? 'CONNECTING' : camera ? camera.toUpperCase() : 'NOT CONNECTED',
                detail: camera && battPct !== null
                  ? `BATTERY ${battPct}%`
                  : DESIGNATED_CAMERA,
              },
              {
                label:  'STORAGE',
                status: sdFreeMb === null ? 'idle' : sdFreeMb < 2000 ? 'warn' : 'ok',
                value:  sdFreeMb !== null ? `${Math.round(sdFreeMb / 1024)} GB FREE` : 'UNKNOWN',
                detail: sdFreeMb !== null ? 'SD CARD' : 'Connect camera to read',
              },
              {
                label:  'CLOUD UPLOAD',
                status: cloudConfigured ? 'ok' : 'warn',
                value:  cloudConfigured ? 'CONFIGURED' : 'NOT CONFIGURED',
                detail: cloudConfigured ? 'R2 / S3' : 'Local storage only',
              },
            ].map(({ label, status, value, detail }) => {
              const valueColor = {
                ok:     'text-emerald-400',
                error:  'text-red-400',
                warn:   'text-amber-400',
                active: 'text-blue-400',
                idle:   'text-zinc-600',
              }[status] || 'text-zinc-600';

              return (
                <div key={label} className="bg-[#0d0d0d] border border-[#1c1c1c] overflow-hidden">
                  <StatusBar status={status} />
                  <div className="p-5">
                    <p className="text-[8px] tracking-[0.25em] text-zinc-700 font-mono mb-3">{label}</p>
                    <p className={`text-sm font-bold font-mono leading-none mb-1.5 ${valueColor}`}>{value}</p>
                    <p className="text-[9px] text-zinc-700 font-mono">{detail}</p>
                  </div>
                </div>
              );
            })}
          </div>
        </div>

        {/* ── Camera monitor — shown whenever a live adapter is available ── */}
        {telemetryActive && (
          <div>
            <FieldLabel>Camera Monitor</FieldLabel>
            <div className="mt-3">
              <TelemetryMonitor telemetry={telemetry} />
            </div>
          </div>
        )}

        {/* ── Cloud upload warning ── */}
        {!cloudConfigured && (
          <div className="border border-[#272510] bg-[#0d0c07]">
            <div className="px-5 py-3 border-b border-[#272510] flex items-center gap-3">
              <span className="w-1.5 h-1.5 rounded-full bg-amber-500 flex-shrink-0" />
              <span className="text-[9px] tracking-[0.22em] text-amber-500 font-mono">
                CLOUD UPLOAD NOT CONFIGURED
              </span>
            </div>
            <div className="px-5 py-4">
              <p className="text-xs text-zinc-500 leading-relaxed">
                Clips will be saved locally only. To enable cloud upload, set{' '}
                <code className="font-mono text-zinc-300 bg-black px-1">VITE_R2_BUCKET</code> or{' '}
                <code className="font-mono text-zinc-300 bg-black px-1">VITE_S3_BUCKET</code>{' '}
                and configure the corresponding backend credentials.
              </p>
            </div>
          </div>
        )}

        {/* ── Hardware preflight checklist — only when no active session ── */}
        {!session && (
          <div className="border border-[#1e1e1e] bg-[#0d0d0d]">
            <div className="px-5 py-3 border-b border-[#1e1e1e] flex items-center gap-3">
              <span className="w-1.5 h-1.5 rounded-full bg-zinc-600 flex-shrink-0" />
              <span className="text-[9px] tracking-[0.22em] text-zinc-500 font-mono">
                HARDWARE MODE — PHYSICAL GOPRO REQUIRED
              </span>
            </div>
            <div className="p-5">
              <p className="text-xs text-zinc-600 leading-relaxed mb-5">
                This session will attempt to connect to{' '}
                <span className="font-mono text-zinc-300">{DESIGNATED_CAMERA}</span> via Bluetooth.
                Bluetooth must be enabled on this Mac.
              </p>
              <div className="border border-[#1e1e1e]">
                {[
                  { label: `${DESIGNATED_CAMERA} powered on`,  check: null },
                  { label: 'GoPro Quik app disconnected',      check: null },
                  { label: 'Mac Bluetooth enabled',            check: null },
                  { label: 'Camera within 3 m of Mac',         check: null },
                  { label: 'Backend service online',           check: serviceOnline },
                ].map(({ label, check }, i, arr) => {
                  const statusText  = check === true ? 'ONLINE' : check === false ? 'OFFLINE' : 'REQUIRED';
                  const statusColor = check === true ? 'text-emerald-500' : check === false ? 'text-red-500' : 'text-zinc-700';
                  return (
                    <div
                      key={label}
                      className={`flex items-center justify-between px-4 py-3 ${i < arr.length - 1 ? 'border-b border-[#1e1e1e]' : ''}`}
                    >
                      <div className="flex items-center gap-3">
                        <span className="w-3 h-3 border border-zinc-800 flex-shrink-0" />
                        <span className="text-xs text-zinc-500">{label}</span>
                      </div>
                      <span className={`text-[8px] tracking-[0.18em] font-mono ${statusColor}`}>
                        {statusText}
                      </span>
                    </div>
                  );
                })}
              </div>
            </div>
          </div>
        )}

        {/* ── Recording session ── */}
        <div>
          <div className="flex items-center justify-between mb-3">
            <FieldLabel>Recording Session</FieldLabel>
            {session && (
              <span className={`text-[8px] tracking-[0.15em] font-mono ${
                st === 'failed'    ? 'text-red-500'     :
                st === 'complete'  ? 'text-emerald-500' :
                st === 'recording' ? 'text-red-400'     :
                isAuto             ? 'text-blue-400'    :
                                     'text-zinc-600'
              }`}>
                {STATE_LABEL[st] || st}
              </span>
            )}
          </div>

          <div className="bg-[#0d0d0d] border border-[#1c1c1c]">
            {!session ? (

              /* ── No session — connect prompt or error ── */
              <div>
                {error ? (
                  /* Connection failed before session was created */
                  <div className="p-6">
                    <ErrorPanel
                      error={error}
                      onDismiss={() => setError(null)}
                      onRetry={serviceOnline ? handleOneClickConnect : undefined}
                    />
                  </div>
                ) : (
                  /* Normal idle state — show camera target + connect button */
                  <div className="py-14 px-6">
                    <div className="max-w-sm mx-auto text-center">

                      {/* Camera target */}
                      <div className="mb-8">
                        <p className="text-[8px] tracking-[0.25em] text-zinc-700 font-mono mb-3">CAMERA TARGET</p>
                        <p className="text-2xl font-bold font-mono text-zinc-200 tracking-wider mb-1.5">
                          {DESIGNATED_CAMERA}
                        </p>
                        <p className="text-[9px] font-mono text-zinc-700 tracking-wider">
                          {DESIGNATED_BLE_ID}
                        </p>
                      </div>

                      {serviceOnline && (
                        <div className="w-full">
                          <CmdButton
                            label={loading && connectElapsed > 0
                              ? `CONNECTING… ${connectElapsed}s`
                              : `CONNECT TO ${DESIGNATED_CAMERA}`
                            }
                            onClick={handleOneClickConnect}
                            loading={loading && connectElapsed === 0}
                            variant="primary"
                            full
                          />
                        </div>
                      )}

                    </div>
                  </div>
                )}
              </div>

            ) : (

              /* ── Active session ── */
              <div className="grid grid-cols-12 gap-0">

                {/* Left column — controls + metadata */}
                <div className="col-span-4 border-r border-[#1c1c1c] p-6 space-y-6">

                  <div className="flex items-start justify-between">
                    <div>
                      <FieldLabel>Session</FieldLabel>
                      <p className="text-xs font-mono text-zinc-400 mt-1">
                        {session.session_id.slice(0, 14)}…
                      </p>
                    </div>
                    <span className={`text-[8px] tracking-[0.15em] font-mono mt-0.5 ${
                      st === 'failed'    ? 'text-red-500'     :
                      st === 'complete'  ? 'text-emerald-500' :
                      st === 'recording' ? 'text-red-400'     :
                      isAuto             ? 'text-blue-400'    :
                                           'text-zinc-600'
                    }`}>
                      {STATE_LABEL[st] || st}
                    </span>
                  </div>

                  {/* Metadata table */}
                  <div className="border border-[#1c1c1c]">
                    {[
                      ['JOB ID',  session.job_id],
                      ['ADAPTER', session.adapter_type?.toUpperCase()],
                      ['CAMERA',  session.camera_model  || '—'],
                      ['SERIAL',  session.camera_serial || '—'],
                      ['BATTERY', battPct  !== null ? `${battPct}%` : '—'],
                      ['SD FREE', sdFreeMb !== null ? `${Math.round(sdFreeMb / 1024)} GB` : '—'],
                      ['STARTED', session.started_at ? new Date(session.started_at).toLocaleTimeString() : '—'],
                      ['STOPPED', session.stopped_at ? new Date(session.stopped_at).toLocaleTimeString() : '—'],
                    ].map(([k, v], i, arr) => (
                      <div
                        key={k}
                        className={`flex justify-between items-baseline px-3 py-2 ${i < arr.length - 1 ? 'border-b border-[#1c1c1c]' : ''}`}
                      >
                        <span className="text-[8px] tracking-[0.18em] text-zinc-700 font-mono">{k}</span>
                        <span className="text-[10px] font-mono text-zinc-400">{v}</span>
                      </div>
                    ))}
                  </div>

                  {/* Error panel with diagnosis + fix steps */}
                  {(error || st === 'failed') && (
                    <ErrorPanel
                      error={error || session.error_message}
                      onDismiss={() => setError(null)}
                      onRetry={handleRetry}
                    />
                  )}

                  {/* Action buttons */}
                  <div className="space-y-2">
                    {!isAuto && st !== 'complete' && st !== 'failed' && (
                      <>
                        {/* Re-connect if session was created but connect hasn't happened yet */}
                        {st === 'created' && (
                          <CmdButton
                            label="CONNECT CAMERA"
                            onClick={handleConnect}
                            loading={loading}
                            variant="primary"
                            full
                          />
                        )}
                        <CmdButton
                          label="START RECORDING"
                          onClick={handleStart}
                          disabled={!canStart}
                          loading={loading && canStart}
                          variant="danger"
                          full
                        />
                        <CmdButton
                          label="STOP RECORDING"
                          onClick={handleStop}
                          disabled={!canStop}
                          loading={loading && canStop}
                          full
                        />
                      </>
                    )}

                    {isAuto && st !== 'complete' && (
                      <div className="flex items-center gap-2 py-1">
                        <Loader2 className="w-3 h-3 animate-spin text-blue-500 flex-shrink-0" />
                        <span className="text-[8px] tracking-[0.18em] text-zinc-600 font-mono">
                          {STATE_LABEL[st]?.toUpperCase() || 'RUNNING…'}
                        </span>
                      </div>
                    )}

                    {(st === 'complete' || st === 'failed') && (
                      <CmdButton label="RESET SESSION" onClick={handleReset} full />
                    )}
                  </div>

                  {/* Synced clips list */}
                  {clips.length > 0 && (
                    <div>
                      <FieldLabel>Synced Clips</FieldLabel>
                      <div className="mt-2 space-y-2">
                        {clips.map(clip => (
                          <div key={clip.clip_id} className="border border-[#1c1c1c] bg-black p-3">
                            <div className="flex justify-between items-center mb-1">
                              <span className="text-[9px] font-mono text-zinc-400">{clip.camera_filename}</span>
                              <span className={`text-[8px] tracking-widest font-mono ${
                                clip.state === 'downloaded' ? 'text-emerald-500' : 'text-zinc-700'
                              }`}>
                                {clip.state.toUpperCase()}
                              </span>
                            </div>
                            <div className="flex gap-3 text-[8px] font-mono text-zinc-700">
                              <span>{clip.byte_size ? `${(clip.byte_size / 1e6).toFixed(1)} MB` : '—'}</span>
                              {clip.sha256 && <span>{clip.sha256.slice(0, 12)}…</span>}
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>

                {/* Right column — pipeline + event log */}
                <div className="col-span-8 p-6 space-y-8">
                  <div>
                    <FieldLabel>Mission Pipeline</FieldLabel>
                    <div className="mt-4">
                      <MissionPipeline state={st} />
                    </div>

                    {st === 'complete' && !cloudConfigured && (
                      <div className="mt-6 border border-[#272510] bg-[#0d0c07] px-4 py-3 flex items-start gap-3">
                        <span className="w-1.5 h-1.5 rounded-full bg-amber-500 flex-shrink-0 mt-1" />
                        <p className="text-xs text-zinc-500">
                          Cloud upload not configured — clips saved locally only.
                        </p>
                      </div>
                    )}
                    {st === 'complete' && cloudConfigured && (
                      <div className="mt-6 border border-[#102a10] bg-[#080d08] px-4 py-3 flex items-start gap-3">
                        <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 flex-shrink-0 mt-1" />
                        <p className="text-xs text-zinc-500">Session complete — clips uploaded.</p>
                      </div>
                    )}
                  </div>

                  <div>
                    <FieldLabel>Event Log</FieldLabel>
                    <div className="mt-2">
                      <EventLog entries={log} />
                    </div>
                  </div>
                </div>

              </div>
            )}
          </div>
        </div>

      </main>

      {/* ── Footer ── */}
      <footer className="border-t border-[#181818] py-5">
        <div className="max-w-6xl mx-auto px-6 flex items-center gap-10 flex-wrap">
          {[
            ['LOCAL SERVICE', 'localhost:8000'],
            ['MODE',          'Hardware'],
            ['UPLOAD',        cloudConfigured ? 'Cloud' : 'Local only'],
            ['CAMERA',        DESIGNATED_CAMERA],
          ].map(([k, v]) => (
            <div key={k} className="flex items-center gap-2">
              <span className="text-[8px] tracking-[0.22em] text-zinc-800 font-mono">{k}:</span>
              <span className="text-[8px] tracking-[0.15em] text-zinc-600 font-mono">{v}</span>
            </div>
          ))}
        </div>
      </footer>

    </div>
  );
}
