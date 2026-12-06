/**
 * VoiceClient: one voice session = one WebSocket to the backend gateway.
 * Binary frames up: 16 kHz PCM16 mic audio. Binary frames down: 24 kHz PCM16 model audio.
 * JSON events down drive the store (transcripts, timeline, confirmation, latency, barge-in).
 */
import { api, type Slot } from "./api";
import { AudioEngine } from "./audio/engine";
import { MouthToEarTracker } from "./latency";
import type { VoiceStore } from "./store";

type ServerEvent = Record<string, unknown> & { type: string };

let activeClient: VoiceClient | null = null; // one live mic at a time (split-screen demo)

const MAX_BUFFERED_BYTES = 32_000; // about 1 s of 16 kHz PCM16 waiting in the socket

export class VoiceClient {
  private ws: WebSocket | null = null;
  private engine: AudioEngine;
  private stopped = false;
  // Until the mic is live, model audio is held back and the UI stays on "connecting": otherwise the greeting
  // plays while the mic is still opening (3-4 s on some Windows laptops) and the user's first words are lost.
  private micLive = false;
  private held: ArrayBuffer[] = [];
  private heldStatus: string | null = null;
  private autoRestarts = 0;
  private agentAudible = false;
  private readonly mouthToEar = new MouthToEarTracker();

  constructor(private readonly store: VoiceStore, private readonly slot?: Slot) {
    this.engine = new AudioEngine({
      onFrame: (buf) => {
        const ws = this.ws;
        // Real-time audio: if the network stalls, drop frames rather than queue them. Late speech is worse
        // than lost speech (the server would hear it seconds late and answer out of turn).
        if (ws?.readyState === WebSocket.OPEN && ws.bufferedAmount < MAX_BUFFERED_BYTES) ws.send(buf);
      },
      onMicLost: () => void this.recoverMic(),
      onMicLevel: (rms) => this.mouthToEar.onLevel(rms, performance.now(), this.agentAudible),
      onPlaying: (playing) => {
        this.agentAudible = playing;
        if (playing) this.reportHeard(performance.now() + this.engine.outputLatencyMs);
        const st = this.store.getState().status;
        if (playing) this.store.getState().set({ status: "speaking" });
        else if (st === "speaking") this.store.getState().set({ status: "listening" });
      },
    });
  }

  get analysers() {
    return { mic: this.engine.micAnalyser, out: this.engine.outAnalyser };
  }

  async start(): Promise<void> {
    if (activeClient && activeClient !== this) await activeClient.stop();
    // eslint-disable-next-line @typescript-eslint/no-this-alias
    activeClient = this;
    this.stopped = false;
    this.micLive = false;
    this.held = [];
    this.heldStatus = null;
    const s = this.store.getState();
    s.set({ status: "connecting", error: null });
    let capture: Promise<string | null> = Promise.resolve(null);
    try {
      await this.engine.startPlayback(); // inside the click handler: satisfies autoplay policy
      // Opening the mic can take 3-4 s on Windows. Connect the session meanwhile, so Gemini is dialled and
      // the greeting is ready by the time the mic is; it plays as soon as the mic is live.
      capture = this.engine.startCapture().then(
        () => null,
        // No mic (permission denied / no device): continue in typed mode; replies are still spoken.
        (err: unknown) => err instanceof DOMException && err.name === "NotAllowedError"
          ? "Microphone blocked: type your request below (replies are still spoken)."
          : "No microphone found: type your request below (replies are still spoken).",
      );
      const [cfg, { ticket, path }] = await Promise.all([api.config(), api.ticket(this.slot)]);
      // Local dev: dial IPv4 directly. "localhost" tries ::1 first, and the backend listens on 127.0.0.1 only.
      const host = location.hostname === "localhost" ? "127.0.0.1" : location.hostname;
      const base = cfg.ws_url || `${location.protocol === "https:" ? "wss" : "ws"}://${host}:8080`;
      const ws = new WebSocket(`${base}${path}?ticket=${encodeURIComponent(ticket)}`);
      ws.binaryType = "arraybuffer";
      ws.onmessage = (e) => this.onMessage(e);
      ws.onclose = (e) => {
        if (!this.stopped && (e.code === 1012 || e.code === 1001) && this.autoRestarts < 1) {
          // 1012 service restart / 1001 going away: the server is redeploying. Reconnect once, silently.
          this.autoRestarts++;
          void this.engine.close().then(() => setTimeout(() => void this.start(), 500));
          return;
        }
        if (!this.stopped) {
          const msg = e.code === 4401 ? "Session expired, please log in again" : e.code === 4429 ? "Too many sessions" : null;
          this.store.getState().set({ status: msg ? "error" : "ended", error: msg });
        }
        void this.engine.close();
      };
      ws.onerror = () => this.store.getState().set({ status: "error", error: "Connection error" });
      this.ws = ws;
      this.sendLocation();
    } catch (err) {
      const msg = err instanceof DOMException && err.name === "NotAllowedError"
        ? "Microphone permission is needed for voice"
        : err instanceof Error ? err.message : "Could not start voice";
      s.set({ status: "error", error: msg });
      await capture; // let a pending mic open finish, so close() really releases it
      await this.engine.close();
      return;
    }
    const micNote = await capture;
    if (this.stopped) {
      await this.engine.close(); // stopped while the mic was opening
      return;
    }
    if (micNote) s.set({ error: micNote });
    else if (this.engine.echoCancellation === false)
      s.set({ error: "Echo cancellation is off on this device: use headphones so the agent does not hear itself." });
    this.micLive = true;
    if (this.heldStatus) s.set({ status: this.heldStatus as never });
    for (const buf of this.held) this.engine.play(buf);
    this.held = [];
  }

  /** The mic track ended mid-session (device unplugged, driver reset): re-open it once, else say so. */
  private async recoverMic(): Promise<void> {
    if (this.stopped) return;
    await this.engine.closeCapture();
    try {
      await this.engine.startCapture();
      this.store.getState().set({ error: null });
    } catch {
      this.store.getState().set({ error: "Microphone disconnected: check it, then tap to restart (or type below)." });
    }
  }

  async stop(): Promise<void> {
    this.stopped = true;
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ type: "stop" }));
    this.ws?.close();
    this.ws = null;
    await this.engine.close();
    this.store.getState().set({ status: "ended" });
    this.store.getState().closeOpen();
    if (activeClient === this) activeClient = null;
  }

  setMuted(m: boolean): void {
    this.engine.setMuted(m);
    this.store.getState().set({ muted: m });
  }

  sendText(text: string): void {
    if (this.ws?.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({ type: "text", text }));
    this.mouthToEar.onInput(performance.now());
  }

  confirm(decision: "confirm" | "cancel"): void {
    if (this.ws?.readyState !== WebSocket.OPEN) return;
    this.ws.send(JSON.stringify({ type: "confirm", decision }));
    this.mouthToEar.onInput(performance.now());
  }

  /** Agent audio became audible: if it answers the user's last input, show and report the wait they heard. */
  private reportHeard(audibleAt: number): void {
    const ms = this.mouthToEar.onPlaybackStart(audibleAt);
    if (ms === null) return;
    this.store.getState().pushHeardLatency(ms);
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify({ type: "client_latency", ms }));
  }

  private sendLocation(): void {
    if (!("geolocation" in navigator)) return;
    navigator.geolocation.getCurrentPosition(
      (p) => {
        const send = () =>
          this.ws?.send(JSON.stringify({ type: "location", lat: p.coords.latitude, lng: p.coords.longitude, accuracy: p.coords.accuracy }));
        if (this.ws?.readyState === WebSocket.OPEN) send();
        else this.ws?.addEventListener("open", send, { once: true });
      },
      () => undefined,
      { enableHighAccuracy: false, timeout: 5000, maximumAge: 60_000 },
    );
  }

  private onMessage(e: MessageEvent): void {
    if (e.data instanceof ArrayBuffer) {
      if (this.micLive) this.engine.play(e.data);
      else this.held.push(e.data);
      return;
    }
    let ev: ServerEvent;
    try {
      ev = JSON.parse(e.data as string) as ServerEvent;
    } catch {
      return;
    }
    const s = this.store.getState();
    switch (ev.type) {
      case "ready":
        s.set({ sessionId: ev.session_id as string, model: ev.model as string, region: ev.region as string });
        this.autoRestarts = 0;
        if (this.micLive) s.set({ status: "listening" });
        else this.heldStatus = "listening";
        break;
      case "status": {
        const st = ev.state as string;
        if (st === "speaking" || st === "listening" || st === "thinking" || st === "reconnecting") {
          if (!this.micLive) this.heldStatus = st === "speaking" ? "listening" : st; // playback drives "speaking"
          else if (!(st === "listening" && s.status === "speaking")) s.set({ status: st });
        }
        break;
      }
      case "transcript":
        s.transcript(ev.role as "user" | "agent", (ev.text as string) ?? "", ev.lang as string | undefined);
        break;
      case "language":
        s.set({ lang: { code: ev.code as string, label: ev.label as string } });
        break;
      case "latency":
        s.pushLatency(ev.ttfa_ms as number);
        break;
      case "interrupted":
        this.held = [];
        this.engine.flush();
        this.mouthToEar.onFlush();
        s.closeOpen();
        s.set({ status: "listening" });
        break;
      case "turn_complete":
        s.closeOpen();
        break;
      case "timeline":
        s.upsertStep({
          id: ev.id as string,
          kind: ev.kind as string,
          title: ev.title as string,
          status: ev.status as never,
          detail: ev.detail as string | undefined,
          ms: ev.ms as number | undefined,
          ts: (ev.ts as number) * 1000,
        });
        break;
      case "confirmation":
        s.setConfirmation(ev as never);
        break;
      case "hr_event":
        s.set({ hrEventTick: s.hrEventTick + 1 });
        break;
      case "error":
        s.set({ status: "error", error: (ev.message as string) ?? "Error" });
        break;
      case "session_end":
        s.set({ status: "ended" });
        break;
    }
  }
}
