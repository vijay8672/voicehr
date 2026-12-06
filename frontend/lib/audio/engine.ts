/**
 * Browser audio engine: mic capture (AudioWorklet → 16 kHz PCM16 frames) and model playback
 * (24 kHz PCM16 → jitter-buffered AudioWorklet). Echo cancellation, noise suppression and
 * auto gain are ON: frontline users are on noisy floors and often use the phone speaker.
 */
import { OUTPUT_RATE, pcm16ToFloat32, resampleLinear } from "./pcm";

export interface AudioEngineEvents {
  onFrame: (pcm16: ArrayBuffer) => void;
  onMicLevel?: (rms: number) => void;
  onPlaying?: (playing: boolean) => void;
  /** The mic track ended (device unplugged, OS revoked access, driver reset). */
  onMicLost?: () => void;
}

const MIC_PROCESSING = { noiseSuppression: true, autoGainControl: true, channelCount: 1 } as const;

/**
 * Open the mic with echo cancellation of everything the browser plays (our agent audio is Web Audio, not
 * a WebRTC peer). Chromium 141+ takes echoCancellation: "all"; older browsers reject the string value
 * with a TypeError at once, and we fall back to `true`.
 */
async function openMic(): Promise<MediaStream> {
  try {
    return await navigator.mediaDevices.getUserMedia({
      audio: { ...MIC_PROCESSING, echoCancellation: "all" as unknown as boolean },
      video: false,
    });
  } catch (err) {
    if (!(err instanceof TypeError)) throw err;
    return navigator.mediaDevices.getUserMedia({ audio: { ...MIC_PROCESSING, echoCancellation: true }, video: false });
  }
}

/** Keep a context running: devices changing or the OS reclaiming audio can suspend it mid-sentence. */
function keepRunning(ctx: AudioContext): void {
  ctx.addEventListener("statechange", () => {
    if (ctx.state === "suspended" || (ctx.state as string) === "interrupted") void ctx.resume().catch(() => undefined);
  });
}

export class AudioEngine {
  private captureCtx: AudioContext | null = null;
  private playCtx: AudioContext | null = null;
  private captureNode: AudioWorkletNode | null = null;
  private playNode: AudioWorkletNode | null = null;
  private stream: MediaStream | null = null;
  micAnalyser: AnalyserNode | null = null;
  outAnalyser: AnalyserNode | null = null;
  private muted = false;
  /** False when the browser could not enable echo cancellation: the agent may hear itself on speakers. */
  echoCancellation: boolean | undefined;

  constructor(private readonly ev: AudioEngineEvents) {}

  /** Must be called from a user gesture (autoplay policy). */
  async startPlayback(): Promise<void> {
    if (this.playCtx) return;
    let ctx: AudioContext;
    try {
      ctx = new AudioContext({ sampleRate: OUTPUT_RATE, latencyHint: "interactive" });
    } catch {
      ctx = new AudioContext({ latencyHint: "interactive" });
    }
    await ctx.audioWorklet.addModule("/worklets/playback-worklet.js");
    // The output device failed or vanished (e.g. headset unplugged): rebuild playback on the new default.
    ctx.addEventListener("error", () => void this.restartPlayback(ctx));
    const node = new AudioWorkletNode(ctx, "playback-processor", { outputChannelCount: [1] });
    node.port.onmessage = (e) => {
      if (e.data?.type === "state") this.ev.onPlaying?.(Boolean(e.data.playing));
    };
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    node.connect(analyser);
    analyser.connect(ctx.destination);
    if (ctx.state === "suspended") await ctx.resume();
    keepRunning(ctx);
    this.playCtx = ctx;
    this.playNode = node;
    this.outAnalyser = analyser;
  }

  async startCapture(): Promise<void> {
    if (this.captureCtx) return;
    // Build the audio graph before opening the mic: creating the context after getUserMedia costs about
    // 1 s on Windows (the device is being reconfigured), before it about 0.1 s.
    const ctx = new AudioContext({ latencyHint: "interactive" });
    let stream: MediaStream;
    try {
      await ctx.audioWorklet.addModule("/worklets/capture-worklet.js");
      stream = await openMic();
    } catch (err) {
      void ctx.close();
      throw err;
    }
    const src = ctx.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(ctx, "capture-processor", {
      numberOfInputs: 1,
      numberOfOutputs: 0,
      processorOptions: { targetRate: 16000, frameMs: 20 },
    });
    node.port.onmessage = (e) => {
      const d = e.data;
      if (d?.type === "frame") this.ev.onFrame(d.buf as ArrayBuffer);
      else if (d?.type === "level") this.ev.onMicLevel?.(d.rms as number);
    };
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    src.connect(analyser);
    src.connect(node);
    if (ctx.state === "suspended") await ctx.resume();
    keepRunning(ctx);
    const track = stream.getAudioTracks()[0];
    track?.addEventListener("ended", () => this.ev.onMicLost?.(), { once: true });
    const aec = track?.getSettings().echoCancellation as boolean | string | undefined;
    this.echoCancellation = aec === undefined ? undefined : aec !== false;
    this.stream = stream;
    this.captureCtx = ctx;
    this.captureNode = node;
    this.micAnalyser = analyser;
    this.setMuted(this.muted);
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
    this.captureNode?.port.postMessage({ type: "mute", value: muted });
  }

  play(pcm16: ArrayBuffer): void {
    if (!this.playCtx || !this.playNode) return;
    let samples = pcm16ToFloat32(pcm16);
    if (this.playCtx.sampleRate !== OUTPUT_RATE) samples = resampleLinear(samples, OUTPUT_RATE, this.playCtx.sampleRate);
    this.playNode.port.postMessage({ type: "push", samples }, [samples.buffer]);
  }

  private async restartPlayback(failed: AudioContext): Promise<void> {
    if (this.playCtx !== failed) return;
    this.playNode?.disconnect();
    await failed.close().catch(() => undefined);
    this.playCtx = null;
    this.playNode = null;
    this.outAnalyser = null;
    await this.startPlayback().catch(() => undefined);
  }

  /** Time from the playback worklet emitting a sample to it leaving the speaker, in ms. */
  get outputLatencyMs(): number {
    const ctx = this.playCtx;
    if (!ctx) return 0;
    return ((ctx.outputLatency || 0) + (ctx.baseLatency || 0)) * 1000;
  }

  /** Barge-in: drop everything queued so the agent stops mid-sentence. */
  flush(): void {
    this.playNode?.port.postMessage({ type: "flush" });
  }

  /** Release the mic only (playback keeps running), e.g. before re-opening it after the device was lost. */
  async closeCapture(): Promise<void> {
    this.stream?.getTracks().forEach((t) => t.stop());
    this.captureNode?.disconnect();
    await this.captureCtx?.close().catch(() => undefined);
    this.captureCtx = null;
    this.captureNode = null;
    this.micAnalyser = null;
    this.stream = null;
  }

  async close(): Promise<void> {
    await this.closeCapture();
    this.playNode?.disconnect();
    await this.playCtx?.close().catch(() => undefined);
    this.playCtx = null;
    this.playNode = null;
    this.outAnalyser = null;
  }
}
