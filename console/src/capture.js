// AudioWorklet runs at the device rate. Average samples into 20 ms PCM16 frames.
class Capture extends AudioWorkletProcessor {
  frame = new Int16Array(320)
  index = 0
  phase = 0
  sum = 0
  count = 0
  process(inputs) {
    const channel = inputs[0]?.[0]
    if (!channel) return true
    for (const sample of channel) {
      this.sum += sample
      this.count++
      this.phase += 16000
      if (this.phase < sampleRate) continue
      this.phase -= sampleRate
      this.frame[this.index++] = Math.max(-32768, Math.min(32767, this.sum / this.count * 32768))
      this.sum = this.count = 0
      if (this.index === this.frame.length) {
        this.port.postMessage(this.frame.buffer)
        this.index = 0
      }
    }
    return true
  }
}
registerProcessor('capture', Capture)
