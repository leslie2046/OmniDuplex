import { Select,Slider } from './ui'
import { playbackPresets,type PlaybackPreset } from './playback-buffer'

const choices:{value:PlaybackPreset;label:string}[]=[
  {value:'none',label:'不缓冲'},{value:'balanced',label:'均衡（默认）'},{value:'stable',label:'更稳'}
]
const help:Record<PlaybackPreset,string>={
  none:'不额外等待，沿用原来的浏览器排程。',
  balanced:'略等一小段再播放，兼顾延迟和网络波动。',
  stable:'多留一些缓冲，首播和断音恢复可能更慢。'
}
const rows=[['P1 · 首播攒包','initial'],['P2 · 欠载恢复','refill'],['P3 · 等待上限','wait'],['P4 · 自适应','adaptive']] as const
const columns=['none','balanced','stable'] as const
const titles={none:'不缓冲',balanced:'均衡',stable:'更稳'}
const duckKey='omniduplex.playground.semantic-duck-percent'

export function loadDuckVolume(){
  try{
    const saved=localStorage.getItem(duckKey)
    if(saved!==null&&/^[0-9]{1,3}$/.test(saved)&&Number(saved)<=100)return Number(saved)
  }catch{/* Keep default on inaccessible browser storage. */}
  return 30
}
export function saveDuckVolume(value:number){
  try{localStorage.setItem(duckKey,String(value))}catch{/* Keep in-page selection. */}
}

export function PlaybackBufferSetting({preset,locked,audioOut,update}:{
  preset:PlaybackPreset;locked:boolean;audioOut:boolean;update:(value:PlaybackPreset)=>void
}) {
  return <div className="pgPlaybackSetting">
    <label id="pgPlaybackPresetLabel">播放缓冲</label>
    <Select<PlaybackPreset> aria-labelledby="pgPlaybackPresetLabel" aria-describedby="pgPlaybackPresetHelp"
      value={preset} options={choices} virtual={false} disabled={locked} onChange={update}/>
    <small id="pgPlaybackPresetHelp">{help[preset]} 仅保存在当前浏览器，下次语音连接生效。</small>
    <small role="status">{locked?(audioOut?'本次生效：'+titles[preset]+'（通话中不可调整）':'本次语音输出关闭；启用后使用：'+titles[preset]):'下次连接：'+titles[preset]}</small>
  </div>
}

export function PlaybackBufferDetails({preset}:{preset:PlaybackPreset}){
  return <details className="pgSettingsSection">
    <summary>三档参数对照</summary>
    <table className="pgPlaybackPresets" aria-label="三档播放缓冲参数">
      <thead><tr><th scope="col">参数</th>{columns.map(col=><th key={col} scope="col"
        aria-current={col===preset?'true':undefined} data-selected={col===preset}>{titles[col]}
        {col==='balanced'&&<><br/><small>默认</small></>}</th>)}</tr></thead>
      <tbody>{rows.map(([title,key])=><tr key={key}><th scope="row">{title}</th>{columns.map(col=>
        <td key={col} data-selected={col===preset}>{key==='adaptive'?(col==='none'?'关':'开'):
          col==='none'?'不适用':playbackPresets[col][key]+' ms'}</td>)}</tr>)}</tbody>
    </table>
    <small>P1、P2 是攒够的音频时长，不是固定等待；P3 是单次攒包等待上限。只影响浏览器播放排程，不改变首包到达时间或应用设置。</small>
  </details>
}

export function DuckVolumeSetting({value,locked,update}:{value:number;locked:boolean;update:(value:number)=>void}){
  return <div className="pgPlaybackSetting pgClientDuck">
    <label htmlFor="pg-duck-volume">降低音量至 <output>{value}%</output></label>
    <Slider id="pg-duck-volume" ariaLabelForHandle="降低音量至" min={0} max={100} value={value} disabled={locked} onChange={update}/>
    <small>开口后先降低旧回复音量，Judge 确认接话才会停止旧回复，否则恢复。比例只保存在当前浏览器，下次语音连接生效。</small>
  </div>
}
