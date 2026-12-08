import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate } from "node:timers/promises";

import { ToolLoop } from "../webui/tool-loop.js";

test("tool expiry aborts only that tool and waits for the other result's server acknowledgement", async () => {
  const sent = [], records = [], signals = {}, finish = {};
  const loop = new ToolLoop({
    send: event => Boolean(sent.push(event)),
    current: id => id === "resp",
    canFollow: () => true,
    turn: () => "turn",
    status: () => {},
    record: record => records.push(record),
    execute: (name, args, signal) => new Promise(resolve => {
      signals[name] = signal;
      finish[name] = resolve;
    }),
  });
  for (const name of ["slow", "fast"]) {
    loop.call({ response_id: "resp", item: { call_id: name, name, arguments: "{}" } });
  }
  await setImmediate();
  finish.fast('{"ok":true}');
  await setImmediate();
  assert.deepEqual(sent.map(event => event.item?.call_id), ["fast"]);
  loop.done({ response: { id: "resp", status: "completed" } });
  loop.settle("slow", "timed_out");
  assert.equal(signals.slow.aborted, true);
  assert.equal(signals.fast.aborted, false);
  assert.equal(sent.length, 1);
  loop.settle("fast", "accepted");
  loop.settle("fast", "accepted");
  finish.slow('{"ok":true}');
  await setImmediate();
  assert.deepEqual(sent.map(event => event.type), ["conversation.item.create", "response.create"]);
  assert.deepEqual(records.map(record => record.type), ["tool.start", "tool.start", "tool.timeout", "tool.finish"]);
  assert.equal(loop.takeFollowup(), "turn");
  assert.equal(loop.busy, false);
});
