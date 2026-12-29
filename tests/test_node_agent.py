import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import node_agent


class NodeAgentTests(unittest.TestCase):
    def test_host_sampler_shared_and_isolated(self):
        from host_resources import HostSampler, handler_for
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"stat").write_text("cpu 10 0 10 80 0 0 0 0\ncpu0 0 0\n")
            (root/"meminfo").write_text("MemTotal: 1000 kB\nMemAvailable: 400 kB\n")
            (root/"cpuinfo").write_text("processor: 0\nphysical id: 0\ncore id: 0\n")
            host=HostSampler(root,15,root=root,is_mounted=lambda p:p.name!="storage")
            first=host.sample()
            self.assertIsNone(first["cpu_percent"])
            self.assertEqual(first["memory_used_bytes"],600*1024)
            self.assertEqual(first["cpu_cores"],1)
            self.assertIsNone(first["storage_total_bytes"])
            (root/"stat").write_text("cpu 20 0 20 160 0 0 0 0\ncpu0 0 0\n")
            self.assertEqual(host.sample()["cpu_percent"],20)
            self.assertEqual(HostSampler(root,15).host_ref,host.host_ref)
            (root/"stat").write_text("cpu 1 0 1 8 0 0 0 0\ncpu0 0 0\n")
            self.assertIsNone(host.sample()["cpu_percent"])
            tokens={p:node_agent.credential(root,p,"monitor") for p in ("one","two")}
            routes={(p,"host"):handler_for(host,t) for p,t in tokens.items()}
            with ThreadingHTTPServer(("127.0.0.1",0),node_agent.router(routes)) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    def get(p,t):
                        request=urllib.request.Request(f"http://127.0.0.1:{server.server_port}/projects/{p}/v1/monitor/host-resources",
                            headers={"Authorization":"Bearer "+t})
                        with urllib.request.urlopen(request,timeout=3) as response:return json.load(response)
                    self.assertEqual(get("one",tokens["one"]),get("two",tokens["two"]))
                    with self.assertRaises(urllib.error.HTTPError) as failure:get("two",tokens["one"])
                    self.assertEqual(failure.exception.code,401)
                finally:
                    server.shutdown()
                    thread.join()

    def test_project_scope_and_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            routes = {}
            for project in ("one", "two"):
                for scope in ("monitor", "control"):
                    token = node_agent.credential(root, project, scope)
                    self.assertEqual(token, node_agent.credential(root, project, scope))
                    if scope == "monitor":
                        sampler = node_agent.monitor["Sampler"](project, "cascade_judge_9b", 15)
                        sampler.payload = json.dumps({"project": project, "native_readiness": {
                            "local_models": {"llm":"Qwen/Model-"+project}, "stages":[]}}).encode()
                        handler = node_agent.monitor["handler_for"](sampler, token)
                    else:
                        journal = node_agent.control.Journal(root / project / scope, project, "cascade_judge_9b")
                        handler = node_agent.control.handler(journal, token)
                    routes[project, scope] = handler
            tokens = {node_agent.credential(root, project, scope) for project, scope in routes}
            self.assertEqual(len(tokens), 4)
            with ThreadingHTTPServer(("127.0.0.1", 0), node_agent.router(routes)) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def request(project, path, token, method="GET"):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{server.server_port}/projects/{project}/v1/{path}",
                            headers={"Authorization": "Bearer " + token}, method=method)
                        try:
                            with urllib.request.urlopen(req, timeout=3) as resp:
                                return resp.status, json.load(resp)
                        except urllib.error.HTTPError as exc:
                            return exc.code, None
                    reader = node_agent.credential(root, "one", "monitor")
                    writer = node_agent.credential(root, "one", "control")
                    self.assertEqual(request("one", "monitor/snapshot", reader),
                                     (200, {"project": "one","native_readiness":{"stages":[]}}))
                    self.assertEqual(request("one", "monitor/snapshot?local_models=1", reader)[1]
                                     ["native_readiness"]["local_models"], {"llm":"Qwen/Model-one"})
                    self.assertEqual(request("two", "monitor/snapshot?local_models=1", reader)[0], 401)
                    self.assertEqual(request("one", "monitor/snapshot?local_models=1", writer)[0], 401)
                    self.assertEqual(request("two", "monitor/snapshot", reader)[0], 401)
                    self.assertEqual(request("one", "monitor/snapshot", writer)[0], 401)
                    self.assertEqual(request("one", "control/health", writer),
                        (200,{"version":1,"profile":"cascade_judge_9b","parallel_restart":False,"api_worker_restart":False}))
                    self.assertEqual(request("one", "control/restart", reader, "POST")[0], 401)
                    self.assertEqual(request("two", "control/health", writer)[0], 401)
                    self.assertEqual(request("unknown", "monitor/snapshot", reader)[0], 404)
                finally:
                    server.shutdown()
                    thread.join()

    def test_config_rejects_duplicate_unknown_and_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.yaml"
            for raw in ('{"a":"cascade_judge_api"}', '{"a":"cascade_judge_9b","a":"e2e"}', '{"../a":"cascade_judge_9b"}', '{"a":"unknown"}', '[]'):
                p.write_text(raw)
                with self.assertRaises(ValueError):
                    node_agent.load_config(p)
            p.write_text('{"a":"cascade_judge_9b","b":"e2e"}')
            self.assertEqual(node_agent.load_config(p), {"a": "cascade_judge_9b", "b": "e2e"})

    def test_shared_config(self):
        path = Path(__file__).resolve().parents[1] / "deploy/native/node-agent.shared.yaml"
        self.assertEqual(node_agent.load_config(path)["omniduplex-stages"], "cascade_shared")

    def test_instance_params_reject_credentials(self):
        from pipeline_config import load_instances
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instances.yaml"
            path.write_text('{"local":{"profile":"cascade_judge_9b","environment":{"GPU_ID":"1","OMNI_PORT":"8091"}}}')
            self.assertEqual(load_instances(path)["local"]["environment"]["GPU_ID"], "1")
            path.write_text('{"local":{"profile":"cascade_judge_9b","environment":{"OMNI_LLM_API_RESOLVE_TOKEN":"secret"}}}')
            with self.assertRaises(ValueError):
                load_instances(path)


from unittest.mock import patch
from stage_capacity import CapacityStore, config, control


class CapacityTests(unittest.TestCase):
    def test_save_is_desired_only_and_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rev = 0
            values = {'head':4,'llm':1,'asr-api':4}
            def inventory(*_):
                return [{'service':s,'id':str(i)*64,'running':True,'external':None} for i,s in enumerate(values)]
            def runner(argv):
                name = list(values)[int(argv[1][0])]
                return json.dumps({'project':'one','profile':'cascade_shared','service':name,'revision':rev,'value':values[name],'startup':values[name]})
            store=CapacityStore('one','cascade_shared','cascade_judge_9b',root,runner)
            with patch.object(control,'inventory',inventory):
                rows=store.inspect()['rows'];self.assertTrue(all(r['editable'] for r in rows))
                result=store.save({'service':'head','value':7,'revision':0})
                head=next(r for r in result['rows'] if r['service']=='head')
                self.assertEqual((head['startup'],head['effective']), (7,4))
                self.assertIsNone(store.guard_restart('llm'))  # unrelated Head pending is not applied
                with self.assertRaises(control.Rejected): store.save({'service':'head','value':8,'revision':0})
                self.assertFalse((root/'two.json').exists())
                rev=1;values['head']=7
                self.assertEqual(next(r for r in store.inspect()['rows'] if r['service']=='head')['effective'],7)
                store.guard_restart('llm')
                rollback=store.rollback('head');self.assertEqual((rollback['before'],rollback['after']),(7,4));self.assertEqual(config.read(root,'one','cascade_shared')['values']['head'],4)

    def test_save_reads_each_runtime_once_and_preserves_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);values={'head':4,'asr':1,'judge':1,'llm':1,'talker':1,'code2wav':1,'asr-api':4,'llm-api':4,'tts-api':4}
            reads=[]
            def inventory(*_):
                return [{'service':s,'id':str(i)*64,'running':True,'external':None} for i,s in enumerate(values)]
            def runner(argv):
                name=list(values)[int(argv[1][0])]
                reads.append(name)
                return json.dumps({'project':'one','profile':'cascade_shared','service':name,'revision':0,'value':values[name],'startup':values[name]})
            store=CapacityStore('one','cascade_shared','cascade_judge_9b',root,runner)
            with patch.object(control,'inventory',inventory):
                saved=store.save({'service':'tts-api','value':8,'revision':0})
                self.assertEqual(sorted(reads),sorted(values))
                self.assertEqual(saved['revision'],1)
                self.assertTrue(all('loaded_startup' not in r for r in saved['rows']))
                tts=next(r for r in saved['rows'] if r['service']=='tts-api')
                self.assertEqual((tts['startup'],tts['effective'],tts['loaded_revision']),(8,4,0))
                self.assertEqual(config.read(root,'one','cascade_shared')['values'],{'tts-api':8})

    def test_preparation_preserves_records_and_skips_unsafe_links(self):
        import os,stat
        from prepare_capacity_state import prepare
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'capacity';root.mkdir()
            row=root/'one.json';row.write_bytes(b'{"existing":1}');row.chmod(0o644)
            unrelated=Path(tmp)/'other';unrelated.write_bytes(b'unchanged');unrelated.chmod(0o644)
            (root/'symlink.json').symlink_to(unrelated)
            os.link(unrelated,root/'hard.json')
            (root/'subdir.json').mkdir()
            prepare(root,os.geteuid(),os.getegid())
            self.assertEqual(stat.S_IMODE(root.stat().st_mode),0o755)
            self.assertEqual(stat.S_IMODE(row.stat().st_mode),0o600)
            self.assertEqual(row.read_bytes(),b'{"existing":1}')
            self.assertEqual(unrelated.read_bytes(),b'unchanged')
            self.assertEqual(stat.S_IMODE(unrelated.stat().st_mode),0o644)
            self.assertTrue((root/'symlink.json').is_symlink())

    def test_capacity_storage_error_is_structured_and_does_not_leak(self):
        import errno
        from types import SimpleNamespace
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);lock=root/'lock';lock.touch()
            token=node_agent.credential(root,'one','control')
            journal=node_agent.control.Journal(root/'one'/'control','one','cascade_judge_9b')
            fake=Mock()
            handler=node_agent.control.handler(journal,token,fake)
            with patch.object(node_agent.control,'MAINTENANCE_LOCK',lock),ThreadingHTTPServer(('127.0.0.1',0),handler) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
                try:
                    for exc,code in [(PermissionError(errno.EACCES,'private path','secret'), 'capacity_storage_unavailable'),
                                     (OSError(errno.EIO,'private detail'), 'capacity_save_unconfirmed')]:
                        fake.save.side_effect=exc
                        req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}/v1/control/capacity',
                            headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'},
                            data=b'{"service":"head","value":8,"revision":0}',method='POST')
                        with self.assertRaises(urllib.error.HTTPError) as response:
                            urllib.request.urlopen(req,timeout=3)
                        self.assertEqual(response.exception.code,503)
                        self.assertEqual(json.load(response.exception),{'code':code})
                finally:
                    server.shutdown();thread.join()

    def test_worker_only_restart_and_staggered_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);rev=0
            values={'head':4,'asr':1,'llm':1,'asr-api':4}
            def inventory(*_):
                return [{'service':s,'id':str(i)*64,'running':True,'external':None} for i,s in enumerate(values)]
            def runner(argv):
                name=list(values)[int(argv[1][0])]
                return json.dumps({'project':'one','profile':'cascade_shared','service':name,'revision':rev,'value':values[name],'startup':values[name]})
            store=CapacityStore('one','cascade_shared','cascade_judge_9b',root,runner)
            with patch.object(control,'inventory',inventory):
                store.save({'service':'asr-api','value':5,'revision':0});values['asr-api']=5;rev=1
                self.assertEqual(config.native_targets(config.read(root,'one','cascade_shared')),{})
                store.guard_restart('llm')  # Worker-only saves may not block an unrelated Native restart.
                store.save({'service':'asr','value':2,'revision':1});rev=2;values['asr']=2
                store.guard_restart('llm')
                store.save({'service':'llm','value':3,'revision':2})  # failed startup; actual remains 1
                self.assertIsNone(store.guard_restart('asr'))  # unrelated pending LLM is not applied
                with self.assertRaises(control.Rejected):store.guard_restart('llm')
                r=store.rollback('llm');self.assertEqual((r['before'],r['after']),(3,1))
                self.assertEqual(config.read(root,'one','cascade_shared')['values'],{'asr-api':5,'asr':2,'llm':1})
                store.guard_restart('asr')
                with self.assertRaises(control.Rejected):store.rollback('head')

    def test_independent_target_apply_requires_worker_and_head_contract(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            values={'head':4,'asr':10,'llm':7,'asr-api':4}
            desired={'head':5,'asr':8,'llm':9,'asr-api':5}
            config.write(root,{'version':1,'project':'one','profile':'cascade_shared','revision':4,
                               'values':desired,'previous':values})
            generations={s:'2026-12-25T00:00:00+00:00' for s in values}
            ids={s:format(i+1,'064x') for i,s in enumerate(values)}
            contracts={'asr':{'value':10,'revision':None,'attachment':None,'nonce':None},
                       'llm':{'value':7,'revision':None,'attachment':None,'nonce':None}}
            loaded_revision={s:0 for s in values}
            def inventory(*_):
                return [{'service':s,'id':ids[s],'running':True,'external':None,'started':generations[s]} for s in values]
            def runner(argv):
                service=next(s for s in values if ids[s]==argv[1])
                if argv[-1]=='--head-contract':
                    return json.dumps({'protocol':1,'project':'one','profile':'cascade_shared','stages':contracts})
                data={'project':'one','profile':'cascade_shared','service':service,'revision':loaded_revision[service],
                      'value':values[service],'startup':values[service]}
                if argv[-1]=='--stage-contract':data['nonce']='a'*32
                return json.dumps(data)
            store=CapacityStore('one','cascade_shared','cascade_judge_9b',root,runner)
            lock=root/'lock';lock.touch()
            def restarted(*_, **kwargs):
                generations['asr']='2026-12-25T00:01:00+00:00'
                values['asr']=8;loaded_revision['asr']=4
                contracts['asr']={'value':8,'revision':4,'attachment':'b'*32,'nonce':'a'*32}
                return {'state':'service_routable'}
            with patch.object(control,'inventory',inventory),patch.object(node_agent.control,'MAINTENANCE_LOCK',lock),patch.object(control,'restart',side_effect=restarted) as restart:
                plan=store.guard_restart('asr')
                self.assertEqual((plan['service'],plan['value'],plan['revision']),('asr',8,4))
                self.assertFalse(store.verify_target(plan))
                self.assertEqual(store.restart('one','cascade_judge_9b','asr',ids['asr'][:12],generations['asr'])['state'],'service_routable')
                restart.assert_called_once()
                self.assertTrue(store.verify_target(plan))
                # Existing host CLI uses Compose recreate, whereas remote Agent
                # restarts must keep the immutable Docker container identity.
                old_id=ids['asr'];ids['asr']='d'*64
                self.assertTrue(store.verify_target(plan))
                self.assertFalse(store.verify_target(plan,parallel=True))
                ids['asr']=old_id
                self.assertEqual((values['head'],values['llm'],values['asr-api']),(4,7,4))
                self.assertEqual(config.read(root,'one','cascade_shared')['values'],desired)
                for key,val in [('nonce','c'*32),('revision',3),('value',9),('attachment',None)]:
                    before=contracts['asr'][key];contracts['asr'][key]=val
                    self.assertFalse(store.verify_target(plan));contracts['asr'][key]=before
                vals=values['asr'];values['asr']=10
                self.assertFalse(store.verify_target(plan));values['asr']=vals
                before=generations['head'];generations['head']='2026-12-25T00:02:00+00:00'
                self.assertFalse(store.verify_target(plan));generations['head']=before
                before=generations['llm'];generations['llm']='2026-12-25T00:02:00+00:00'
                self.assertFalse(store.verify_target(plan));generations['llm']=before
                self.assertIsNone(store.guard_restart('asr-api'))
                self.assertEqual(store.guard_restart('llm')['value'],9)
                # A failed verification must never become a terminal successful operation.
                values['asr']=10
                restart.side_effect=lambda *_,**kwargs:{'state':'service_routable'}
                result=store.restart('one','cascade_judge_9b','asr',ids['asr'][:12],generations['asr'])
                self.assertEqual(result,{'state':'unknown','code':'capacity_apply_unverified'})

    def test_parallel_native_and_api_worker_capacity_readback(self):
        import concurrent.futures
        import time
        import stage_control as control
        import stage_control_agent as agent
        from stage_capacity import CapacityStore, config
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); lock=root/"maintenance.lock";lock.touch()
            base={'head':4,'asr':10,'llm':7,'tts-api':4}
            desired={'head':5,'asr':8,'llm':9,'tts-api':6}
            config.write(root,{'version':1,'project':'one','profile':'cascade_shared','revision':4,
                               'values':desired,'previous':base})
            ids={s:format(i+1,'064x') for i,s in enumerate(base)}
            original='2026-12-25T00:00:00+00:00'
            updated='2026-12-25T00:01:00+00:00'
            generations={s:original for s in base}
            values=base.copy(); rev={s:0 for s in base}
            contracts={s:{'value':values[s],'revision':None,'attachment':None,'nonce':None} for s in ('asr','llm')}
            mutex=threading.RLock()
            arrived=threading.Barrier(3); changed=threading.Barrier(3)
            def inventory(*_):
                with mutex:return [{'service':s,'id':ids[s],'running':True,'external':None,'started':generations[s]} for s in values]
            def runner(args):
                service=next(s for s in values if ids[s]==args[1])
                with mutex:
                    if args[-1]=='--head-contract':
                        return json.dumps({'protocol':1,'project':'one','profile':'cascade_shared','stages':contracts})
                    result={'project':'one','profile':'cascade_shared','service':service,
                            'revision':rev[service],'value':values[service],'startup':values[service]}
                    if args[-1]=='--stage-contract':result['nonce']=('a' if service=='asr' else 'b')*32
                    return json.dumps(result)
            def restart(project,profile,service,replica,started_at,**kwargs):
                rows={r['service']:r for r in inventory()}
                kwargs['on_dispatch'](rows['head'],rows[service])
                arrived.wait(3)
                with mutex:
                    generations[service]=updated
                    values[service]=desired[service]
                    rev[service]=4
                    if service in contracts:
                        contracts[service]={'value':desired[service],'revision':4,'attachment':'c'*32,
                            'nonce':('a' if service=='asr' else 'b')*32}
                    # Deliberate one-target readback failure must not poison peers.
                    if service=='tts-api':values[service]=4
                changed.wait(3)
                return {'state':'service_routable'}
            store=CapacityStore('one','cascade_shared','cascade_judge_9b',root,runner)
            with patch.object(control,'inventory',inventory),patch.object(agent,'MAINTENANCE_LOCK',lock),patch.object(control,'restart',side_effect=restart):
                with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                    result={s:pool.submit(store.restart,'one','cascade_judge_9b',s,ids[s][:12],original) for s in ('asr','llm','tts-api')}
                    result={s:f.result(timeout=5) for s,f in result.items()}
                self.assertEqual(result['asr']['state'],'service_routable')
                self.assertEqual(result['llm']['state'],'service_routable')
                self.assertEqual(result['tts-api'],{'state':'unknown','code':'capacity_apply_unverified'})
                self.assertEqual(generations['head'],original)
                self.assertEqual(config.read(root,'one','cascade_shared')['values'],desired)

    def test_parallel_peer_authorization_is_exact_and_epoch_bound(self):
        from stage_capacity import RestartEpoch
        epoch=RestartEpoch();head=['h','ts']
        old={'llm':['l','old',True],'talker':['t','old',True]}
        changed={'llm':['l','new',False],'talker':['t','old',True]}
        epoch.begin('asr');epoch.begin('llm')
        self.assertFalse(epoch.permits(old,changed,head))
        epoch.dispatch('llm',{'id':'h','started':'ts'},{'id':'l','started':'old'})
        with self.assertRaisesRegex(__import__('stage_control').Rejected,'head_generation_changed'):
            epoch.dispatch('asr',{'id':'h','started':'changed'},{'id':'a','started':'old'})
        self.assertTrue(epoch.permits(old,changed,head))
        self.assertFalse(epoch.permits(old,{**changed,'talker':['t','new',True]},head))
        self.assertFalse(epoch.permits(old,{**changed,'llm':['different','new',True]},head))
        self.assertFalse(epoch.permits(old,changed,['h','other']))
        epoch.end('llm',['l','new',True])
        self.assertTrue(epoch.permits(old,{**changed,'llm':['l','new',True]},head))
        self.assertFalse(epoch.permits(old,{**changed,'llm':['l','unapproved',True]},head))
        epoch.end('asr',None);epoch.begin('talker')
        self.assertFalse(epoch.permits(old,changed,head))
        epoch.end('talker',None)

    def test_restart_capacity_refusal_is_durable_and_correlated(self):
        import time
        from http.client import HTTPConnection
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock = root / "maintenance.lock"
            lock.touch()
            credential = node_agent.credential(root, "one", "control")
            store = CapacityStore("one", "cascade_shared", "cascade_judge_9b", root)
            config.write(root, {"version": 1, "project": "one", "profile": "cascade_shared", "revision": 1,
                                "values": {"head": 5, "asr": 8}, "previous": {"head": 4, "asr": 10}})
            readback = {"rows": [{"service": "head", "effective": 4}, {"service": "asr", "effective": 10}]}
            journal = node_agent.control.Journal(root / "one" / "control", "one", "cascade_judge_9b",
                                                  execute=store.restart, parallel=True)
            routes = {("one", "control"): node_agent.control.handler(journal, credential, store)}
            restart = Mock(return_value={"state": "service_routable"})
            with (patch.object(node_agent.control, "MAINTENANCE_LOCK", lock),
                  patch.object(store, "inspect", return_value=readback) as inspect,
                  patch.object(control, "restart", restart),
                  ThreadingHTTPServer(("127.0.0.1", 0), node_agent.router(routes)) as server):
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def request(path, body=None):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{server.server_port}/projects/one/v1/control/{path}",
                            headers={"Authorization": "Bearer " + credential, "Content-Type": "application/json"},
                            data=json.dumps(body).encode() if body is not None else None)
                        with urllib.request.urlopen(req, timeout=3) as response:
                            return response.status, json.load(response)
                    status, capabilities = request("health")
                    self.assertEqual(status,200)
                    self.assertIs(capabilities["parallel_restart"],True)
                    self.assertIs(capabilities["api_worker_restart"],True)
                    def terminal(op_id):
                        deadline = time.monotonic() + 3
                        while time.monotonic() < deadline:
                            try:
                                status, result = request("operations/" + op_id)
                            except urllib.error.HTTPError as exc:
                                if exc.code != 404:
                                    raise
                                time.sleep(.01)
                                continue
                            self.assertEqual(status, 200)
                            if result["state"] != "running":
                                return result
                            time.sleep(.01)
                        self.fail("Journal did not record a terminal result")
                    body = dict(id="1"*32, service="asr", replica="a"*12,
                                started_at="2026-12-25T00:00:00+00:00", confirm=True)
                    for op_id in ("1"*32, "2"*32):
                        intent = dict(body, id=op_id)
                        if op_id == "1"*32:
                            status, _ = request("restart", intent)
                            self.assertEqual(status, 202)
                        else:
                            # Send the entire POST then drop the transport before reading.
                            # Polling by the exact ID must recover the durable refusal.
                            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                            connection.request("POST", "/projects/one/v1/control/restart",
                                               body=json.dumps(intent),
                                               headers={"Authorization": "Bearer " + credential,
                                                        "Content-Type": "application/json"})
                            connection.close()
                        result = terminal(op_id)
                        self.assertEqual((result["id"], result["service"], result["replica"],
                                          result["state"], result["code"], result["readiness_verified"]),
                                         (op_id, "asr", body["replica"], "rejected",
                                          "pipeline_restart_required", False))
                        self.assertEqual(request("restart", intent), (202, result))
                    restart.assert_not_called()
                    self.assertEqual(inspect.call_count, 2)  # exactly one check per accepted intent
                    # A supported API Worker is independent of Native pending capacity.
                    worker = dict(body, id="3"*32, service="asr-api")
                    with patch.object(store,"_worker_plan",return_value=None), patch.object(store,"_verify_worker",return_value=True):
                        self.assertEqual(request("restart", worker)[0], 202)
                        self.assertEqual(terminal(worker["id"])["state"], "service_routable")
                    restart.assert_called_once()
                    self.assertEqual(restart.call_args.args,("one","cascade_judge_9b","asr-api",body["replica"],body["started_at"]))
                    restart.reset_mock()
                    # A competing maintenance lock must remain a durable refusal.
                    with node_agent.control.maintenance_lock(lock):
                        blocked = dict(body, id="4"*32)
                        self.assertEqual(request("restart", blocked)[0], 202)
                        self.assertEqual(terminal(blocked["id"])["code"], "maintenance_in_progress")
                    restart.assert_not_called()
                    with self.assertRaises(urllib.error.HTTPError) as missing:
                        request("operations/" + "5"*32)
                    self.assertEqual(missing.exception.code, 404)
                finally:
                    server.shutdown()
                    thread.join()

    def test_invalid_targets_and_corrupt_config(self):
        for value in (True,-1,0,129,'5'):
            with self.assertRaises(ValueError): config.validate_values('cascade_shared',{'tts-api':value})
        with self.assertRaises(ValueError): config.validate_values('aura',{'judge':1})
        with self.assertRaises(ValueError): config.record_path('/tmp','../other')
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'one.json';p.write_text('{"values":{"head":999999}}')
            with patch.dict('os.environ',{'OMNI_CAPACITY_PROJECT':'one','OMNI_CAPACITY_PROFILE':'cascade_shared'}):
                self.assertIsNone(config.configured(Path(tmp)))

    def test_loaded_report_matches_role_and_live_pid(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(config, 'REPORT', Path(tmp)/'report.json'), patch.dict('os.environ',{
                'OMNI_CAPACITY_PROJECT':'one','OMNI_CAPACITY_PROFILE':'cascade_shared','OMNI_CAPACITY_SERVICE':'head','OMNI_CAPACITY_LOADED_REVISION':'2','OMNI_CAPACITY_STARTUP_VALUE':'6'}):
            config.report_loaded(99, 'stage')
            self.assertFalse(config.REPORT.exists())
            config.report_loaded(5, 'head')
            self.assertEqual(config.loaded(),{'project':'one','profile':'cascade_shared','service':'head','revision':2,'value':5,'startup':6})
            data=json.loads(config.REPORT.read_text());data['start']='stale';config.REPORT.write_text(json.dumps(data))
            with self.assertRaises(ValueError):config.loaded()

    def test_profile_only_updates_declared_capacity(self):
        source={'pipeline':'omniduplex_cascade_judged','duplex_session':{'max_sessions':4},'stages':[{'stage_id':2,'max_num_seqs':1,'model':'fixed'}]}
        self.assertTrue(config.apply_native(source,{'profile':'cascade_shared','values':{'head':6,'llm':3}}))
        self.assertEqual(source,{'pipeline':'omniduplex_cascade_judged','duplex_session':{'max_sessions':6},'stages':[{'stage_id':2,'max_num_seqs':3,'model':'fixed'}]})
