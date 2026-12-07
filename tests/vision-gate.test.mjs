import assert from "node:assert/strict";
import {visionEligible} from "../webui/vision-gate.mjs";
const base={enabled:true,configured:true,ready:true,camera:true,smartTurn:true,voicePending:false,busy:false,inFlight:false,quietMs:800,sinceCommitMs:1000,intervalMs:1000,sincePlaybackMs:3000,cooldownMs:3000,bufferedFrame:true};
assert.equal(visionEligible(base),true);
for(const field of ["enabled","configured","ready","camera","smartTurn","bufferedFrame"])assert.equal(visionEligible({...base,[field]:false}),false,field);
for(const field of ["voicePending","busy","inFlight"])assert.equal(visionEligible({...base,[field]:true}),false,field);
for(const [field,value] of [["quietMs",799],["sinceCommitMs",999],["sincePlaybackMs",2999]])assert.equal(visionEligible({...base,[field]:value}),false,field);
console.log("vision gate tests passed");
