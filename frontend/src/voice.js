// Voice in and out. Speech-to-text prefers the backend's local transcriber (private, works in any
// browser); without it, the browser's own recogniser (Chrome, Edge). Text-to-speech uses the
// voices built into the OS, so replies can be read aloud offline.

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition
let browserRecognizerBroken = false // e.g. embedded browsers that have the API but no speech service
let localTranscriber = null // null = not checked yet
const checkLocal = fetch('/api/transcribe').then((r) => r.json()).then((d) => { localTranscriber = !!d.local })
  .catch(() => { localTranscriber = false })

export function canSpeak() {
  return 'speechSynthesis' in window
}

function pickVoice() {
  const voices = window.speechSynthesis.getVoices()
  const en = voices.filter((v) => v.lang?.toLowerCase().startsWith('en'))
  return en.find((v) => /natural|online/i.test(v.name)) || en.find((v) => v.default) || en[0] || voices[0]
}

export function speak(text) {
  if (!canSpeak() || !text) return
  const plain = text
    .replace(/```[\s\S]*?```/g, ' code block ')
    .replace(/[`*_#>[\]()]/g, '')
    .replace(/https?:\/\/\S+/g, 'a link')
    .slice(0, 1200)
  window.speechSynthesis.cancel()
  const u = new SpeechSynthesisUtterance(plain)
  const voice = pickVoice()
  if (voice) u.voice = voice
  u.rate = 1.05
  window.speechSynthesis.speak(u)
}

export function stopSpeaking() {
  if (canSpeak()) window.speechSynthesis.cancel()
}

// Start listening. Calls onPartial(text) while you talk and onFinal(text) once you stop.
// Returns a stop() function. onState('listening' | 'transcribing' | 'idle').
export function listen({ onPartial, onFinal, onError, onState }) {
  stopSpeaking()
  if (localTranscriber === null) { // first click before the check came back: wait for it
    let stop = null, cancelled = false
    checkLocal.then(() => { if (!cancelled) stop = listen({ onPartial, onFinal, onError, onState }) })
    return () => { cancelled = true; stop?.() }
  }
  if (localTranscriber || !Recognition || browserRecognizerBroken) return listenWithRecorder({ onFinal, onError, onState })
  return listenWithBrowser({ onPartial, onFinal, onError, onState })
}

function listenWithBrowser(cb) {
  const rec = new Recognition()
  rec.lang = navigator.language || 'en-US'
  rec.interimResults = true
  rec.continuous = false
  let finalText = '', fellBack = false, stopFallback = null
  rec.onresult = (e) => {
    let interim = ''
    for (const r of e.results) (r.isFinal ? (finalText += r[0].transcript) : (interim += r[0].transcript))
    cb.onPartial?.((finalText + interim).trim())
  }
  rec.onerror = (e) => {
    if (['network', 'service-not-allowed', 'language-not-supported'].includes(e.error)) {
      browserRecognizerBroken = true // this browser can't do it — record and transcribe locally instead
      fellBack = true
      stopFallback = listenWithRecorder(cb)
    } else if (e.error !== 'no-speech' && e.error !== 'aborted') {
      cb.onError?.(e.error === 'not-allowed' ? 'Microphone access was blocked — allow it in the browser.' : `Speech error: ${e.error}`)
    }
  }
  rec.onend = () => {
    if (fellBack) return
    cb.onState?.('idle')
    if (finalText.trim()) cb.onFinal?.(finalText.trim())
  }
  rec.start()
  cb.onState?.('listening')
  return () => (stopFallback ? stopFallback() : rec.stop())
}

function listenWithRecorder(cb) {
  let stopped = false, recorder = null, stream = null, timer = null, audioCtx = null, raf = 0
  const finish = () => {
    if (stopped) return
    stopped = true
    clearTimeout(timer)
    cancelAnimationFrame(raf)
    audioCtx?.close().catch(() => {})
    if (recorder?.state === 'recording') recorder.stop()
    else cb.onState?.('idle')
  }
  // Stop by itself after ~1.4 s of quiet once you've started talking (or 8 s of nothing at all).
  const watchSilence = (s) => {
    try {
      audioCtx = new AudioContext()
      const analyser = audioCtx.createAnalyser()
      analyser.fftSize = 1024
      audioCtx.createMediaStreamSource(s).connect(analyser)
      const buf = new Float32Array(analyser.fftSize)
      const started = performance.now()
      let heard = false, quietSince = performance.now()
      const tick = () => {
        if (stopped) return
        analyser.getFloatTimeDomainData(buf)
        const rms = Math.sqrt(buf.reduce((a, v) => a + v * v, 0) / buf.length)
        const now = performance.now()
        if (rms > 0.02) { heard = true; quietSince = now }
        if ((heard && now - quietSince > 1400) || (!heard && now - started > 8000)) return finish()
        raf = requestAnimationFrame(tick)
      }
      raf = requestAnimationFrame(tick)
    } catch { /* no Web Audio: the user clicks the mic again to stop */ }
  }
  navigator.mediaDevices?.getUserMedia({ audio: true }).then((s) => {
    stream = s
    if (stopped) return s.getTracks().forEach((t) => t.stop())
    const chunks = []
    recorder = new MediaRecorder(s)
    recorder.ondataavailable = (e) => e.data.size && chunks.push(e.data)
    recorder.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop())
      cb.onState?.('transcribing')
      try {
        const body = new FormData()
        body.append('file', new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }), 'speech.webm')
        const r = await fetch('/api/transcribe', { method: 'POST', body })
        const data = await r.json()
        if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`)
        if (data.text?.trim()) cb.onFinal?.(data.text.trim())
      } catch (err) {
        cb.onError?.(String(err.message || err))
      } finally {
        cb.onState?.('idle')
      }
    }
    recorder.start()
    cb.onState?.('listening')
    watchSilence(s)
    timer = setTimeout(finish, 30000) // safety cap: 30 s per message
  }).catch(() => {
    cb.onError?.('This window can\'t use the microphone. Open http://localhost:8000 in Chrome or Edge and allow the mic there.')
    cb.onState?.('idle')
  })
  if (!navigator.mediaDevices) {
    cb.onError?.('This browser has no microphone access.')
    cb.onState?.('idle')
  }
  return finish
}
