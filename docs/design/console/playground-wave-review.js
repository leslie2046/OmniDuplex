// RMS and peak of a local eSpeak weather prompt, quantized in 50 ms windows.
const exampleSpeech = [
  [13, 35], [21, 90], [40, 109], [32, 92], [21, 69], [3, 10], [4, 17], [29, 170],
  [63, 215], [62, 195], [57, 172], [38, 155], [9, 90], [0, 0], [0, 0], [0, 0],
  [1, 12], [12, 47], [12, 39], [24, 111], [57, 156], [44, 133], [24, 80], [16, 44],
  [14, 44], [2, 21], [22, 92], [65, 181], [52, 173], [21, 100], [17, 54], [17, 45],
  [11, 36], [24, 112], [55, 224], [49, 213], [33, 138], [5, 16], [8, 28], [8, 21],
  [31, 150], [59, 177], [61, 165], [43, 135], [22, 96], [21, 81], [40, 107], [36, 98],
  [26, 80], [10, 48], [9, 33], [12, 42], [30, 138], [43, 148], [41, 144], [24, 113],
  [23, 93], [19, 78], [8, 47], [10, 55], [12, 46], [24, 115], [42, 136], [37, 112],
  [21, 74], [3, 8], [7, 21], [21, 93], [59, 163], [48, 155], [21, 75], [17, 42],
  [10, 32], [4, 16], [14, 59], [39, 110], [34, 110], [20, 83], [17, 41], [11, 34],
  [1, 10], [23, 95], [19, 88], [2, 12], [6, 41], [32, 107], [39, 110], [25, 103],
  [18, 42], [14, 38], [2, 12], [12, 47], [12, 39], [22, 85], [41, 111], [38, 104],
  [26, 85], [13, 56], [0, 0], [0, 0], [0, 0], [0, 0], [0, 0], [0, 0],
  [0, 0], [2, 12], [7, 27], [36, 159], [55, 159], [35, 119], [20, 83], [16, 44],
  [6, 29], [3, 10], [13, 72], [38, 137], [37, 139], [25, 111], [9, 64], [12, 88],
  [40, 155], [38, 141], [25, 87], [12, 56], [21, 91], [53, 221], [57, 222], [36, 170],
  [16, 110], [22, 101], [35, 135], [39, 120], [23, 94], [15, 42], [13, 42], [1, 8],
  [5, 17], [12, 49], [26, 140], [66, 195], [65, 242], [44, 214], [5, 11], [8, 28],
  [8, 21], [25, 95], [44, 116], [40, 110], [27, 86], [11, 36], [29, 124], [30, 122],
  [19, 71], [16, 42], [11, 35], [4, 8], [7, 21], [19, 88], [38, 111], [33, 110],
  [18, 74], [17, 46], [11, 33], [15, 60], [34, 110], [40, 108], [31, 94], [21, 69],
  [0, 0], [0, 0], [0, 0], [0, 0], [0, 0], [0, 0], [0, 0], [0, 0],
  [0, 0], [0, 0],
]

const inputInterval = 50
const inputWindow = 6000
const silence = { rms: 0, peak: 0 }
const minimumDb = -60

function inputDb(value) {
  return 20 * Math.log10(Math.min(1, value))
}

function exampleInput(getVolume) {
  let index = 0
  return () => {
    const sample = exampleSpeech[index] ?? [0, 0]
    index = (index + 1) % (exampleSpeech.length + 24)
    const gain = getVolume() / 255
    return { rms: sample[0] * gain, peak: sample[1] * gain }
  }
}

function previewMicrophone() {
  const context = new AudioContext()
  const resumed = context.resume().then(() => true, () => false)
  let stream
  let closed = false

  function close() {
    closed = true
    stream?.getTracks().forEach(track => track.stop())
    if (context.state !== 'closed') void context.close().catch(() => {})
  }

  const capture = navigator.mediaDevices.getUserMedia({ audio: { autoGainControl: false, echoCancellation: true } })
    .then(async input => {
      stream = input
      if (closed) {
        close()
        return null
      }
      const ready = await resumed
      if (closed) return null
      if (!ready) throw new Error('Unable to start the audio analyser')
      const analyser = context.createAnalyser()
      analyser.fftSize = 2048
      const silentOutput = context.createGain()
      silentOutput.gain.value = 0
      context.createMediaStreamSource(input).connect(analyser)
      analyser.connect(silentOutput).connect(context.destination)
      const buffer = new Float32Array(analyser.fftSize)
      return {
        sample() {
          analyser.getFloatTimeDomainData(buffer)
          let squares = 0
          let peak = 0
          for (const value of buffer) {
            squares += value * value
            peak = Math.max(peak, Math.abs(value))
          }
          return { rms: Math.sqrt(squares / buffer.length), peak }
        },
        mute(muted) {
          input.getAudioTracks().forEach(track => { track.enabled = !muted })
        },
      }
    }).catch(error => {
      close()
      throw error
    })
  return { capture, close }
}

function createInputWave(svg, meter) {
  const namespace = svg.namespaceURI
  const make = (tag, attributes = {}) => {
    const element = document.createElementNS(namespace, tag)
    for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value)
    return element
  }
  const history = new Float32Array(inputWindow / inputInterval)
  const detail = make('linearGradient', { id: 'od-input-history' })
  const stops = Array.from({ length: 41 }, (_, index) =>
    make('stop', { offset: index / 40, 'stop-color': 'currentColor', 'stop-opacity': .44 }))
  detail.append(...stops)
  const mask = make('mask', { id: 'od-input-mask', 'mask-type': 'alpha', maskUnits: 'userSpaceOnUse', x: 0, y: 0, width: 680, height: 220 })
  mask.append(make('rect', { width: 680, height: 220, fill: 'url(#od-input-history)' }))
  svg.querySelector('defs').append(detail, mask)
  const lines = make('g', { 'data-wave-lines': '' })
  lines.append(...svg.querySelectorAll('polyline'))
  svg.append(lines)

  let tick
  let amplitude = 1
  let meterFrames = 0
  function draw() {
    lines.setAttribute('transform', `translate(0 110) scale(1 ${amplitude.toFixed(3)}) translate(0 -110)`)
    for (const [index, stop] of stops.entries()) {
      const sample = Math.round(index / (stops.length - 1) * (history.length - 1))
      stop.setAttribute('stop-opacity', (.44 + .56 * history[sample]).toFixed(3))
    }
  }

  function reset() {
    history.fill(0)
    amplitude = .54
    meterFrames = 0
    meter.textContent = '−∞ dBFS'
    lines.setAttribute('mask', 'url(#od-input-mask)')
    draw()
  }

  return {
    start(read) {
      clearInterval(tick)
      reset()
      tick = setInterval(() => {
        const input = read()
        const db = inputDb(input.rms)
        const peakDb = inputDb(input.peak)
        const level = Math.max(0, (db - minimumDb) / -minimumDb) ** 1.5
        const peak = Math.max(0, (peakDb - minimumDb) / -minimumDb) ** 1.5
        const energy = .72 * level + .28 * peak
        history.copyWithin(0, 1)
        history[history.length - 1] = energy
        const next = .54 + .58 * energy
        amplitude += (next - amplitude) * (next > amplitude ? .32 : .14)
        if (input.muted || meterFrames % 4 === 0) {
          const label = input.muted ? '已静音' : db <= minimumDb ? '−∞ dBFS' : `${Math.round(db).toString().replace('-', '−')} dBFS`
          if (meter.textContent !== label) meter.textContent = label
        }
        meterFrames += 1
        draw()
      }, inputInterval)
    },
    reset,
    stop() {
      clearInterval(tick)
      lines.removeAttribute('transform')
      lines.removeAttribute('mask')
      meter.textContent = '−∞ dBFS'
    },
  }
}
