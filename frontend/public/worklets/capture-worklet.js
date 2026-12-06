/* Microphone capture: device rate → 16 kHz PCM16 mono, in 20 ms frames (640 bytes).
 *
 * A one-pole low-pass at about 7 kHz runs before fractional linear-interpolation resampling, which
 * avoids aliasing when going down from 44.1/48 kHz. Frames are posted as transferable ArrayBuffers.
 * Every ~50 ms the processor also posts an RMS level, which drives the mic ring in the UI.
 */
class CaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const o = (options && options.processorOptions) || {};
    this.targetRate = o.targetRate || 16000;
    this.ratio = sampleRate / this.targetRate;
    this.frameSamples = Math.round((this.targetRate * (o.frameMs || 20)) / 1000);
    this.out = new Int16Array(this.frameSamples);
    this.n = 0;
    this.pos = 0;
    this.prev = 0;
    this.lp = 0;
    const w = (2 * Math.PI * Math.min(7000, this.targetRate * 0.45)) / sampleRate;
    this.alpha = w / (1 + w);
    this.muted = false;
    this.levelAcc = 0;
    this.levelN = 0;
    this.levelEvery = Math.round(sampleRate * 0.05);
    this.x = new Float32Array(129); // reused every render quantum: no allocation (and no GC) on the audio thread
    this.port.onmessage = (e) => {
      if (e.data && e.data.type === "mute") this.muted = !!e.data.value;
    };
  }

  process(inputs) {
    const input = inputs[0];
    const ch = input && input[0];
    if (!ch || ch.length === 0) return true;
    const len = ch.length;
    if (this.x.length < len + 1) this.x = new Float32Array(len + 1);
    const x = this.x;
    x[0] = this.prev;
    for (let i = 0; i < len; i++) {
      const s = this.muted ? 0 : ch[i];
      this.lp += this.alpha * (s - this.lp);
      x[i + 1] = this.lp;
      this.levelAcc += s * s;
    }
    this.levelN += len;
    while (this.pos <= len - 1) {
      const p = this.pos + 1;
      const i0 = Math.floor(p);
      const f = p - i0;
      const a = x[i0];
      const b = i0 + 1 <= len ? x[i0 + 1] : a;
      let v = a + (b - a) * f;
      v = Math.max(-1, Math.min(1, v));
      this.out[this.n++] = v < 0 ? v * 0x8000 : v * 0x7fff;
      if (this.n === this.frameSamples) {
        const buf = this.out.buffer.slice(0);
        this.port.postMessage({ type: "frame", buf }, [buf]);
        this.n = 0;
      }
      this.pos += this.ratio;
    }
    this.pos -= len;
    this.prev = x[len];
    if (this.levelN >= this.levelEvery) {
      this.port.postMessage({ type: "level", rms: Math.sqrt(this.levelAcc / this.levelN) });
      this.levelAcc = 0;
      this.levelN = 0;
    }
    return true;
  }
}

registerProcessor("capture-processor", CaptureProcessor);
