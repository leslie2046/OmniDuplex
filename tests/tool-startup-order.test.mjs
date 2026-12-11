import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import vm from "node:vm";
test("toolsEnabled can be called before its textual declaration during startup",()=>{
 const app=readFileSync(new URL("../webui/app.js",import.meta.url),"utf8");
 const declaration=app.match(/^function toolsEnabled\(\)\{.*\}$/m);
 assert.ok(declaration,"startup helper must be a hoisted function");
 for(const [f,m,native,expected] of [[false,false,true,false],[true,false,true,true],[false,true,true,true],[false,true,false,false]]){
  assert.equal(vm.runInNewContext("toolsEnabled();\n"+declaration[0],{$:id=>({checked:id==="functionEnabled"?f:m}),nativeCascade:()=>native}),expected);
 }
});
