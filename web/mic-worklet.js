/**
 * AudioWorkletProcessor that captures mono microphone audio, downsamples to
 * 16 kHz, converts to signed 16-bit little-endian PCM, and emits ~32 ms chunks
 * (512 samples = 1024 bytes).
 */
class MicPcm16Processor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.chunkSamples = 512; // 32 ms at 16 kHz
    this.outBuffer = new Int16Array(this.chunkSamples);
    this.outIndex = 0;
    this.ratio = sampleRate / this.targetRate;
    this.resamplePos = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) return true;
    const channel = input[0];

    // Linear resampling from AudioContext sampleRate -> 16 kHz
    while (this.resamplePos < channel.length) {
      const idx = Math.floor(this.resamplePos);
      const frac = this.resamplePos - idx;
      const s0 = channel[idx];
      const s1 = idx + 1 < channel.length ? channel[idx + 1] : s0;
      const sample = Math.max(-1, Math.min(1, s0 + frac * (s1 - s0)));
      this.outBuffer[this.outIndex++] = sample < 0 ? sample * 32768 : sample * 32767;

      if (this.outIndex >= this.chunkSamples) {
        const copy = new Int16Array(this.outBuffer);
        this.port.postMessage(copy.buffer, [copy.buffer]);
        this.outIndex = 0;
      }
      this.resamplePos += this.ratio;
    }
    this.resamplePos -= channel.length;
    return true;
  }
}

registerProcessor("mic-pcm16-processor", MicPcm16Processor);
