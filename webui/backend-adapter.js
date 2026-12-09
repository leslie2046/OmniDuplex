export const backends={
 aura:{model:"aurateam/AURA_2",label:"AURA 2.0 · Qwen3.5",name:"AURA",path:"/v1/realtime"},
 minicpm:{model:"openbmb/MiniCPM-o-4_5",label:"MiniCPM-o 4.5 · Native Duplex",name:"MiniCPM",path:"/e2e/v1/realtime"},
};
export function nativeSession(instructions){
 return {model:backends.minicpm.model,modalities:["text","audio"],instructions,input_audio_format:"pcm16",output_audio_format:"pcm16",sample_rate_hz:16000,turn_detection:null,overlap_policy:"listen_only",playback_commit_policy:"ack_only",extra_body:{force_listen_count:0}};
}
export function nativeFrameBoundary(endSamples,period=1000){return endSamples>0&&endSamples%(period*16)===0;}
