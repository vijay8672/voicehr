/** Per-panel voice session state (Zustand vanilla stores, so the demo page can run two panels side by side). */
import { createStore, type StoreApi } from "zustand/vanilla";

export type VoiceStatus =
  | "idle"
  | "connecting"
  | "listening"
  | "thinking"
  | "speaking"
  | "reconnecting"
  | "ended"
  | "error";

export interface Message {
  id: number;
  role: "user" | "agent" | "system";
  text: string;
  open: boolean;
  lang?: string;
}

export interface TimelineStep {
  id: string;
  kind: string;
  title: string;
  status: "running" | "ok" | "waiting" | "error" | "cancelled";
  detail?: string;
  ms?: number;
  ts: number;
}

export interface ConfirmationState {
  pending_action_id: string;
  state: "awaiting" | "executing" | "done" | "failed" | "closed";
  kind?: string;
  readback?: string;
  card?: { title: string; rows: [string, string][] };
  expires_at?: number;
  message?: string;
}

export interface VoiceState {
  status: VoiceStatus;
  sessionId?: string;
  model?: string;
  region?: string;
  messages: Message[];
  timeline: TimelineStep[];
  confirmation: ConfirmationState | null;
  lang: { code: string; label: string } | null;
  latency: { last: number | null; history: number[] };
  /** Browser-measured: end of the user's speech to the answer being audible (what the user waits). */
  heard: { last: number | null; history: number[] };
  error: string | null;
  muted: boolean;
  hrEventTick: number;
}

export interface VoiceActions {
  reset: () => void;
  set: (p: Partial<VoiceState>) => void;
  transcript: (role: "user" | "agent", text: string, lang?: string) => void;
  closeOpen: () => void;
  upsertStep: (s: TimelineStep) => void;
  setConfirmation: (c: Partial<ConfirmationState> & { pending_action_id: string; state: ConfirmationState["state"] }) => void;
  pushLatency: (ms: number) => void;
  pushHeardLatency: (ms: number) => void;
}

export type VoiceStore = StoreApi<VoiceState & VoiceActions>;

const initial = (): VoiceState => ({
  status: "idle",
  messages: [],
  timeline: [],
  confirmation: null,
  lang: null,
  latency: { last: null, history: [] },
  heard: { last: null, history: [] },
  error: null,
  muted: false,
  hrEventTick: 0,
});

let msgId = 0;

export function createVoiceStore(): VoiceStore {
  return createStore<VoiceState & VoiceActions>()((set, get) => ({
    ...initial(),
    reset: () => set(initial()),
    set: (p) => set(p),
    transcript: (role, text, lang) => {
      const msgs = [...get().messages];
      const last = msgs[msgs.length - 1];
      if (last && last.role === role && last.open) {
        msgs[msgs.length - 1] = { ...last, text: last.text + text, lang: lang ?? last.lang };
      } else {
        // a new speaker closes the other side's open bubble
        for (let i = 0; i < msgs.length; i++) if (msgs[i]!.open) msgs[i] = { ...msgs[i]!, open: false };
        msgs.push({ id: ++msgId, role, text: text.trimStart(), open: true, lang });
      }
      set({ messages: msgs.slice(-60) });
    },
    closeOpen: () => set({ messages: get().messages.map((m) => (m.open ? { ...m, open: false } : m)) }),
    upsertStep: (s) => {
      const tl = [...get().timeline];
      const i = tl.findIndex((x) => x.id === s.id);
      if (i >= 0) tl[i] = { ...tl[i]!, ...s };
      else tl.push(s);
      set({ timeline: tl.slice(-80) });
    },
    setConfirmation: (c) => {
      const cur = get().confirmation;
      if (c.state === "awaiting" && c.readback) {
        set({ confirmation: { ...c, expires_at: Date.now() + 90_000 } as ConfirmationState });
        return;
      }
      if (!cur || cur.pending_action_id !== c.pending_action_id) {
        if (c.state === "closed") return;
      }
      set({ confirmation: { ...(cur ?? {}), ...c } as ConfirmationState });
    },
    pushHeardLatency: (ms) => {
      const h = [...get().heard.history, ms].slice(-50);
      set({ heard: { last: ms, history: h } });
    },
    pushLatency: (ms) => {
      const h = [...get().latency.history, ms].slice(-50);
      set({ latency: { last: ms, history: h } });
    },
  }));
}

export function percentile(values: number[], p: number): number | null {
  if (!values.length) return null;
  const s = [...values].sort((a, b) => a - b);
  const idx = Math.min(s.length - 1, Math.max(0, Math.ceil((p / 100) * s.length) - 1));
  return s[idx] ?? null;
}
