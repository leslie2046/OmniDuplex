import { strict as assert } from "node:assert";
import { test } from "node:test";
import { buildSessionPrompt } from "../webui/session-prompt.js";

test("voice-only sessions stay silent on camera-only input and use the latest utterance", () => {
  const prompt = buildSessionPrompt({ instructions: "你是中文助手", visionMode: null });
  assert.match(prompt, /你是中文助手/);
  assert.match(prompt, /本轮最新的用户话语/);
  assert.match(prompt, /自己的播报回声/);
  assert.match(prompt, /用户未说话、只有画面时输出 <\|silent\|>/);
  assert.doesNotMatch(prompt, /新视觉交互事件/);
});

test("explicitly enabled mixed vision responds to new events without repeating them", () => {
  const prompt = buildSessionPrompt({
    instructions: "你是中文助手",
    lengthPreference: "按要求讲故事",
    toolsEnabled: true,
    visionMode: "both",
  });
  assert.match(prompt, /新视觉交互事件/);
  assert.match(prompt, /同一事件持续出现时输出 <\|silent\|>/);
  assert.match(prompt, /按要求讲故事/);
  assert.match(prompt, /使用已提供的工具/);
  assert.doesNotMatch(prompt, /用户未说话、只有画面时输出/);
});
