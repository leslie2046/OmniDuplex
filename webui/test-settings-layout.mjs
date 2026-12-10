import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
const html=readFileSync(new URL("./index.html",import.meta.url),"utf8");
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
assert.equal(ids.length,new Set(ids).size,"unique DOM IDs");
for(const pane of ["voice","asr","llm","judge","tts","tools","vision","profiles"]){
 assert(html.includes('data-settings-pane="'+pane+'"'));
 assert(html.includes('data-settings-link="'+pane+'"'));
}
for(const [id,pane] of Object.entries({cascadeLlm:"llm",judgeModel:"judge",cascadeJudge:"judge",speaker:"tts",playbackInitial:"tts",cascadeToolMode:"tools",mcpConfig:"tools",cascadeSmart:"voice",nativeOverlap:"voice",nativeEagerness:"voice",nativeApply:"llm",nativeResetSession:"llm",backendSelect:"voice"})){
 const before=html.slice(0,html.indexOf('id="'+id+'"'));
 const sections=[...before.matchAll(/data-settings-pane="([^"]+)"/g)];
 assert.equal(sections.at(-1)?.[1],pane,id);
}
console.log("Settings layout checks passed");
