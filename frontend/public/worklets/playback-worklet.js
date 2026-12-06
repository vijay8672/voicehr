/* Model audio playback with a jitter buffer.
 *
 * - Ring buffer (Float32, 20 s).
 * - Prebuffer: playback starts once 80 ms are queued, which absorbs network jitter. After an
 *   underrun it waits for the prebuffer again, so audio never stutters sample by sample.
 * - "flush" empties the buffer at once. It runs on barge-in (server `interrupted`), so the agent
 *   stops speaking mid-sentence.
 * - Posts {type:"state", playing} on transitions so the UI can show "speaking".
 */
class PlaybackProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.cap = sampleRate * 20;
    this.buf = new Float32Array(this.cap);
    this.r = 0;
    this.w = 0;
    this.size = 0;
    this.prebuffer = Math.round(sampleRate * 0.08);
    this.playing = false;
    this.port.onmessage = (e) => {
      const d = e.data || {};
      if (d.type === "push" && d.samples) this.push(d.samples);
      else if (d.type === "flush") this.flush();
    };
  }

  push(samples) {
    for (let i = 0; i < samples.length; i++) {
      if (this.size === this.cap) {
        this.r = (this.r + 1) % this.cap;
        this.size--;
      }
      this.buf[this.w] = samples[i];
      this.w = (this.w + 1) % this.cap;
      this.size++;
    }
  }

  flush() {
    this.r = this.w = this.size = 0;
    this.setPlaying(false);
  }

  setPlaying(p) {
    if (p !== this.playing) {
      this.playing = p;
      this.port.postMessage({ type: "state", playing: p });
    }
  }

  process(_inputs, outputs) {
    const out = outputs[0][0];
    if (!out) return true;
    if (!this.playing && this.size >= this.prebuffer) this.setPlaying(true);
    if (!this.playing) {
      out.fill(0);
      return true;
    }
    for (let i = 0; i < out.length; i++) {
      if (this.size > 0) {
        out[i] = this.buf[this.r];
        this.r = (this.r + 1) % this.cap;
        this.size--;
      } else {
        out[i] = 0;
      }
    }
    if (this.size === 0) this.setPlaying(false);
    for (let c = 1; c < outputs[0].length; c++) outputs[0][c].set(out);
    return true;
  }
}

registerProcessor("playback-processor", PlaybackProcessor);
