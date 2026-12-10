import assert from "node:assert/strict";
import {test} from "node:test";
import {audioProcessingStatus,microphoneOptions} from "./audio-input.js";
test("3A reports actual values independently of requested values",()=>{
 const requested=Object.fromEntries(microphoneOptions.map(id=>[id,true]));
 const status=audioProcessingStatus(requested,{echoCancellation:true,noiseSuppression:true},{echoCancellation:true,noiseSuppression:false});
 assert.deepEqual(status.echoCancellation,{requested:true,supported:true,actual:true});
 assert.deepEqual(status.noiseSuppression,{requested:true,supported:true,actual:false});
 assert.deepEqual(status.autoGainControl,{requested:true,supported:false,actual:null});
});
test("3A before capture and disabled requests remain distinguishable",()=>{
 assert.deepEqual(audioProcessingStatus({echoCancellation:false},{echoCancellation:true}).echoCancellation,{requested:false,supported:true,actual:null});
});
