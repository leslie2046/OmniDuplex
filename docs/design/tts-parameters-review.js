/* Mock data for design review. No deployment requests are made. */
const ttsReview = (() => {
  const escape = value => String(value).replace(/[&<>"']/g, ch => ({
    '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'
  }[ch]));
  const choice = (id, label, value, options, hint = '') => ({id, label, value, options, hint});
  const number = (id, label, value, min, max, step, unit = '', hint = '') =>
    ({id, label, value, min, max, step, unit, hint});
  const speaker = (value, options) => choice('voice', '音色', value, options);
  const language = (value, options, hint) => choice('language', '合成语言', value, options, hint);
  const instruction = {
    id:'instructions', label:'语音合成提示词', value:'', text:true, maxLength:1000,
    hint:'描述语气、情绪或播报风格。开启覆盖后留空，使用模型默认风格。',
    example:'例如：用温和、清晰的语气朗读，句末自然停顿。'
  };
  const filter = {...choice('markdown', 'Markdown 朗读预处理', 'off', [['off','关闭'],['on','开启']]), advanced:true};
  const ratio = (id, label) => number(id, label, 1, .5, 2, .05, '×');
  const volume = () => number('volume', '音量', 50, 0, 100, 1);
  const languages = [['Auto','自动'],['Chinese','中文'],['English','英语'],['Japanese','日语'],['Korean','韩语']];
  const localVoice = speaker('Vivian', [['Vivian','Vivian · 普通话'],['Serena','Serena · 普通话'],['Uncle_Fu','Uncle_Fu · 普通话'],['Dylan','Dylan · 北京话'],['Eric','Eric · 四川话'],['Ryan','Ryan · 英语'],['Aiden','Aiden · 英语'],['Ono_Anna','Ono_Anna · 日语'],['Sohee','Sohee · 韩语']]);
  const localModel = 'Qwen3-TTS-12Hz-1.7B-CustomVoice';
  const localFields = [localVoice, instruction, language('Chinese',languages)];
  const profiles = {
    qwen_realtime: {label:'千问 Realtime', model:'qwen3-tts-flash-realtime', fields:[
      speaker('Cherry', [['Cherry','Cherry · 芊悦'],['Serena','Serena · 苏瑶'],['Aiden','Aiden'],['Eldric Sage','Eldric Sage']]),
      language('Auto', languages), ratio('rate','语速'), ratio('pitch','音调'), volume()
    ]},
    qwen_audio: {label:'千问 Audio 3.1', model:'qwen-audio-3.1-tts-flash', fields:[
      speaker('longanhuan_v3.1',[['longanhuan_v3.1','龙安欢 · longanhuan_v3.1'],['longanlingxin_v3.1','龙安灵心 · longanlingxin_v3.1']]),
      {...instruction,value:'用自然、平稳的语气播报，在句末稍作停顿。'},
      language('Auto',[['Auto','自动'],['zh','中文'],['en','英语'],['ko','韩语']],'可选语种随音色变化。'),
      ratio('rate','语速'), ratio('pitch','音调'), volume(), filter
    ]},
    cosyvoice: {label:'CosyVoice', model:'cosyvoice-v3-flash', fields:[
      speaker('longanyang',[['longanyang','龙安洋 · longanyang'],['longanhuan_v3','龙安欢 · longanhuan_v3']]),
      instruction, language('Auto',[['Auto','自动'],['zh','中文'],['en','英语']]),
      ratio('rate','语速'), ratio('pitch','音调'), volume(), filter
    ]},
    volcengine: {label:'火山引擎 · 豆包', model:'seed-tts-2.0', fields:[
      speaker('zh_female_vv_uranus_bigtts',[['zh_female_vv_uranus_bigtts','Vivi 2.0'],['zh_female_xiaohe_uranus_bigtts','小何 2.0']]),
      instruction,
      language('Auto',[['Auto','自动'],['zh-cn','中文'],['ja','日语'],['id','印尼语']],'可选语种随音色变化。'),
      number('rate','语速',0,-50,100,1,'%', '0% 为原始语速，相当于 1×。'),
      number('pitch','音调',0,-12,12,1,'半音'),
      number('volume','音量',0,-50,100,1,'%', '0% 为原始音量，相当于 1×。')
    ]},
    minimax: {label:'MiniMax', model:'speech-2.8-turbo', fields:[
      speaker('female-shaonv',[['female-shaonv','少女音色 · female-shaonv'],['Chinese (Mandarin)_Gentle_Youth','温润青年']]),
      language('default',[['default','随模型识别'],['auto','自动增强'],['Chinese','中文'],['English','英语']]),
      ratio('rate','语速'), number('pitch','音调',0,-12,12,1,'半音'),
      {...number('volume','音量',1,0,10,'any','×','音量大于 0，最高 10×。'),exclusiveMin:true},
      {...choice('emotion','情绪','default',[['default','随文本'],['happy','开心'],['calm','平静'],['sad','悲伤']]),advanced:true}
    ]},
    xfyun_clone: {label:'讯飞 · 一句话复刻', model:'x5_clone', fields:[
      speaker('demo_clone_zh',[['demo_clone_zh','客服音色 · 已授权']]),
      language('Chinese',[['Chinese','中文']],'合成语种须与复刻训练语种一致。'),
      number('rate','语速',50,0,100,1),number('pitch','音调',50,0,100,1),volume()
    ]},
    vllm: {label:'vLLM-Omni · 增量', model:localModel,fields:localFields},
    vllm_http: {label:'vLLM-Omni · HTTP', model:localModel,fields:localFields},
    openai: {label:'OpenAI',model:'gpt-4o-mini-tts',fields:[
      speaker('marin',[['marin','marin'],['cedar','cedar'],['alloy','alloy']]),
      instruction, number('rate','语速',1,.25,4,.05,'×')
    ]},
    native: {label:'本地 Qwen3-TTS',model:localModel,fields:localFields}
  };
  const catalogKey = 'omni-tts-review-voices';
  const sampleVoices = {
    qwen_audio: [
      {id:'longanfengyue_v3.1', name:'龙安风月', source:'preset'},
      {id:'xunanchuan_v3.1', name:'许南川', source:'preset'},
      {id:'yuxiaoyun_v3.1', name:'余小云', source:'preset'},
      {id:'demo_counter_01', name:'前台接待', source:'custom', reference:'智能前台'},
      {id:'demo_broadcast_02', name:'通知播报', source:'custom'},
    ]
  };
  function presetAndSampleVoices(id) {
    const voice = profiles[id].fields.find(field => field.id === 'voice');
    return [
      ...voice.options.map(([voiceId,label])=>({
        id:voiceId, name:label.split(' · ')[0], source:id==='xfyun_clone'?'custom':'preset', modelDefault:voiceId===voice.value
      })),
      ...(sampleVoices[id] || []),
    ];
  }
  const voiceLists = (() => {
    try { return JSON.parse(sessionStorage.getItem(catalogKey)) || {}; }
    catch { return {}; }
  })();
  function modelVoices(id) {
    return voiceLists[id] ?? presetAndSampleVoices(id);
  }
  function saveModelVoices(id, voices) {
    voiceLists[id] = voices;
    try { sessionStorage.setItem(catalogKey, JSON.stringify(voiceLists)); }
    catch { /* Voice management still works in this page when storage is unavailable. */ }
  }
  function modelProfile(id) {
    const profile = profiles[id];
    return {...profile,fields:profile.fields.map(field=>field.id==='voice'
      ? {...field, options:modelVoices(id).map(v=>[v.id,`${v.name} · ${v.source==='preset'?'预置':'自定义'}`])}
      : field)};
  }
  const format = (field,value) => {
    if (field.options) return field.options.find(([id]) => id === value)?.[1] ?? value;
    if (field.text) return value || '未设置';
    return `${value}${field.unit === '半音' ? ' 半音' : field.unit ?? ''}`;
  };
  const fieldHtml = (field, inherited, source, draft, locked) => {
    const id = `param-${field.id}`;
    const active = Object.hasOwn(draft,field.id);
    const disabled = locked || !active;
    const value = active ? draft[field.id] : inherited;
    const common = `id="${id}" data-value name="${field.id}" aria-describedby="${id}-default ${id}-error" ${disabled?'disabled':''}`;
    const input = field.options
      ? `<select ${common}>${field.options.map(([key,label]) =>
        `<option value="${escape(key)}" ${value===key?'selected':''}>${escape(label)}</option>`).join('')}</select>`
      : field.text
      ? `<textarea ${common} rows="3" maxlength="${field.maxLength}" placeholder="${escape(active ? field.example : '未设置提示词')}">${escape(value)}</textarea>`
      : `<div class="review-number"><input ${common} type="number" min="${field.min}" max="${field.max}" step="${field.step}" value="${escape(value)}" required>
          ${field.unit ? `<span class="review-unit">${escape(field.unit)}</span>` : ''}</div>`;
    return `<div class="review-field" data-field="${field.id}" ${active?'data-custom':''}><div class="review-field-copy">
      <label for="${id}">${escape(field.label)}</label>
      <small id="${id}-default">${escape(source)}${field.text
        ? `<span class="review-inherited-text"> · ${escape(format(field,inherited))}</span>`
        : ` · ${escape(format(field,inherited))}`}</small>
      ${field.hint ? `<small>${escape(field.hint)}</small>` : ''}</div>
      <div class="review-edit">${input}<label class="review-switch">
        <input type="checkbox" role="switch" aria-label="覆盖${escape(field.label)}" data-override ${active?'checked':''} ${locked?'disabled':''}>
        <span aria-hidden="true"></span></label></div>
      <small id="${id}-error" class="review-error" role="alert" hidden></small></div>`;
  };

  function formMarkup(profile, inherited, sourceFor, draft, locked = false) {
    const row = field => fieldHtml(field,inherited[field.id],sourceFor(field),draft,locked);
    const main = profile.fields.filter(field=>!field.advanced).map(row).join('');
    const advanced = profile.fields.filter(field=>field.advanced);
    return main + (advanced.length ? `<details class="review-advanced" ${advanced.some(f=>Object.hasOwn(draft,f.id))?'open':''}>
      <summary>高级参数</summary>${advanced.map(row).join('')}</details>` : '');
  }

  function bindForm(form, profile, inherited) {
    form.noValidate = true;
    form.querySelectorAll('[data-field]').forEach(row => {
      const toggle = row.querySelector('[data-override]');
      const input = row.querySelector('[data-value]');
      const field = profile.fields.find(field => field.id === row.dataset.field);
      const clear = () => {
        input.removeAttribute('aria-invalid');
        row.querySelector('.review-error').hidden = true;
      };
      toggle.addEventListener('change', () => {
        input.disabled = !toggle.checked;
        row.toggleAttribute('data-custom', toggle.checked);
        if (field.text) input.placeholder = toggle.checked ? field.example : '未设置提示词';
        if (!toggle.checked) input.value = inherited[row.dataset.field];
        clear();
      });
      input.addEventListener('input',clear);
    });
    return () => {
      const patch = {};
      let invalid = null;
      for (const field of profile.fields) {
        const row = form.querySelector(`[data-field="${field.id}"]`);
        const input = row.querySelector('[data-value]');
        if (input.disabled) continue;
        if (!field.options && !field.text &&
            (!input.validity.valid || (field.exclusiveMin && input.valueAsNumber <= field.min))) {
          const error = row.querySelector('.review-error');
          error.textContent = field.exclusiveMin ? `请输入大于 ${field.min} 且不超过 ${field.max} 的值。`
            : `请输入 ${field.min} 至 ${field.max} 的值。`;
          error.hidden = false;
          input.setAttribute('aria-invalid','true');
          invalid ??= input;
          continue;
        }
        patch[field.id] = field.options || field.text ? input.value : input.valueAsNumber;
      }
      if (invalid) {
        invalid.closest('details')?.setAttribute('open','');
        invalid.focus();
        return null;
      }
      return patch;
    };
  }

  function defaults(profile) {
    return Object.fromEntries(profile.fields.map(field=>[field.id,field.value]));
  }

  const states = [['ready','正常'],['loading','加载中'],['error','加载失败'],['unavailable','无可用配置'],['locked','只读']];
  function scenarioControls(profileId, state) {
    return `<label>部署场景 <select id="review-provider">${Object.entries(profiles).map(([id,p])=>
      `<option value="${id}" ${id===profileId?'selected':''}>${escape(p.label)}</option>`).join('')}</select></label>
      <label>界面状态 <select id="review-state">${states.map(([id,label])=>
        `<option value="${id}" ${id===state?'selected':''}>${escape(label)}</option>`).join('')}</select></label>`;
  }
  return {profiles, defaults, escape, format, formMarkup, bindForm, scenarioControls,
          modelProfile, modelVoices, presetAndSampleVoices, saveModelVoices};
})();
