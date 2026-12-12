import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
const html=readFileSync(new URL("./index.html",import.meta.url),"utf8");
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
assert.equal(ids.length,new Set(ids).size,"unique DOM IDs");
for(const pane of ["pipeline","voice","asr","llm","tts","tools"]){
 assert(html.includes('data-settings-pane="'+pane+'"'));
 assert(html.includes('data-settings-link="'+pane+'"'));
}
for(const [id,pane] of Object.entries({backendSelect:"pipeline",cascadeInputMode:"pipeline",outputMode:"pipeline",cascadeLlm:"llm",judgeModel:"llm",cascadeJudge:"llm",speaker:"tts",playbackInitial:"tts",cascadeToolMode:"tools",mcpConfig:"tools",cascadeSmart:"voice",nativeOverlap:"voice",nativeEagerness:"voice"})){
 assert(ids.includes(id),id);
 const before=html.slice(0,html.indexOf('id="'+id+'"'));
 const sections=[...before.matchAll(/data-settings-pane="([^"]+)"/g)];
 assert.equal(sections.at(-1)?.[1],pane,id);
}
for(const id of ["nativePipelineSummary","nativeApply","nativeResetSession","nativeApplyStatus","profileName","profileSelect","profileSave","profileApply","profileDelete","profileExport","profileImport","profileStatus"]){
 assert(!ids.includes(id),id);
}
console.log("Settings layout checks passed");
