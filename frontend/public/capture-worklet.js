// Captures mic audio, downsamples to 16 kHz mono Int16 and posts 20 ms frames with their RMS level.
class CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    this.ratio = sampleRate / 16000
    this.frame = new Int16Array(320) // 20 ms at 16 kHz
    this.idx = 0
    this.acc = 0
    this.accN = 0
    this.pos = 0
    this.sumSq = 0
  }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0]
    if (!ch) return true
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i]
      this.accN++
      this.pos += 1
      if (this.pos >= this.ratio) {
        this.pos -= this.ratio
        const s = Math.max(-1, Math.min(1, this.acc / this.accN))
        this.acc = 0
        this.accN = 0
        this.sumSq += s * s
        this.frame[this.idx++] = s < 0 ? s * 0x8000 : s * 0x7fff
        if (this.idx === this.frame.length) {
          const rms = Math.sqrt(this.sumSq / this.frame.length)
          this.port.postMessage({ pcm: this.frame.buffer.slice(0), rms })
          this.idx = 0
          this.sumSq = 0
        }
      }
    }
    return true
  }
}
registerProcessor('capture-processor', CaptureProcessor)
