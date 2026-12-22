import assert from 'node:assert/strict'
import test from 'node:test'
import { SemanticPlayback } from '../src/semantic-playback.ts'

function fixture(percent = 0.3) {
  const tasks = new Map(), gain = []
  let seq = 0
  const control = new SemanticPlayback(percent, {
    schedule(fn, ms) { const key = ++seq; tasks.set(key, {fn, ms}); return key },
    clear(key) { tasks.delete(key) },
  }, (response, level) => gain.push([response, level]), 4000)
  return {control, tasks, gain}
}

test('unconfirmed policy cannot change audio; confirmed policy waits past speech-end', () => {
  const {control, tasks, gain} = fixture()
  control.speechStarted('user-2', 'assistant-1')
  assert.deepEqual(gain, [])
  control.setConfirmed(true)
  control.speechStarted('user-2', 'assistant-1')
  assert.deepEqual(gain, [['assistant-1', 0.3]])
  const oldTimer = Array.from(tasks.values())[0]
  control.speechStopped('user-2')
  assert.equal(control.volumeFor('assistant-1'), 0.3)
  assert.equal(Array.from(tasks.values())[0].ms, 4000)
  oldTimer.fn()
  assert.equal(control.volumeFor('assistant-1'), 0.3)
  control.restoreDecision('user-2', 'assistant-1')
  assert.deepEqual(gain, [['assistant-1', 0.3], ['assistant-1', 1]])
  assert.equal(tasks.size, 0)
})

test('stale or duplicate input cannot restore, lower, or cancel another reply', () => {
  const {control, gain} = fixture()
  control.setConfirmed(true)
  control.speechStarted('user-2', 'assistant-1')
  control.speechStarted('user-3', 'assistant-2')
  control.restoreDecision('user-2', 'assistant-2')
  control.restoreDecision('user-3', 'assistant-1')
  assert.equal(control.volumeFor('assistant-1'), 0.3)
  assert.equal(control.volumeFor('assistant-2'), 1)
  control.finished('assistant-1')
  control.restoreDecision('user-2', 'assistant-1')
  assert.deepEqual(gain, [['assistant-1', 0.3]])
})

test('lost verdict restores gain; zero only means muted gain', () => {
  const {control, tasks, gain} = fixture(0)
  control.setConfirmed(true)
  control.speechStarted('user-2', 'assistant-1')
  assert.equal(control.volumeFor('assistant-1'), 0)
  control.speechStopped('user-2')
  Array.from(tasks.values())[0].fn()
  assert.deepEqual(gain, [['assistant-1', 0], ['assistant-1', 1]])
  assert.equal(tasks.size, 0)
})
