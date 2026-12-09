import assert from "node:assert/strict";
import {makeProfile,validateProfile,scrubToolConfig} from "./session-profiles.js";
const raw=JSON.stringify({mcpServers:{x:{url:"https://example.com/private?token=secret",headers:{Authorization:"Bearer secret"},allowedTools:[]}}});
const clean=scrubToolConfig(raw);
assert(!clean.includes("secret"));assert(!clean.includes("/private"));
const p=validateProfile(makeProfile("test",{cascadeLlm:"qwen",judgeKey:"secret",mcpConfig:raw}),new Set(["cascadeLlm","mcpConfig"]));
assert.equal(p.values.cascadeLlm,"qwen");assert(!("judgeKey" in p.values));
assert.throws(()=>validateProfile({version:2},new Set()));
console.log("profile tests passed");
