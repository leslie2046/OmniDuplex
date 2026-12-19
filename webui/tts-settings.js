/** Build the deployed API TTS controls from the Native session catalog. */
export function renderTtsSettings(container, config) {
  container.replaceChildren();
  container.hidden = !config;
  if (!config) return null;

  const title = document.createElement("h3");
  title.textContent = config.provider + " · " + config.model;
  container.append(title);
  const overrides = {...config.values};
  const rules = {...config.parameters,
    voice:{label:"音色", type:"enum", options:config.voices, effective_default:config.voice}
  };
  const entries = [["voice",rules.voice],...Object.entries(config.parameters)];
  const controls = new Map();

  function refresh() {
    const voice = overrides.voice ?? config.voice;
    for (const [id,{row,toggle,input,rule}] of controls) {
      row.hidden = Array.isArray(rule.voices) && !rule.voices.includes(voice);
      if (row.hidden) delete overrides[id];
      const active = Object.hasOwn(overrides,id);
      toggle.checked = active;
      input.disabled = !active;
      const value = overrides[id] ?? rule.effective_default;
      if (rule.type==="enum") input.value = String(rule.options.indexOf(value));
      else if (rule.type==="boolean") input.checked = value===true;
      else input.value = value ?? "";
    }
  }
  for (const [id,rule] of entries) {
    const row = document.createElement("div");
    row.className = "setting-row api-tts-row";
    const label = document.createElement("label");
    label.className = "setting-label";
    label.htmlFor = "api-tts-"+id;
    const name = document.createElement("strong");
    name.textContent = rule.label;
    const hint = document.createElement("small");
    const fallback = rule.effective_default;
    hint.textContent = "服务默认 · "+(fallback==null||fallback===""?"未设置":
      typeof fallback==="boolean"?(fallback?"开启":"关闭"):String(fallback)+(rule.unit??""));
    label.append(name,hint);
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.setAttribute("aria-label","覆盖"+rule.label);
    const input = document.createElement(rule.type==="enum"?"select":rule.type==="string"?"textarea":"input");
    input.id = label.htmlFor;
    if (rule.type==="enum") {
      rule.options.forEach((value,index)=>input.add(new Option(String(value),String(index))));
    } else if (rule.type==="string") {
      input.rows = 3;
      input.maxLength = rule.max_length ?? 1000;
      input.placeholder = rule.example ?? "";
    } else if (rule.type==="boolean") {
      input.type = "checkbox";
    } else {
      input.type = "number";
      input.step = rule.type==="integer"?"1":"any";
      input.min = rule.min;
      input.max = rule.max;
    }
    toggle.onchange=()=>{
      if (toggle.checked) overrides[id]=fallback??rule.options?.[0]??"";
      else delete overrides[id];
      refresh();
    };
    input.oninput=()=>{
      if (rule.type==="enum") overrides[id]=rule.options[Number(input.value)];
      else if (rule.type==="boolean") overrides[id]=input.checked;
      else if (rule.type==="string") overrides[id]=input.value;
      else overrides[id]=input.valueAsNumber;
      if (id==="voice") refresh();
    };
    row.append(label,toggle,input);
    container.append(row);
    controls.set(id,{row,toggle,input,rule});
  }
  const reset = document.createElement("button");
  reset.type = "button";
  reset.className = "quiet-btn";
  reset.textContent = "恢复服务默认";
  reset.onclick=()=>{for (const id of Object.keys(overrides)) delete overrides[id];refresh();};
  container.append(reset);
  refresh();
  return ()=>{
    for (const [id,value] of Object.entries(overrides)) {
      const rule = rules[id];
      if (!rule || typeof value==="number"&&(!Number.isFinite(value)||value<rule.min||
          value>rule.max||rule.exclusive_min&&value===rule.min)) throw Error("请检查"+(rule?.label??id));
    }
    return {...overrides};
  };
}
