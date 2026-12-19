// Reusable, synthetic read models for the Console design harness.
 // IDs, credentials, messages, metrics, and timestamps are demonstration values only.
export const stamp=new Date().toISOString(),day=stamp.slice(0,10),epoch=Date.now()/1000;
const admin={id:1,name:'林舟',username:'demo_admin',role:'admin',status:'active',email:'admin@example.com',version:1,last_login:stamp,auth_source:'oidc'};
const user={id:2,name:'周瑶',username:'demo_user',role:'user',status:'active',email:'user@example.com',version:1,last_login:null,auth_source:'oidc'};
const app={id:'voice',owner_id:1,creator:'demo_admin',name:'智能客服',description:'示例应用',enabled:true,model:'cascade-local',version:1,active_keys:1};
const prov={name:'vLLM',base_url:'https://provider.example.com/v1',enabled:true,id:'pv_saved',version:1,configured:true,has_api_key:true,api_key_preview:'********',models:[{id:'llm',model_id:'qwen3.5-9b',alias:'qwen3.5-9b',kind:'llm',enabled:true,version:1,app_count:1}]};
const tool={id:'weather',server:'天气查询',name:'get_weather',enabled:true,available:true,selected:true,app_count:1,description:'查询天气',schema_json:'{"type":"object","properties":{"city":{"type":"string","description":"城市名称"}},"required":["city"]}'};
const catalog={executor_enabled:true,servers:[{id:'mc_weather',name:'天气查询',label:'weather',enabled:true,version:1,configured:true,endpoint_host:'weather.example.com',endpoint_preview:'https://weather.example.com/mcp',has_authorization:true,authorization_preview:'Bearer ********',discovered_at:stamp,app_count:1,tools:[tool]}]};
const svc={id:'cascade-api',configured:true,gateway_supported:true,native_model:'Qwen/Qwen3-ASR-1.7B',health:'healthy',bound_apps:2,enabled_apps:1,active_sessions:0,avg_ttfa_ms:650,p95_ttfa_ms:980,ttfa_samples:10,failed_responses:0,measured_responses:12};
const stages=['head','asr','judge','llm','talker','code2wav'];
const run={id:'gpu-node-a',profile:'cascade_judge_9b',service:svc.id,status:'ok',snapshot:{version:1,profile:'cascade_judge_9b',sampled_at:stamp,docker_status:'ok',gpu_status:'ok',
 stages:stages.map((name,i)=>({service:name,replicas:[{id:String(i).repeat(12),state:'running',health:i===0||i===3?'healthy':null,restarts:0,started_at:stamp}]})),native_readiness:{version:1,sampled_at:epoch,warmup_pending:false,stages:stages.slice(1).map((_,i)=>({stage_id:i,mode:'coordinator',attached:1,routable:1}))},stage_memory:{sampled_at:epoch,stages:[{service:'judge',gpu_index:0,known_memory_mib:9096,processes:1,unknown_processes:0}],unattributed:[]},gpus:[{index:0,name:'NVIDIA L20',memory_total_mib:46068,memory_used_mib:25103,utilization_percent:38,temperature_c:45,power_w:76.1}]}};
const session={id:'ses_observed',app_id:'voice',app_name:'智能客服',owner:'demo_admin',owned:true,source:'browser',status:'ended',started_at:stamp,ended_at:stamp,duration_seconds:12};
const dashboards={session_history_scope:'issuer',platform_apps:[{id:'voice',name:'智能客服'}],apps:[{id:'voice',name:'智能客服',owner:'demo_admin',owned:true}],start:day,end:day,sessions:1,closed_duration_seconds:12,browser_sessions:1,sdk_sessions:0,hours:[],total:1,rows:[session]};
const response={id:'a'.repeat(64),origin:'asr',started_at:stamp,ended_at:stamp,status:'completed',ttft_ms:200,ttfa_ms:400,endpoint_to_audio_ms:600,input_tokens:null,output_tokens:null,token_source:null,stages:{},trace_detail:{gateway:{input_ms:200,endpoint_ms:0,response_created_ms:300,first_text_ms:400,first_audio_ms:600,response_end_ms:1000},native_requests:[{request_ref:'b'.repeat(64),stages:{'0':{omni_observed_submit_ms:0,omni_observed_first_ms:12,omni_observed_finish_ms:100}}}],native_requests_truncated:false}};
const settings={version:1,site_name:'OmniDuplex',auto_approve:false,max_sessions:32,retention_days:30};
const schema={profiles:Object.fromEntries(['cascade-local','cascade-api','asr','judge','tts'].map(k=>[k,{features:[k==='tts'?'语音合成':'文本生成'],parameters:k==='tts'?['tts_speaker']:k==='asr'||k==='judge'?[]:['temperature','max_tokens']} ])),
 providers:{},rules:{temperature:{label:'温度',min:0,max:2,step:0.1,default:0.7},max_tokens:{label:'最大输出 Token',min:1,max:32768,step:1,default:1024},tts_speaker:{label:'音色',length:128}}};
const policy={service:svc.id,version:0,gpu_percent:95,ttfa_ms:2000,failure_percent:5,min_samples:20,consecutive:2};
const alert={service:svc.id,subject:svc.id,rule:'upstream_unreachable',severity:'critical',last_evaluation:stamp};
export function data(p,variant){
 if(p==='/api/me'){if(['login','sso','autherr','disabled','expired'].includes(variant))return [401,{}];if(variant==='failure')return [503,{}]; const u=['user','onboarding','onboarding-empty','forbidden'].includes(variant)?user:admin;return [200,{user:{...u,status:variant==='pending'?'pending':'active'},csrf:'test-fixture',auto_approve:false,site_name:'OmniDuplex'}]}
 const fixed={
 '/auth/local/status':{enabled:variant!=='sso'},'/api/branding':{site_name:'OmniDuplex'},
 '/api/me/dashboard':variant==='onboarding'?{...dashboards,apps:[],rows:[{...session,owned:false,owner:''}]}:variant==='onboarding-empty'?{...dashboards,rows:[],apps:[],platform_apps:[],total:0,sessions:0,browser_sessions:0,sdk_sessions:0,closed_duration_seconds:0}:dashboards,
 '/api/me/apps':['onboarding','onboarding-empty'].includes(variant)?[]:[app],'/api/me/apps/model-schema':schema,'/api/me/apps/available-api-models':[],
 '/api/me/apps/voice/defaults':{version:1,model:app.model,defaults:{allow_override:true,history_turns:7},inherits_override:true,global_override:true,defaults_origin:'builtin',fixtures:true},
 '/api/me/apps/voice/keys':[{id:'key_demo',name:'调试密钥',prefix:'od_sk_demo',status:'active',created_at:stamp,expires_at:null,last_used_at:stamp,tool_ids:['weather'],version:1}],
 '/api/me/apps/voice/mcp':{version:1,executor_enabled:true,tools:[tool]},'/api/me/apps/voice/sessions':{total:1,items:[session]},
 '/api/admin/users':{items:[admin,{...user,status:'pending'}],total:2,pending:1},'/api/admin/audit-events':[],
 '/api/admin/audit':{items:[{request_id:'fixture',actor_id:1,actor_username:'demo_admin',action:'app.update',outcome:'success',target:'voice',created_at:stamp}],total:1},
 '/api/admin/providers':{providers:[prov],connections:[]},'/api/admin/providers/pv_saved/models/llm/apps':{total:1,items:[{...app,app_id:app.id}]},
 '/api/admin/providers/pv_saved/discover':{model_ids:['qwen3.5-9b','qwen3.5-4b','Qwen3-ASR-1.7B'],kinds:{'qwen3.5-9b':'llm','qwen3.5-4b':'llm','Qwen3-ASR-1.7B':'asr'}},
 '/api/admin/mcp':catalog,'/api/me/mcp':catalog,'/api/admin/settings':settings,
 '/api/admin/inference/services':{sampled_at:stamp,services:[svc]},'/api/admin/inference/runtime':{sampled_at:stamp,monitors:[run]},
 '/api/admin/inference/alerts':{engine:{status:'running',last_success:stamp,observations:15,checked_at:stamp,stale_after_seconds:180},active:[alert],events:variant==='populated'?[{...alert,id:2,alert_key:'fixture-event',transition:'recovered',created_at:stamp,summary:'示例告警已恢复'},{...alert,id:1,alert_key:'fixture-event',transition:'firing',created_at:new Date(Date.now()-250000).toISOString(),summary:'示例告警'}]:[]},
 '/api/admin/inference/alert-policies':[policy],
 '/api/admin/inference/webhook-deliveries':{channels:[],deliveries:variant==='populated'?[{id:1,event_id:2,channel:'示例运维渠道',status:'sent',attempts:1,created_at:stamp,next_attempt:stamp,finished_at:stamp,error_code:null}]:[]},'/api/admin/inference/webhook-channels':[],
 '/api/admin/inference/maintenance':[{service:svc.id,paused:false,version:0,state:'accepting',active_sessions:0,updated_at:null}],
 '/api/admin/inference/maintenance/instances/list':[], '/api/admin/inference/stage-logs/targets':['gpu-node-a'],'/api/admin/inference/stage-logs':{version:1,service:'asr',replica:'111111111111',lines:['[示例] Stage 已启动','[示例] 日志预览，不是实际节点输出'],truncated:false,sampled_at:stamp},
 '/api/admin/inference/stage-operations/targets':[], '/api/admin/inference/rolling-jobs/targets':[], '/api/admin/inference/rolling-jobs':[],
 '/api/admin/inference/performance-history':{start:day,end:stamp,step_minutes:60,buckets:[]},
 '/api/admin/inference/gpu-history':{enabled:true,retention_days:7,start:day,end:stamp,step_minutes:1,devices:[],selected_device_ref:null,points:[]},
 '/api/me/sessions/ses_observed/responses':{model:'cascade-local',trace_enabled:true,mcp_trace_enabled:true,ready_at:stamp,total:1,items:[response]},
 '/api/me/sessions/ses_observed/mcp-calls':{trace_enabled:true,total:0,items:[]}};
 if(Object.hasOwn(fixed,p))return [200,fixed[p]];
 return [404,{detail:'fixture-not-defined'}]
}
const g=(hash,qs='')=>'console.html'+(qs?'?'+qs:'')+'#'+hash;
const inf=h=>'inference-review-v5.html#'+h;
export const raw=[
 ['playground-overrides','Playground · 临时参数','playground-review-approved.html#debug','/playground/voice','default','pg-overrides'],
 ['playground-grants','Playground · 实际授权工具','playground-review-approved.html#debug','/playground/voice','default','pg-grants'],
 ['playground-voice-quiet','Playground · 静音及未检测到讲话','playground-review-approved.html#debug','/playground/voice','default','pg-speech'],
 ['playground-voice','Playground · 语音静稳与讲话','playground-review-approved.html#debug','/playground/voice','default','pg-speech'],
 ['playground-unassociated','Playground · 未关联性能','playground-review-approved.html#debug','/playground/voice','default','lab'],

 ['playground-connected','Playground · 已连接','playground-review-approved.html#debug','/playground/voice','default','lab'],
 ['playground-turn','Playground · 逐轮性能','playground-review-approved.html#debug','/playground/voice','default','lab'],
 ['playground-wait','Playground · 关联缺失','playground-review-approved.html#debug','/playground/voice','default','lab'],
 ['mcp-tool','MCP · 工具参数详情',g('schema'),'/mcp','default','mcpdetail'],
 ['settings-retention-dialog','系统设置 · 缩短保留确认',g('retention'),'/settings/retention','default','retention'],
 ['key-issued','应用 · 已生成密钥，一次性显示',g('keys/1'),'/apps/voice/keys','default','keyissued'],
 ['key-issue','应用 · 创建密钥',g('keys/1'),'/apps/voice/keys','default','keyissue'],
 ['users-detail','用户管理 · 详情',g('users'),'/users','default','usersdetail'],
 ['session-tool-settings','应用 · 工具运行参数','cascade-defaults-review.html','/apps/voice/tools','default','toolsettings'],

 ['login','登录 · 本地 + SSO','01-login.html','/','login'],['sso','登录 · 仅 SSO','01-login.html?local=disabled','/','sso'],
 ['autherr','登录 · 错误提示','01-login.html?state=error','/?auth=failed','autherr'],
 ['pending','账号准入 · 待审批','02-access.html','/','pending'],['disabled','账号准入 · 已禁用','02-access.html#disabled','/?auth=disabled','disabled'],
 ['dashboard','仪表盘 · 管理员',g('sessions'),'/dashboard'],['dashboard-user','仪表盘 · 普通用户',g('sessions','role=user'),'/dashboard','user'],
 ['onboarding-empty','仪表盘 · 首次使用（平台无样本）',g('sessions','role=user&new'),'/dashboard','onboarding-empty'],
 ['onboarding','仪表盘 · 首次使用',g('sessions','role=user&new'),'/dashboard','onboarding'],
 ['apps','应用列表',g('apps'),'/apps'],['create','创建应用',g('create'),'/apps/create'],
 ['quickstart','应用 · 快速接入',g('overview/1'),'/apps/voice'],['model','应用 · 模型配置',g('model/1'),'/apps/voice/model'],
 ['session','应用 · 会话配置','cascade-defaults-review.html','/apps/voice/defaults'],['app-tools','应用 · 工具',g('tools/1'),'/apps/voice/tools'],
 ['keys','应用 · API 密钥',g('keys/1'),'/apps/voice/keys'],['app-logs','应用 · 日志',g('usage/1'),'/apps/voice/logs'],
 ['session-trace','会话详情',g('trace'),'/dashboard','default','trace'],
 ['playground','Playground · 未连接','playground-review-approved.html#debug','/playground/voice'],
 ['services','推理服务',inf('services'),'/services'],
 ['service-overview','推理详情 · 运行概览',inf('overview'),'/services/cascade-api'],
 ['service-performance','推理详情 · 性能与资源',inf('performance'),'/services/cascade-api/performance'],
 ['service-alerts','推理详情 · 告警',inf('alerts'),'/services/cascade-api/alerts'],
 ['service-ops','推理详情 · 运维',inf('operations'),'/services/cascade-api/operations'],
 ['stage-logs','推理详情 · Stage 日志',g('logs'),'/services/cascade-api','default','stage'],
 ['providers','模型供应商',g('providers'),'/providers'],['provider-discovery','模型供应商 · 目录与分类','provider-discovery-approved.html','/providers','default','discover'],
 ['mcp','MCP · 管理员',g('global'),'/mcp'],['mcp-user','MCP · 普通用户',g('global','role=user'),'/mcp','user'],
 ['mcp-schema','MCP · Schema',g('schema'),'/mcp','default','schema'],
 ['alert-center','告警中心 · 当前',inf('alert-center'),'/alerts'],
 ['alert-history','告警中心 · 历史',inf('alert-history'),'/alerts/history'],
 ['notifications-populated','告警中心 · 通知记录（有记录）',inf('notification-records'),'/alerts/notifications','populated'],
 ['alert-history-populated','告警中心 · 历史告警（有记录）',inf('alert-history'),'/alerts/history','populated'],
 ['notifications','告警中心 · 通知记录',inf('notification-records'),'/alerts/notifications'],
 ['users','用户管理',g('users'),'/users'],['audit','审计日志',g('audit'),'/audit'],
 ['settings','系统设置 · 站点与品牌',g('settings'),'/settings'],
 ['limits','系统设置 · 准入与并发',g('limits'),'/settings/limits'],['retention','系统设置 · 日志保留',g('retention'),'/settings/retention'],
 ['alert-settings','系统设置 · 告警通知',inf('settings'),'/settings/alerts'],
 ['account','我的账户',g('account'),'/me'],
 ['forbidden','普通用户直达管理页',g('forbidden','role=user'),'/settings','forbidden'],
 ['missing','路由未找到',g('missing'),'/frontend-audit-unknown'],
 ['expired','登录过期',g('expired'),'/?auth=expired','expired'],
 ['failure','账号请求失败',g('failure'),'/','failure'],
 ['loading','加载中',g('loading'),'/apps','loading'],
 ['empty','空数据',g('empty'),'/apps','onboarding'],
 ['retry','失败与重试',g('retry'),'/apps','dasherr'],
 ['notices','通知弹层',g('notices'),null],
 ['guide','平台接入指南',g('guide'),'/guide/voice'],
 ['webui-chat','WebUI · 对话',null,'/webui/index.html#chat'],
 ['webui-settings','WebUI · 设置',null,'/webui/index.html#settings'],
 ['webui-logs','WebUI · 日志',null,'/webui/index.html#logs'],
 ['samples','Console · 组件示例页','design-system.html','/samples.html'],
];
