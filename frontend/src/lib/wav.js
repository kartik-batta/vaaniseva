// Build a 16 kHz mono 16-bit PCM WAV file from Int16 frames.
export function encodeWav(frames, sampleRate = 16000) {
  const samples = frames.reduce((n, f) => n + f.length, 0)
  const buf = new ArrayBuffer(44 + samples * 2)
  const v = new DataView(buf)
  const str = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)))
  str(0, 'RIFF'); v.setUint32(4, 36 + samples * 2, true); str(8, 'WAVE')
  str(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true)
  v.setUint32(24, sampleRate, true); v.setUint32(28, sampleRate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true)
  str(36, 'data'); v.setUint32(40, samples * 2, true)
  let o = 44
  for (const f of frames) for (let i = 0; i < f.length; i++, o += 2) v.setInt16(o, f[i], true)
  return new Blob([buf], { type: 'audio/wav' })
}

// Record from the mic through the same capture worklet the live console uses.
export class TurnRecorder {
  async start() {
    this.frames = []
    this.stream = await navigator.mediaDevices.getUserMedia({
      // raw-ish capture for the benchmark: no browser noise suppression, so the recording is honest
      audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: true },
    })
    this.ctx = new AudioContext()
    await this.ctx.audioWorklet.addModule('/capture-worklet.js')
    const node = new AudioWorkletNode(this.ctx, 'capture-processor')
    // Cap in-memory capture at 5 minutes; preserve the recorded prefix and report truncation.
    this.truncated = false
    node.port.onmessage = (e) => {
      if (this.frames.length < 15000) this.frames.push(new Int16Array(e.data.pcm))
      else { this.truncated = true; this.stream?.getTracks().forEach(t => t.stop()) }
    }
    this.ctx.createMediaStreamSource(this.stream).connect(node)
  }

  async stop() {
    this.stream?.getTracks().forEach((t) => t.stop())
    if (this.ctx && this.ctx.state !== "closed") await this.ctx.close()
    const seconds = (this.frames.length * 320) / 16000
    return { blob: encodeWav(this.frames), seconds, truncated: this.truncated }
  }
}
