// Per-response local gain only. No response.cancel, no parser for an affirmative
// server verdict, and no acknowledgement or scheduling changes. The call site
// must enable this controller only after the server confirms semantic policy.
type GainTarget = (response: string, fraction: number) => void
type Timer = {schedule: (callback: () => void, delay: number) => unknown; clear: (id: unknown) => void}
type Pending = {response: string; input: string; awaiting: boolean; timer?: unknown}

const id = (value: unknown): value is string =>
  typeof value === 'string' && value.length > 0 && value.length <= 256

export class SemanticPlayback {
  private pending?: Pending
  private volume: number
  private timer: Timer
  private target: GainTarget
  private timeoutMs: number
  private enabled = false

  constructor(volume: number, timer: Timer, target: GainTarget, timeoutMs: number) {
    this.volume = Number.isFinite(volume) ? Math.max(0, Math.min(1, volume)) : 0.3
    this.timer = timer
    this.target = target
    this.timeoutMs = Number.isFinite(timeoutMs) && timeoutMs > 0 && timeoutMs <= 30_000 ? timeoutMs : 5000
  }

  setConfirmed(enabled: boolean) {
    this.enabled = enabled
    if (!enabled) this.reset()
  }

  speechStarted(input: unknown, playingResponse: unknown) {
    if (!this.enabled || !id(input) || !id(playingResponse) || this.pending) return
    const pending: Pending = {input, response: playingResponse, awaiting: false}
    this.pending = pending
    this.target(playingResponse, this.volume)
    this.arm(pending, 30_000) // a missing speech stop must not hold volume indefinitely
  }

  speechStopped(input: unknown) {
    const pending = this.pending
    if (!pending || pending.input !== input || pending.awaiting) return
    pending.awaiting = true
    this.arm(pending, this.timeoutMs) // keep the same low gain while awaiting an answer
  }

  restoreDecision(input: unknown, response: unknown) {
    const pending = this.pending
    if (pending && pending.input === input && pending.response === response) this.reset()
  }

  finished(response: string) {
    // Audio that actually drained or was cancelled is no longer restorable.
    if (this.pending?.response === response) this.reset(false)
  }

  volumeFor(response: string): number {
    return this.pending?.response === response ? this.volume : 1
  }

  reset(restore = true) {
    const pending = this.pending
    if (!pending) return
    this.pending = undefined
    if (pending.timer !== undefined) this.timer.clear(pending.timer)
    if (restore) this.target(pending.response, 1)
  }

  private arm(pending: Pending, delay: number) {
    if (pending.timer !== undefined) this.timer.clear(pending.timer)
    const ticket = this.timer.schedule(() => {
      if (this.pending === pending && pending.timer === ticket) this.reset()
    }, delay)
    pending.timer = ticket
  }
}
