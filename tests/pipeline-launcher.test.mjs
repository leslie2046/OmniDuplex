import test from "node:test";
import assert from "node:assert/strict";
import {mkdtempSync, mkdirSync, copyFileSync, writeFileSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {spawnSync} from "node:child_process";
test("four native profiles dispatch to the existing shared-image lifecycle",()=>{
 const root=mkdtempSync(join(tmpdir(),"omni-pipeline-"));
 try{
  mkdirSync(join(root,"scripts"));
  copyFileSync(new URL("../scripts/pipeline.sh",import.meta.url),join(root,"scripts/pipeline.sh"));
  for(const name of ["unified","stages"]){
   writeFileSync(join(root,"scripts",name+".sh"),'printf "%s|%s|%s|%s\\n" "$0" "$*" "${OMNI_PROFILE:-}" "${OMNI_MODEL:-}"\n');
  }
  const run=(...args)=>spawnSync("sh",["scripts/pipeline.sh",...args],{cwd:root,encoding:"utf8",env:{PATH:process.env.PATH}});
  for(const profile of ["e2e","minicpmo"]){
   const start=run(profile,"start");
   assert.equal(start.status,0);
   assert.equal(start.stdout.trim(),"scripts/unified.sh|start minicpmo|minicpmo|openbmb/MiniCPM-o-4_5");
   assert.equal(run(profile,"config").stdout.trim(),"scripts/unified.sh|config|minicpmo|openbmb/MiniCPM-o-4_5");
   assert.notEqual(run(profile,"restart","head").status,0);
  }
  for(const action of ["start","config","pull","stop","ps","logs","verify"]){
   const out=run("aura",action);
   assert.equal(out.status,0);
   assert.equal(out.stdout.trim(),"scripts/unified.sh|"+(action==="start"?"start aura":action)+"|aura|aurateam/AURA_2");
  }
  assert.notEqual(run("aura","restart","head").status,0);
  for(const args of [["start"],["stop"],["ps"],["config"],["verify"],["pull","talker"],["logs","aura"],["restart","code2wav"]]){
   assert.equal(run("aura_stages",...args).stdout.trim(),"scripts/stages.sh|aura "+args.join(" ")+"||");
  }
  for(const profile of ["cascade_judge_9b","cascade_judge_api"]){
   assert.equal(run(profile,"start").stdout.trim(),"scripts/stages.sh|"+profile+" start||");
  }
  assert.equal(run("build").stdout.trim(),"scripts/unified.sh|build||");
  assert.notEqual(run("unknown","start").status,0);
 }finally{rmSync(root,{recursive:true,force:true});}
});

test("native stage profiles select the correct model, stage IDs and Compose profiles",()=>{
 const root=mkdtempSync(join(tmpdir(),"omni-stages-"));
 try{
  mkdirSync(join(root,"scripts"));mkdirSync(join(root,"bin"));
  copyFileSync(new URL("../scripts/stages.sh",import.meta.url),join(root,"scripts/stages.sh"));
  writeFileSync(join(root,".env.unified"),"");
  writeFileSync(join(root,"bin","docker"),'#!/bin/sh\nprintf "%s|%s|%s|%s|%s|%s\\n" "$OMNI_STAGE_PROFILE" "$OMNI_STAGE_MODEL" "$OMNI_LLM_STAGE_ID" "$OMNI_TALKER_STAGE_ID" "$OMNI_CODEC_STAGE_ID" "$*"\n',{mode:0o755});
  const run=(...args)=>spawnSync("sh",["scripts/stages.sh",...args],{cwd:root,encoding:"utf8",env:{PATH:join(root,"bin")+":"+process.env.PATH}});
  for(const [profile,model,ids,profiles] of [
    ["aura","aurateam/AURA_2","1|2|3","--profile local-llm"],
    ["cascade_judge_9b","Qwen/Qwen3-ASR-1.7B","2|3|4","--profile judged --profile local-llm"],
    ["cascade_judge_api","Qwen/Qwen3-ASR-1.7B","2|3|4","--profile judged --profile api-llm"]]){
    const out=run(profile,"config");
    assert.equal(out.status,0,out.stderr);
    assert.equal(out.stdout.trim(),profile+"|"+model+"|"+ids+"|compose --env-file .env.unified -p omniduplex-stages -f docker-compose.stages.yml "+profiles+" config");
  }
 }finally{rmSync(root,{recursive:true,force:true});}
});
