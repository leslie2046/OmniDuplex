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
  for(const profile of ["cascade_judge_9b","cascade_judge_api"]){
   assert.equal(run(profile,"start").stdout.trim(),"scripts/stages.sh|"+profile+" start||");
  }
  assert.equal(run("build").stdout.trim(),"scripts/unified.sh|build||");
  assert.notEqual(run("unknown","start").status,0);
 }finally{rmSync(root,{recursive:true,force:true});}
});
