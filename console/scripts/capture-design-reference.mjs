// Local, synthetic read-only design reference capture. No requests can leave
// the loopback fixture; simulated WebSocket events never use a real gateway.
import {chromium} from 'playwright';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
import {createHash} from 'node:crypto';
import fs from 'node:fs/promises';
import {createServer} from 'node:http';
import {data,raw,stamp} from './design-reference-fixtures.mjs';
const root = fileURLToPath(new URL('../../',import.meta.url)).replace(/\/$/,'');
if(!process.argv[2])throw Error('Usage: node scripts/capture-design-reference.mjs OUTPUT_DIRECTORY');
const out=path.resolve(process.argv[2]);await fs.mkdir(out,{recursive:true});
const mime={'.html':'text/html; charset=utf-8','.css':'text/css','.js':'application/javascript','.svg':'image/svg+xml','.woff2':'font/woff2','.ico':'image/x-icon','.png':'image/png','.json':'application/json'};
const server=createServer(async(req,res)=>{
 try{let p=decodeURIComponent(new URL(req.url,'http://localhost').pathname);
 let f=path.resolve(root,p.startsWith('/design/')?'docs/'+p.slice(1):p.startsWith('/webui/')?p.slice(1):'console/dist/'+(p.startsWith('/assets/')||p.endsWith('.html')?p.slice(1):'index.html'));
 if(!f.startsWith(root+path.sep)) {res.writeHead(404).end();return}
 if(f.endsWith('/'))f+='index.html';
 res.writeHead(200,{'Content-Type':mime[path.extname(f)]||'application/octet-stream'}).end(await fs.readFile(f))
 }catch(e){if(!res.headersSent)res.writeHead(404);res.end('not found')}
});
await new Promise(r=>server.listen(4197,'127.0.0.1',r));const base='http://127.0.0.1:4197';
const browser=await chromium.launch({headless:true, args:['--no-sandbox','--disable-dev-shm-usage','--use-fake-ui-for-media-stream','--use-fake-device-for-media-stream']});
const only=process.env.OD_CAPTURE_SCENES?.split(',');
const rows=raw.filter(([id])=>!only||only.includes(id)).map(([id,name,design,prod,variant='default',act])=>({id,name,design,prod,variant,act,shots:{}}));
const variants=[['desktop',1440,920,'light'],['desktop-dark',1440,920,'dark'],['phone',390,844,'light'],['phone-dark',390,844,'dark']];
function designURL(url,theme){
 const u=new URL('/design/console/'+url,base);
 if(theme==='dark' && !/inference-review-v5|cascade-defaults|provider-discovery/.test(u.pathname))u.searchParams.set('dark','');
 return u.toString();
}
const sleep=ms=>new Promise(r=>setTimeout(r,ms));
async function layer(page,id,type){
if(id==='playground-overrides'||id==='playground-grants'){
 if(type==='design'){await page.locator('#pgDemoState').selectOption('idle');return;}
 if(id==='playground-overrides'){
  await page.getByRole('button',{name:'调整',exact:true}).click({timeout:2400});await page.getByLabel('调试Temperature').waitFor({timeout:2300});
 }else await page.getByRole('list',{name:'已授权工具'}).waitFor({timeout:2200});
 return;
}
if(id==='playground-voice'||id==='playground-voice-quiet'){
 if(type==='design'){await page.locator('#pgDemoState').selectOption('active');return;}
 await page.getByRole('button',{name:'开始通话',exact:true}).click({timeout:2600});
 await page.getByRole('button',{name:'结束通话',exact:true}).waitFor({timeout:3800});
 await page.locator(id==='playground-voice-quiet'?'.callWave:not(.live)':'.callWave.live').waitFor({timeout:3500});
 return;
}
 if(id==='playground'){if(type==='design')await page.locator('#pgDemoState').selectOption('idle');return;}
if(id==='playground-connected'||id==='playground-turn'||id==='playground-wait'||id==='playground-unassociated'){
 const question='你好，查一下南京今天的天气。';
 if(type==='design'){
   await page.locator('#pgDemoState').selectOption(id==='playground-wait'||id==='playground-unassociated'?'missing':'text',{timeout:2300});
   if(id!=='playground-connected')await page.locator('[data-pg-perf="'+(id==='playground-wait'||id==='playground-unassociated'?2:0)+'"]').first().click({timeout:2200});
 }else{
   await page.getByRole('button',{name:'文本对话',exact:true}).click({timeout:2500});
   const input=page.getByLabel('文本消息');
   await input.fill(question);await input.press('Enter');await page.getByRole('article',{name:'第 1 轮',exact:true}).waitFor({timeout:2400});
   await page.getByRole('article',{name:'第 1 轮',exact:true}).getByText('预计多云。',{exact:false}).waitFor({timeout:2400});
   if(id!=='playground-connected')await page.getByRole('button',{name:'第 1 轮性能指标'}).click({timeout:1800});
 }
 return;
}
if(id==='session'||id==='session-tool-settings'){
 if(type==='design')await page.getByRole('button',{name:id==='session'?'会话配置':'工具',exact:true}).first().click({timeout:1600});
 return;
}
if(id==='mcp-tool'&&type==='prod'){
 await page.locator('.mcpCard').first().click({timeout:1800});await page.locator('.mcpTool').first().click({timeout:1800});return;
}
if(id==='key-issue'){
 if(type==='prod')await page.getByRole('button',{name:/创建密钥/}).first().click({timeout:1800});
 else await page.getByRole('button',{name:/创建密钥|创建 API 密钥/}).first().click({timeout:1800});
 return;
}
if(id==='users-detail'){
 if(type==='prod')await page.getByRole('button',{name:'管理',exact:true}).first().click({timeout:1800});
 else await page.locator('main button').filter({hasText:/管理|详情/}).first().click({timeout:1800});
 return;
}
if(id==='settings-retention-dialog'){
 if(type==='prod'){
 await page.getByLabel(/保留天数|保留期限/).first().fill('7',{timeout:1800});
 await page.getByRole('button',{name:/保存/}).first().click({timeout:1800})
 }else {
 const numeric=page.locator('main input[type=number]').first();
 await numeric.fill('7',{timeout:1800});await page.getByRole('button',{name:/保存/}).first().click({timeout:1800})
 }return;
}
if(type==='design'){
  if(id==='stage-logs')return;
  return;
 }
 if(id==='session-trace'){await page.getByRole('button',{name:'详情',exact:true}).first().click({timeout:1700});return}
 if(id==='mcp-schema'){await page.getByRole('button',{name:/天气查询/}).first().click({timeout:1400});await page.getByRole('button',{name:/get_weather/}).first().click({timeout:1300});return}
 if(id==='key-issued'){await page.getByText('创建密钥',{exact:true}).click();const d=page.getByRole('dialog').last();await d.locator('input').first().fill('示例密钥');await d.locator('.ant-modal-footer .ant-btn-primary').click();await page.getByText('我已保存').waitFor();return}
 if(id==='provider-discovery'){await page.getByRole('button',{name:/批量添加|自动获取|导入模型/}).first().click({timeout:1800});const start=page.getByRole('button',{name:/获取模型列表/});if(await start.count())await start.click({timeout:1800});await page.getByText('共 3 个可识别模型').first().waitFor({timeout:3500});return}
 if(id==='stage-logs'){await page.getByRole('button',{name:'查看 ASR 日志',exact:true}).click({timeout:5500});const d=page.getByRole('dialog',{name:'ASR · Stage 日志'});await d.getByRole('button',{name:'读取日志',exact:true}).click();await d.getByLabel('Stage 日志内容').waitFor();return}
}
async function worker(w){
 const ctx=await browser.newContext({viewport:{width:w[1],height:w[2]},locale:'zh-CN',reducedMotion:'reduce',colorScheme:w[3],permissions:['microphone']});
 const page=await ctx.newPage();let activeRow;
 await ctx.routeWebSocket(/\/v1\/realtime\?model=/, conn=>{
 let current='';conn.onMessage(msg=>{
 try{const e=JSON.parse(msg), send=v=>conn.send(JSON.stringify(v));
 if(e.type==='session.update'){send({type:'session.updated'});if(activeRow.id==='playground-voice')setTimeout(()=>send({type:'input_audio_buffer.speech_started',item_id:'input-synthetic-voice'}),150);}
 if(e.type==='conversation.item.create')current=e.item.id;
 if(e.type==='response.create'){
 const id='demo-response';const sid='rt-design-review';
 send({type:'response.created',response:{id,metadata:{duplex_event:{input_item_id:current}}}});
 send({type:'response.output_text.delta',response_id:id,delta:'预计多云。'});
 send({type:'response.done',response:{id,status:'completed'}});
 if(activeRow.id!=='playground-wait'){
 const ref=activeRow.id==='playground-unassociated'?'1'.repeat(64):createHash('sha256').update(sid+String.fromCharCode(0)+'input'+String.fromCharCode(0)+current).digest('hex');
 const s={'0':{omni_observed_submit_ms:0,omni_observed_first_ms:78,omni_observed_finish_ms:98},'2':{omni_observed_submit_ms:98,omni_observed_first_ms:260,omni_observed_finish_ms:840,omni_llm_output_tokens:31,omni_llm_decode_ms:580}};
 send({type:'console.performance.response',trace:{id:activeRow.id==='playground-unassociated'?'unassociated-response':id,session_id:sid,input_ref:ref,origin:'text',started_at:stamp,ended_at:stamp,status:'completed',ttft_ms:190,ttfa_ms:null,endpoint_to_audio_ms:null,input_tokens:100,output_tokens:31,token_source:'response_usage',stages:s,trace_detail:{gateway:{input_ms:0,endpoint_ms:null,response_created_ms:88,first_text_ms:190,first_audio_ms:null,response_end_ms:950},native_requests:[{request_ref:'replay-native',stages:s}],native_requests_truncated:false}}})
 }
 }
 }catch(e){console.log('websocket fixture',e.message)}
 })
 });
 let unexpected=new Set();let errors=[];page.on('pageerror',e=>errors.push(e.message));
 await ctx.addInitScript(theme=>{try{localStorage.setItem('od-theme',theme)}catch{}},w[3]);
 await ctx.route('**/*',async rt=>{
 const u=new URL(rt.request().url());if(u.origin!==base){await rt.abort();return}
 if(u.pathname==='/api/me/apps/voice/keys'&&rt.request().method()==='POST'){await rt.fulfill({status:201,json:{secret:'SAMPLE_ONLY_DO_NOT_USE',key:{id:'sample',name:'示例密钥',prefix:'SAMPLE',status:'active',created_at:stamp,expires_at:null,last_used_at:null,version:1}}});return}
 if(u.pathname==='/v1/realtime/tickets'){await rt.fulfill({status:204});return}
 if(!u.pathname.startsWith('/api/')&&!u.pathname.startsWith('/auth/')){await rt.continue();return}
 const variant=activeRow?.variant;
 if(variant==='loading'&&u.pathname==='/api/me'){await sleep(1600);}
 if(variant==='dasherr'&&u.pathname==='/api/me/apps'){await rt.fulfill({status:503,json:{}});return}
 const [status,json]=data(u.pathname,variant);if(status===404)unexpected.add(u.pathname);
 await rt.fulfill({status,json}).catch(()=>{})
 });
 for(const row of rows){
 activeRow=row;const states={};
 for(const side of ['prod']){
  if(!row[side])continue;

  unexpected=new Set();errors=[];
  const url=side==='design'?designURL(row.design,w[3]):base+row.prod;
  let actionError=null;
  try{
   await page.goto(url,{waitUntil:'domcontentloaded',timeout:5500});
   if(row.id!=='loading'){
    await page.evaluate(()=>Promise.race([document.fonts.ready,new Promise(r=>setTimeout(r,600))]));
    await page.locator('main, #main, [role=main]').first().waitFor({state:'visible',timeout:2000}).catch(()=>{});
    await sleep(150);
   }else await sleep(95);
   if(side==='design'&&w[3]==='dark'){
 if(row.design.includes('inference-review-v5'))await page.locator('#theme').click({timeout:1000}).catch(()=>{});
 if(/cascade-defaults|provider-discovery/.test(row.design))await page.getByRole('button',{name:/切换主题|切换深色/}).first().click({timeout:900}).catch(()=>{});
 }
   if(row.id==='session') row.act='session';
   if(row.id==='playground')row.act='idle';
   if(row.act) await layer(page,row.id,side).catch(err=>{actionError=String(err.message).split('\n')[0]});
   await page.mouse.move(0,0);
   const state=await page.evaluate(()=>{const main=document.querySelector('main, #main, [role=main]')||document.body;return {
    heading:[...main.querySelectorAll('h1,h2')].map(x=>x.innerText).filter(x=>x.trim()).slice(0,24),text:main.innerText.slice(0,2700),
    theme:document.documentElement.dataset.theme||document.body.dataset.theme||null, height:document.documentElement.scrollHeight, horizontal:document.documentElement.scrollWidth>window.innerWidth,
    dialogs:[...document.querySelectorAll('[role=dialog],dialog[open]')].filter(x=>x.getBoundingClientRect().width>0).map(x=>x.innerText.slice(0,180)),
    mainArea:(()=>{const {width,height}=main.getBoundingClientRect();return {width,height}})()
   }});
   const filename=row.id+'-'+w[0]+'-'+side+'.webp';
   // Direct JPEG screenshots; extension reflects actual encoding below.
   const fn=filename.replace('.webp','.jpg');
   await page.screenshot({path:path.join(out,fn),type:'jpeg',quality:78,animations:'disabled',timeout:9500});
   states[side]={file:fn,...state,errors:[...errors],missingFixtures:[...unexpected],actionError,actualURL:page.url()};
  }catch(err){states[side]={error:String(err.message).split('\n')[0],errors:[...errors],missingFixtures:[...unexpected]}}
 }
 row.shots[w[0]]=states;
 console.log(w[0],row.id,...Object.entries(states).map(([k,v])=>k+':'+(v.heading?.[0]||v.error||'-')+(v.actionError?' [state action failed]':'')+(v.errors?.length?' [page error]':'')));
 }
 await ctx.close();
}
try{await Promise.all(variants.map(worker));} finally{await browser.close();server.close();await fs.writeFile(path.join(out,'capture.json'),JSON.stringify({rows,variants},null,2));}
