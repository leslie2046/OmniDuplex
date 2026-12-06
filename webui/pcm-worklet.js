class PCM extends AudioWorkletProcessor {
  constructor(){super();this.buf=[];this.phase=0;this.sum=0;this.count=0;}
  process(inputs){const x=inputs[0]?.[0];if(!x)return true;
    for(const v of x){this.sum+=v;this.count++;this.phase+=16000;
      if(this.phase>=sampleRate){this.phase-=sampleRate;this.buf.push(Math.max(-32768,Math.min(32767,Math.round(this.sum/this.count*32767))));this.sum=0;this.count=0;}
      if(this.buf.length===320){const a=Int16Array.from(this.buf);this.port.postMessage(a,[a.buffer]);this.buf=[];}
    }return true;
  }
}
registerProcessor('pcm-capture',PCM);