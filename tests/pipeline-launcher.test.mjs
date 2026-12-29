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
  copyFileSync(new URL("../scripts/build_env.py",import.meta.url),join(root,"scripts/build_env.py"));
  copyFileSync(new URL("../scripts/pipeline_config.py",import.meta.url),join(root,"scripts/pipeline_config.py"));
  copyFileSync(new URL("../scripts/shared_smoke.py",import.meta.url),join(root,"scripts/shared_smoke.py"));
  writeFileSync(join(root,"instances.yaml"),'{"shared-example":"cascade_shared"}\n');
  for(const name of ["_unified","_stages"]){
   writeFileSync(join(root,"scripts",name+".sh"),'printf "%s|%s|%s|%s\\n" "$0" "$*" "${OMNI_PROFILE:-}" "${OMNI_MODEL:-}"\n');
  }
  const run=(...args)=>spawnSync("sh",["scripts/pipeline.sh",...args],{cwd:root,encoding:"utf8",env:{PATH:process.env.PATH,NODE_AGENT_CONFIG:"instances.yaml"}});
  for(const profile of ["e2e"]){
   const start=run(profile,"start");
   assert.equal(start.status,0);
   assert.equal(start.stdout.trim(),"scripts/_unified.sh|start minicpmo|minicpmo|openbmb/MiniCPM-o-4_5");
   assert.equal(run(profile,"config").stdout.trim(),"scripts/_unified.sh|config|minicpmo|openbmb/MiniCPM-o-4_5");
   assert.notEqual(run(profile,"restart","head").status,0);
  }
  for(const profile of ["aura"]){
   for(const args of [["start"],["stop"],["ps"],["config"],["verify"],["pull"],["logs"],["pull","talker"],["logs","aura"],["restart","code2wav"]]){
    const out=run(profile,...args);
    assert.equal(out.status,0,out.stderr);
    assert.equal(out.stdout.trim(),"scripts/_stages.sh|aura "+args.join(" ")+"||");
   }
  }
  for(const profile of ["cascade_judge_9b","cascade"]){
   assert.equal(run(profile,"start").stdout.trim(),"scripts/_stages.sh|"+profile+" start||");
  }
  assert.equal(run("instance","shared-example","pull").stdout.trim(),"scripts/_stages.sh|cascade pull||");
  const smoke=run("cascade","smoke","--help");
  assert.equal(smoke.status,0,smoke.stderr);
  assert.match(smoke.stdout,/--single-slot/);
  const oldCommand=run("cascade_shared","pull");
  assert.equal(oldCommand.status,2);
  assert.match(oldCommand.stderr,/pipeline\.sh cascade smoke/);
  assert.doesNotMatch(oldCommand.stderr,/cascade_shared/);
  assert.equal(run("build").stdout.trim(),"scripts/_unified.sh|build||");
  assert.notEqual(run("cascade_judge_api","start").status,0);
  assert.notEqual(run("unknown","start").status,0);
  assert.notEqual(run("aura_stages","start").status,0);
  assert.notEqual(run("minicpmo","start").status,0);
 }finally{rmSync(root,{recursive:true,force:true});}
});

test("native stage profiles select the correct model, stage IDs and Compose profiles",()=>{
 const root=mkdtempSync(join(tmpdir(),"omni-stages-"));
 try{
  mkdirSync(join(root,"scripts"));mkdirSync(join(root,"bin"));
  copyFileSync(new URL("../scripts/_stages.sh",import.meta.url),join(root,"scripts/_stages.sh"));
  writeFileSync(join(root,".env.pipeline"),"");
  writeFileSync(join(root,"bin","docker"),'#!/bin/sh\nprintf "%s|%s|%s|%s|%s|%s\\n" "$OMNI_STAGE_PROFILE" "$OMNI_STAGE_MODEL" "$OMNI_LLM_STAGE_ID" "$OMNI_TALKER_STAGE_ID" "$OMNI_CODEC_STAGE_ID" "$*"\n',{mode:0o755});
  const run=(...args)=>spawnSync("sh",["scripts/_stages.sh",...args],{cwd:root,encoding:"utf8",env:{PATH:join(root,"bin")+":"+process.env.PATH}});
  for(const [profile,model,ids,profiles] of [
    ["aura","aurateam/AURA_2","1|2|3","--profile local-llm"],
    ["cascade_judge_9b","Qwen/Qwen3-ASR-0.6B","2|3|4","--profile judged --profile local-llm"],
    ["cascade","Qwen/Qwen3-ASR-0.6B","2|3|4","--profile api-asr --profile judged --profile local-llm --profile api-llm"]]){
    const out=run(profile,"config");
    assert.equal(out.status,0,out.stderr);
    const ttsProfiles = profile === "cascade" ? "--profile api-tts --profile local-tts" : "--profile local-tts";
    assert.equal(out.stdout.trim(),(profile==="cascade"?"cascade_judge_9b":profile)+"|"+model+"|"+ids+"|compose --env-file .env.pipeline -p omniduplex-stages -f docker-compose.stages.yml "+ttsProfiles+" "+profiles+" config");
  }
  writeFileSync(join(root,".env.pipeline"),"OMNI_LOCAL_ASR_MODEL=Qwen/Qwen3-ASR-1.7B\nOMNI_LOCAL_TTS_MODEL=Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice\n");
  assert.match(run("cascade","config").stdout,/cascade_judge_9b\|Qwen\/Qwen3-ASR-1.7B\|/);
  writeFileSync(join(root,".env.pipeline"),"OMNI_LOCAL_TTS_MODEL=Qwen/invalid\n");
  assert.equal(run("cascade","config").status,2);
 }finally{rmSync(root,{recursive:true,force:true});}
});
