/**
 * Mouth-to-ear latency, measured where the user experiences it: from the end of their speech (or the
 * moment they sent a typed/tapped turn) to the moment the agent's answer becomes audible.
 *
 * Server-side time-to-first-audio misses the network both ways, the playback prebuffer and the output
 * device latency; voice teams report client-measured numbers about 250 ms higher. This tracker is pure
 * (no DOM, no timers) so it is unit-testable; VoiceClient feeds it mic levels and playback starts.
 */
export interface LatencyTrackerOptions {
  /** Mic RMS (0..1, after the browser's noise suppression) that counts as speech. */
  threshold: number;
  /** Consecutive voiced level frames (about 50 ms each) needed to count as speech. */
  minVoicedFrames: number;
  /** While the agent is audible, a longer run is needed (a real barge-in, not echo leaking through). */
  minVoicedFramesWhilePlaying: number;
  /** Measurements outside (0, maxMs) are discarded as not a response to this input. */
  maxMs: number;
}

export const DEFAULT_LATENCY_OPTIONS: LatencyTrackerOptions = {
  threshold: 0.015,
  minVoicedFrames: 2,
  minVoicedFramesWhilePlaying: 6,
  maxMs: 30_000,
};

export class MouthToEarTracker {
  private speechEndAt: number | null = null;
  private voicedRun = 0;
  private awaiting = false;

  constructor(private readonly opts: LatencyTrackerOptions = DEFAULT_LATENCY_OPTIONS) {}

  /** A mic level frame. `now` in ms (performance.now()). */
  onLevel(rms: number, now: number, agentAudible: boolean): void {
    if (rms < this.opts.threshold) {
      this.voicedRun = 0;
      return;
    }
    this.voicedRun++;
    const needed = agentAudible ? this.opts.minVoicedFramesWhilePlaying : this.opts.minVoicedFrames;
    if (this.voicedRun >= needed) {
      this.speechEndAt = now; // keeps moving while they talk; the last voiced frame is the end of speech
      this.awaiting = true;
    }
  }

  /** A typed message or a Confirm/Cancel tap: the "end of speech" is the moment it was sent. */
  onInput(now: number): void {
    this.speechEndAt = now;
    this.awaiting = true;
  }

  /** Barge-in flushed playback: the next playback start answers the new input, not the old one. */
  onFlush(): void {
    this.voicedRun = 0;
  }

  /**
   * Agent audio started being audible at `audibleAt` (ms). Returns the latency when this start answers the
   * user's latest input, else null (greeting, a resume after a jitter underrun, or a stale input).
   */
  onPlaybackStart(audibleAt: number): number | null {
    if (!this.awaiting || this.speechEndAt === null) return null;
    this.awaiting = false;
    const ms = audibleAt - this.speechEndAt;
    return ms > 0 && ms < this.opts.maxMs ? Math.round(ms) : null;
  }
}
