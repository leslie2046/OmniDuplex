// Read-only local preview: serves the real Console UI with synthetic reads.
// All non-fixture writes are rejected. It never connects to a live backend.
import fs from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createServer} from 'node:http';
import {data,raw,stamp} from './design-reference-fixtures.mjs';

const consoleRoot=fileURLToPath(new URL('../',import.meta.url));
const docs=fileURLToPath(new URL('../../docs/design/console/',import.meta.url));
const dist=path.join(consoleRoot,'dist');
const manifest=JSON.parse(await fs.readFile(path.join(docs,'runtime-reference-manifest.json'),'utf8'));
const playwrightScenes={
  'D-20':'idle','D-21':'text','D-23':'missing','D-62':'idle',
  'D-63':'idle','D-64':'speaking','D-65':'unassociated'
};
const groups=new Map(raw.filter(entry=>entry[3]).map(entry=>[entry[0],{
  key:entry[0], label:entry[1], route:entry[3], variant:entry[4]||'default'
}]));
const scenes=new Map();
for(const decision of manifest){
  if(decision.no_equivalent) continue;
  for(const [i,key] of [decision.scene,...(decision.additional??[])].entries()){
    const fixture=groups.get(key);
    if(!fixture)continue;
    const prefix=decision.id+(i?'--'+i:'');
    scenes.set(prefix,{...fixture,id:prefix,heading:decision.name,
      current:decision.interactive??(playwrightScenes[decision.id]?'playground-runtime-sync.html?state='+playwrightScenes[decision.id]+'#debug':null)});
  }
}
const escape=value=>String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const index=await fs.readFile(path.join(dist,'index.html'),'utf8').catch(()=>{throw new Error('先在 console/ 执行 npm run build');});
const types={'.css':'text/css; charset=utf-8','.js':'application/javascript; charset=utf-8','.html':'text/html; charset=utf-8','.svg':'image/svg+xml','.ico':'image/x-icon','.png':'image/png','.woff2':'font/woff2'};
const port=Number(process.env.OD_DESIGN_PORT??4199);
if(!Number.isSafeInteger(port)||port<1024||port>65535)throw new Error('无效的本地预览端口');
const origin='http://127.0.0.1:'+port;
function screen(theme){
  return `<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
  <title>OmniDuplex · 现行交互原型</title><style>:root{color-scheme:light dark}body{margin:0;font:15px system-ui,sans-serif}
  header{display:flex;align-items:end;gap:12px;flex-wrap:wrap;padding:14px}h1{margin:0 0 6px;font-size:20px}p{margin:4px 0}label{display:grid;gap:4px}select{font:inherit;max-width:90vw;min-height:40px}
  section{display:flex;justify-content:center;padding:0 8px}iframe{display:block;width:100%;height:calc(100dvh - 118px);border:1px solid #879287;border-radius:8px}iframe.phone{width:min(390px,100%)}
  @media(max-width:600px){iframe{height:calc(100dvh - 185px)}}</style>
  <header><div><h1>现行控制台交互原型</h1><p>本地合成数据 · 不连接后台、不执行业务写入或节点操作。</p></div>
  <label>审核场景<select id="scene">${[...scenes.values()].map(s=>`<option value="${escape(s.id)}">${escape(s.id+' · '+s.label)}</option>`).join('')}</select></label>
  <label>视口<select id="device"><option value="desktop">桌面</option><option value="phone">390px 手机</option></select></label>
  <label>主题<select id="theme"><option value="light">浅色</option><option value="dark"${theme==='dark'?' selected':''}>深色</option></select></label></header>
  <section><iframe title="选中的当前 Console 原型" id="prototype"></iframe></section><script>
  const q=id=>document.getElementById(id);function show(){q('prototype').className=q('device').value;q('prototype').src='/_prototype/open/'+encodeURIComponent(q('scene').value)+'?theme='+q('theme').value}
  for(const id of ['scene','device','theme'])q(id).addEventListener('change',show);show();
  </script></html>`;
}

function sendJSON(res,status,body){res.writeHead(status,{'Content-Type':'application/json; charset=utf-8','Cache-Control':'no-store'});res.end(JSON.stringify(body));}
function token(cookie,name){return new RegExp('(?:^|; )'+name+'=([^;]+)').exec(cookie??'')?.[1];}
async function start(){
  const server=createServer(async(req,res)=>{
    if(req.headers.host!=='127.0.0.1:'+port&&req.headers.host!=='localhost:'+port){res.writeHead(403).end();return;}
    res.setHeader('Content-Security-Policy',"default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self'; object-src 'none'; base-uri 'none'");
    res.setHeader('Permissions-Policy','camera=(), microphone=(), geolocation=()');
    res.setHeader('Referrer-Policy','no-referrer');
    res.setHeader('X-Content-Type-Options','nosniff');
    try{
      const u=new URL(req.url,origin),p=u.pathname;
      const state=scenes.get(token(req.headers.cookie,'od_prototype_scene'))??scenes.values().next().value;
      const isDark=token(req.headers.cookie,'od_prototype_theme')==='dark';
      if(p==='/_prototype'||p==='/_prototype/'){res.setHeader('Content-Type',types['.html']);res.end(screen(isDark?'dark':'light'));return;}
      if(p.startsWith('/_prototype/open/')){
        const scene=scenes.get(p.slice('/_prototype/open/'.length));
        if(!scene){res.writeHead(404).end();return;}
        const theme=u.searchParams.get('theme')==='dark'?'dark':'light';
        res.setHeader('Set-Cookie',[`od_prototype_scene=${scene.id}; Path=/; HttpOnly; SameSite=Strict`,`od_prototype_theme=${theme}; Path=/; HttpOnly; SameSite=Strict`]);
        const target=new URL(scene.current?'/visual/'+scene.current:scene.route,origin);
        if(scene.current&&theme==='dark')target.searchParams.set('dark','1');
        res.setHeader('Location',target.pathname+target.search+target.hash);
        res.writeHead(302).end();return;
      }
      if(p.startsWith('/api/')||p.startsWith('/auth/')||p.startsWith('/v1/')){
        if(p==='/auth/local/login'&&req.method==='POST'){sendJSON(res,401,{detail:'synthetic_credentials_only'});return;}
        if(p==='/auth/login'&&req.method==='GET'){res.setHeader('Location','/?auth=failed');res.writeHead(302).end();return;}
        if(p==='/api/admin/inference/stage-logs'&&req.method==='POST'){
          sendJSON(res,200,data(p,state.variant)[1]);return; // synthetic rows only; there is no Node Agent.
        }
        if(p==='/api/admin/providers/pv_saved/discover'&&req.method==='POST'){
          sendJSON(res,200,data(p,state.variant)[1]);return; // fixture only; no network discovery.
        }
        if(p==='/api/me/apps/voice/keys'&&req.method==='POST'){
          sendJSON(res,201,{secret:'SAMPLE_ONLY_DO_NOT_USE',key:{id:'example',name:'示例密钥',prefix:'SAMPLE',status:'active',created_at:stamp,expires_at:null,last_used_at:null,version:1}});return;
        }
        if(!['GET','HEAD'].includes(req.method)){sendJSON(res,409,{detail:'read_only_design_reference'});return;}
        if(state.variant==='loading'&&p==='/api/me')await new Promise(resolve=>setTimeout(resolve,1800));
        if(state.variant==='dasherr'&&p==='/api/me/apps'){sendJSON(res,503,{detail:'synthetic_unavailable'});return;}
        const [status,json]=data(p,state.variant);sendJSON(res,status,json);return;
      }
      const file=p.startsWith('/assets/')&&/^\/assets\/[A-Za-z0-9._-]+$/.test(p)?path.join(dist,p.slice(1)):
        p==='/visual/access-runtime-sync.html'||p==='/visual/playground-runtime-sync.html'?path.join(docs,p.split('/').at(-1)):
        p==='/visual/ui/tokens.css'?path.join(docs,'ui','tokens.css'):null;
      if(file){
        res.setHeader('Content-Type',types[path.extname(file)]??'application/octet-stream');
        let bytes=await fs.readFile(file);
        if(p.endsWith('runtime-sync.html')&&isDark)bytes=Buffer.from(bytes.toString('utf8').replace('data-theme="light"','data-theme="dark"'));
        res.end(bytes);return;
      }
      if(!['GET','HEAD'].includes(req.method)){res.writeHead(405).end();return;}
      res.setHeader('Content-Type',types['.html']);
      res.end(index.replace('<head>',`<head><script>try{localStorage.setItem('od-theme','${isDark?'dark':'light'}')}catch{}</script>`));
    }catch{if(!res.headersSent)res.writeHead(404);res.end();}
  });
  server.listen(port,'127.0.0.1',()=>console.log(origin+'/_prototype/'));
}
await start();
