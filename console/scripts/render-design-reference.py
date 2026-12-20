"""Build a self-contained, read-only Console design reference from local fixtures."""
from argparse import ArgumentParser
from base64 import b64encode
from io import BytesIO
import json
from pathlib import Path

from PIL import Image

parser = ArgumentParser()
parser.add_argument("capture_directory", type=Path)
parser.add_argument("output_file", type=Path)
args = parser.parse_args()
root = Path(__file__).resolve().parents[2]
manifest = json.loads((root / "docs/design/console/runtime-reference-manifest.json").read_text())
capture = json.loads((args.capture_directory / "capture.json").read_text())
by_scene = {row["id"]: row for row in capture["rows"]}
variants = {key: {"label": f'{width} × {height} · {"深色" if theme == "dark" else "浅色"}', "theme": theme}
            for key, width, height, theme in capture["variants"]}
assert len(manifest) == len({row["id"] for row in manifest}) == 46

def snapshots(scene):
    result = {}
    for key, pair in scene.get("shots", {}).items():
        sample = pair.get("prod", {})
        if not sample.get("file") or any(sample.get(issue) for issue in ("error", "errors", "actionError", "horizontal")):
            continue
        if sample.get("theme") != variants[key]["theme"]:
            continue
        path = args.capture_directory / Path(sample["file"]).name
        with Image.open(path) as image:
            image.thumbnail((810, 540), Image.Resampling.LANCZOS)
            out = BytesIO()
            image.convert("RGB").save(out, "JPEG", quality=52, optimize=True)
        result[key] = "data:image/jpeg;base64," + b64encode(out.getvalue()).decode()
    return result

for item in manifest:
    cases = []
    if "no_equivalent" not in item:
        for key in [item["scene"], *item.get("additional", [])]:
            if key in by_scene:
                scene = by_scene[key]
                cases.append({"label": scene["name"], "route": scene["prod"], "shots": snapshots(scene)})
    item["cases"] = cases
    item["complete"] = bool(cases) and len(cases) == 1 + len(item.get("additional", [])) and all(
        len(case["shots"]) == len(variants) for case in cases)

body = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<title>OmniDuplex · 现行控制台原型视觉基准</title>
<style>
:root{color-scheme:light dark;--ink:#242523;--muted:#4d5b54;--line:#cbd7cc;--paper:#fffefb;--bg:#f4f6f1;--accent:#27533a}*{box-sizing:border-box}body{margin:0;color:var(--ink);background:var(--bg);font:15px/1.52 system-ui,sans-serif}main{max-width:1100px;margin:auto;padding:20px 12px 44px}.card{background:var(--paper);border:1px solid var(--line);border-radius:12px;padding:14px;margin-block:12px}h1{font-size:clamp(22px,4vw,34px);line-height:1.2}h1,h2,p,figure{margin:0}p+ p{margin-top:.45rem}.bar{display:flex;flex-wrap:wrap;gap:9px;align-items:end}label{display:grid;gap:3px;color:var(--muted)}button,input,select{min-height:42px;max-width:100%;font:inherit;padding:6px;color:var(--ink);background:var(--paper);border:1px solid var(--line);border-radius:7px}select{max-width:min(100%,36rem)}.full{width:min(100%,34ch)}small,figcaption{color:var(--muted)}figure img{display:block;width:auto;max-width:100%;height:auto;border:1px solid var(--line);border-radius:6px;margin-block:8px}figcaption{overflow-wrap:anywhere}.state{color:var(--accent);margin-block:6px}.state a{color:inherit}a{color:var(--accent)}.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}:focus-visible{outline:2px solid var(--accent);outline-offset:2px}@media(prefers-color-scheme:dark){:root{--ink:#f1f3ef;--muted:#b9c9bb;--line:#475d50;--paper:#19261f;--bg:#101b16;--accent:#b6eac7}}
</style></head><body><main>
<div class="card"><h1>现行控制台原型视觉基准</h1><p id="summary"></p><p>依据“改原型”裁决，从本地生产构建取得同状态视觉。页面中的账号、凭据占位、推理事件和日志均为合成；不读取现场、真实账号、节点或麦克风。历史审批稿仍在原位置。涉及级联命名、模型来源和服务入口的旧截图，以同目录 cascade-unified-approved.html 审核稿为准。</p><p>本页可切换状态、视口和主题，图片内按钮不可点击，不替代完整业务交互原型。登录与准入及 Playground 共十四项有独立离线交互原型；其余经本地现行交互预览查看。</p></div>
<div class="card bar"><label>搜索编号、名称或功能<input class="full" id="find" type="search"></label><label>审核编号<select id="row"></select></label><label>页面状态<select id="case"></select></label><label>视口和主题<select id="variant"></select></label></div>
<div class="card" id="preview"><h2 id="heading"></h2><p id="status" class="state" aria-live="polite"></p><p id="behavior"></p><p id="interaction"></p><figure id="plate"><img id="image" alt=""><figcaption id="caption"></figcaption></figure></div>
<script type="application/json" id="data">/*EVIDENCE*/</script><script>
'use strict';
const $=id=>document.getElementById(id), data=JSON.parse($('data').textContent);
function choices(el,rows,value){el.replaceChildren(...rows.map(([key,label])=>{const o=document.createElement('option');o.value=key;o.textContent=label;return o}));if(rows.some(([key])=>key===value))el.value=value;}
function updateRows(){const needle=$('find').value.trim().toLowerCase();choices($('row'),data.rows.filter(r=>!needle||(r.id+' '+r.name+' '+r.group+' '+r.behavior).toLowerCase().includes(needle)).map(r=>[r.id,r.id+' · '+r.name]),$('row').value);update();}
function update(){
 const row=data.rows.find(r=>r.id===$('row').value);
 $('heading').textContent=row?row.id+' · '+row.name:'没有匹配场景';
 $('behavior').textContent=row?.behavior??'';
 $('interaction').replaceChildren();
 if(row?.interactive){const a=document.createElement('a');a.href=row.interactive;a.textContent='打开当前交互原型（仓库设计目录）';$('interaction').append(a)}
 else if(row&&!row.no_equivalent){const a=document.createElement('a');a.href='runtime-reference-launcher.html';a.textContent='启动本地交互预览（仓库设计目录）';$('interaction').append(a)}
 const states=row?.cases??[];choices($('case'),states.map((v,i)=>[String(i),v.label]),$('case').value);
 const state=states[Number($('case').value)];const variant=$('variant').value,img=state?.shots?.[variant];
 $('status').textContent=row?.no_equivalent??(row?.complete?'已配对四种视口／主题（使用本地合成数据）':row?'证据未齐全；不以其他页面冒充。':'');
 $('plate').hidden=!img;
 if(img){$('image').src=img;$('image').alt=row.name+' · '+state.label+' · '+data.variants[variant].label;$('caption').textContent=state.route+' · '+data.variants[variant].label+'；来源：本地生产构建与合成状态。'}
 else {$('image').removeAttribute('src');}
}
$('summary').textContent='共 '+data.rows.length+' 条原型裁决，'+data.rows.filter(r=>r.complete).length+' 条已取得全部指定的视觉状态。';
choices($('variant'),Object.entries(data.variants).map(([key,v])=>[key,v.label]),'desktop');
$('find').addEventListener('input',updateRows);$('row').onchange=()=>{$('case').value='0';update()};$('case').onchange=update;$('variant').onchange=update;updateRows();
</script></main></body></html>
"""
value = json.dumps({"rows": manifest, "variants": variants}, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
args.output_file.write_text(body.replace("/*EVIDENCE*/", value))
print("Complete:", sum(r["complete"] for r in manifest), "/", len(manifest))
print("Missing or partial:", ", ".join(r["id"] for r in manifest if not r["complete"]))
