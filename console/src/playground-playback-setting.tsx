import { Select } from './ui'
import type { PlaybackDiagnostics,PlaybackPreset } from './playback-buffer'

const choices:{value:PlaybackPreset;label:string}[]=[
  {value:'none',label:'不缓冲'},{value:'balanced',label:'均衡（默认）'},{value:'stable',label:'更稳'}
]
const help:Record<PlaybackPreset,string>={
  none:'不额外等待，沿用原来的浏览器排程。',
  balanced:'略等一小段再播放，兼顾延迟和网络波动。',
  stable:'多留一些缓冲，首播和断音恢复可能更慢。'
}
const ms=(value:number|null|undefined)=>value==null?'—':value+' 毫秒'

export function PlaybackBufferSetting({preset,locked,metrics,update}:{
  preset:PlaybackPreset;locked:boolean;metrics?:PlaybackDiagnostics;update:(value:PlaybackPreset)=>void
}) {
  return <div className="pgPlaybackSetting">
    <label id="pgPlaybackPresetLabel">播放缓冲</label>
    <Select<PlaybackPreset> aria-labelledby="pgPlaybackPresetLabel" aria-describedby="pgPlaybackPresetHelp"
      value={preset} options={choices} virtual={false} disabled={locked} onChange={update}/>
    <small id="pgPlaybackPresetHelp">{help[preset]} 仅保存在当前浏览器，下次语音连接生效。</small>
    <details className="pgPlaybackDiagnostics">
      <summary>播放诊断</summary>
      <dl><dt>预计首播等待</dt><dd>{ms(metrics?.estimatedStartMs)}</dd>
        <dt>额外缓冲等待</dt><dd>{ms(metrics?.initialHoldMs)}</dd>
        <dt>播放欠载</dt><dd>{metrics?.measuresUnderruns?metrics.underruns+' 次 · '+ms(metrics.underrunMs):'—'}</dd></dl>
      <small>首个音频包到浏览器排程的估算，不是扬声器实测。欠载仅统计缓冲档可识别的续播空档。</small>
    </details>
  </div>
}
