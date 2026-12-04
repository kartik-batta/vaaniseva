// Plays queued 24 kHz Float32 chunks; "flush" drops everything instantly for barge-in.
class PlaybackProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    this.queue = []
    this.offset = 0
    this.playing = false
    this.port.onmessage = (e) => {
      if (e.data === 'flush') {
        this.queue = []
        this.offset = 0
      } else {
        this.queue.push(e.data)
      }
    }
  }
  process(_inputs, outputs) {
    const out = outputs[0][0]
    let i = 0
    while (i < out.length && this.queue.length) {
      const buf = this.queue[0]
      const n = Math.min(out.length - i, buf.length - this.offset)
      out.set(buf.subarray(this.offset, this.offset + n), i)
      i += n
      this.offset += n
      if (this.offset >= buf.length) {
        this.queue.shift()
        this.offset = 0
      }
    }
    if (i < out.length) out.fill(0, i)
    const nowPlaying = i > 0
    if (nowPlaying !== this.playing) {
      this.playing = nowPlaying
      this.port.postMessage({ playing: nowPlaying })
    }
    return true
  }
}
registerProcessor('playback-processor', PlaybackProcessor)
