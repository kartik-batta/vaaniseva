import { getWorkspace } from './access.js'

// Browser side of the voice loop: mic capture, playback, client VAD, latency metrics and reconnect.

const int16ToFloat32 = (buf) => {
  const i16 = new Int16Array(buf)
  const f32 = new Float32Array(i16.length)
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 0x8000
  return f32
}

export class LiveSession {
  constructor({ visitId, ashaId = 'asha-demo-01', lang = 'hi-IN', onEvent, onStatus, onLevel }) {
    this.workspace = getWorkspace()
    this.lang = lang
    this.visitId = visitId
    this.ashaId = ashaId
    this.onEvent = onEvent || (() => {})
    this.onStatus = onStatus || (() => {})
    this.onLevel = onLevel || (() => {})
    this.noiseGate = true
    this.ws = null
    this.stopped = true
    this.retries = 0
    // VAD + metrics state
    this.floor = 0.01
    this.speaking = false
    this.quietFrames = 0
    this.lastVoiceAt = 0
    this.lastAgentStartAt = 0
    this.agentPlaying = false
    this.bargeStartAt = null
    this.awaitingFirstAudio = false
    this.vadEndAt = null
    this.pendingPlayback = null
    this.rttMs = null
    this.pingAt = null
  }

  get resumeKey() {
    return `vaaniseva-resume-${this.workspace}-${this.visitId}`
  }

  async start() {
    this.stopped = false
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    })
    this.capCtx = new AudioContext()
    await this.capCtx.audioWorklet.addModule('/capture-worklet.js')
    const src = this.capCtx.createMediaStreamSource(this.stream)
    this.capNode = new AudioWorkletNode(this.capCtx, 'capture-processor')
    this.capNode.port.onmessage = (e) => this.onFrame(e.data)
    src.connect(this.capNode)

    this.playCtx = new AudioContext({ sampleRate: 24000 })
    await this.playCtx.audioWorklet.addModule('/playback-worklet.js')
    this.playNode = new AudioWorkletNode(this.playCtx, 'playback-processor')
    this.playNode.port.onmessage = (e) => {
      this.agentPlaying = e.data.playing
      if (e.data.playing && this.pendingPlayback) {
        const m = this.pendingPlayback; this.pendingPlayback = null
        m.playback_queue_ms = Math.max(0, Math.round(performance.now() - m.receivedAt))
        delete m.receivedAt
        this.send({type:'metric', ...m})
        this.onEvent({type:'playback_metric', ...m})
      }
    }
    this.playNode.connect(this.playCtx.destination)
    this.connect()
  }

  connect() {
    if (this.stopped || getWorkspace() !== this.workspace) return
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    const resume = sessionStorage.getItem(this.resumeKey)
    const qs = new URLSearchParams({ visit: this.visitId, asha: this.ashaId, lang: this.lang })
    if (this.workspace === 'local' && resume) qs.set('resume', resume)
    if (this.workspace !== 'local') qs.set('workspace', this.workspace)
    this.onStatus(this.retries ? 'reconnecting' : 'connecting')
    const ws = new WebSocket(`${proto}://${location.host}/ws/live?${qs}`)
    ws.binaryType = 'arraybuffer'
    ws.onmessage = (e) => this.onMessage(e.data)
    ws.onclose = (e) => {
      this.pendingPlayback = null; this.awaitingFirstAudio = false; this.vadEndAt = null
      this.playNode?.port.postMessage('flush')
      if (this.stopped) return this.onStatus('stopped')
      this.onEvent({type:'error',message:'Audio connection interrupted. Repeat unacknowledged input after reconnecting.'})
      if (e.code === 4401) { window.dispatchEvent(new Event('vaaniseva-auth-required')); return this.onStatus('disconnected') }
      if (e.code === 4403) { sessionStorage.removeItem(this.resumeKey); return this.onStatus('disconnected') }
      if (this.retries < 3) {
        this.retries += 1
        setTimeout(() => this.connect(), 500 * this.retries)
      } else {
        this.onStatus('disconnected')
      }
    }
    this.ws = ws
  }

  onFrame({ pcm, rms }) {
    const now = performance.now()
    const threshold = Math.max(0.012, this.floor * 3)
    const voiced = rms > threshold
    if (voiced) {
      if (!this.speaking) {
        this.speaking = true
        if (this.agentPlaying && this.bargeStartAt === null) this.bargeStartAt = now
      }
      this.quietFrames = 0
      this.lastVoiceAt = now
      this.vadEndAt = null
      this.awaitingFirstAudio = true
    } else {
      this.floor = this.floor * 0.995 + rms * 0.005
      if (this.speaking && ++this.quietFrames > 15) { this.speaking = false; this.vadEndAt = now }
    }
    this.onLevel(Math.min(1, rms * 8), this.speaking)
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return
    if (this.ws.bufferedAmount > 65536) {
      this.onEvent({type:'error',message:'Network too slow for live PCM. Use voice notes; unacknowledged speech must be repeated.'})
      this.ws.close(4008,'uplink congestion'); return
    }
    const gated = this.noiseGate && !this.speaking && !voiced
    this.ws.send(gated ? new ArrayBuffer(pcm.byteLength) : pcm)
  }

  onMessage(data) {
    if (data instanceof ArrayBuffer) {
      const f32 = int16ToFloat32(data)
      this.playNode.port.postMessage(f32, [f32.buffer])
      return
    }
    const evt = JSON.parse(data)
    const now = performance.now()
    if (evt.type === 'ready') {
      this.retries = 0
      this.onStatus('live')
      this.pingAt = performance.now(); this.send({type:'ping'})
    } else if (evt.type === 'pong' && this.pingAt !== null) {
      this.rttMs = Math.round(now-this.pingAt); this.pingAt = null
      this.onEvent({type:'network_metric',rtt_ms:this.rttMs})
    } else if (evt.type === 'agent_audio_start') {
      if (this.awaitingFirstAudio && this.lastVoiceAt > this.lastAgentStartAt) {
        evt.ttfa_ms = Math.round(now - this.lastVoiceAt)
        this.send({ type: 'metric', turn: evt.turn, ttfa_ms: evt.ttfa_ms,
          ...(this.vadEndAt === null ? {} : {vad_tail_ms: Math.round(this.vadEndAt-this.lastVoiceAt), after_vad_ms:Math.round(now-this.vadEndAt)}),
          ...(this.rttMs === null ? {} : {ws_rtt_ms:this.rttMs}) })
        if (!this.agentPlaying) this.pendingPlayback = {turn:evt.turn,receivedAt:now}
      }
      this.awaitingFirstAudio = false
      this.lastAgentStartAt = now
    } else if (evt.type === 'interrupted') {
      this.pendingPlayback = null
      this.playNode.port.postMessage('flush')
      if (this.bargeStartAt !== null) {
        evt.bargein_ms = Math.round(now - this.bargeStartAt)
        this.send({ type: 'metric', bargein_ms: evt.bargein_ms })
      }
      this.bargeStartAt = null
    } else if (evt.type === 'turn_complete') {
      this.bargeStartAt = null
    } else if (evt.type === 'resume_handle') {
      sessionStorage.setItem(this.resumeKey, evt.handle)
    } else if (evt.type === 'error') {
      this.onStatus('error')
    }
    this.onEvent(evt)
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(obj))
  }

  reviewIdentity(text, revision) {
    if (!this.ws || this.ws.readyState !== WebSocket.OPEN || getWorkspace() !== this.workspace) return false
    this.send({type:'review_identity',text,revision})
    return true
  }

  sendText(text) {
    this.lastVoiceAt = performance.now()
    this.vadEndAt = null
    this.awaitingFirstAudio = true
    this.send({ type: 'text', text })
  }

  async stop() {
    this.stopped = true
    try { this.send({ type: 'audio_end' }) } catch { /* ignore */ }
    this.ws?.close(1000)
    this.stream?.getTracks().forEach((t) => t.stop())
    if (this.capCtx && this.capCtx.state !== 'closed') await this.capCtx.close()
    if (this.playCtx && this.playCtx.state !== 'closed') await this.playCtx.close()
    sessionStorage.removeItem(this.resumeKey)
    this.onStatus('stopped')
  }
}

export const percentile = (arr, p) => {
  if (!arr.length) return null
  const s = [...arr].sort((a, b) => a - b)
  return s[Math.min(s.length - 1, Math.round(p * (s.length - 1)))]
}
