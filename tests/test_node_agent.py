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
    def test_project_scope_and_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            routes = {}
            for project in ("one", "two"):
                for scope in ("monitor", "control"):
                    token = node_agent.credential(root, project, scope)
                    self.assertEqual(token, node_agent.credential(root, project, scope))
                    if scope == "monitor":
                        sampler = node_agent.monitor["Sampler"](project, "aura", 15)
                        sampler.payload = json.dumps({"project": project, "native_readiness": {
                            "local_models": {"llm":"Qwen/Model-"+project}, "stages":[]}}).encode()
                        handler = node_agent.monitor["handler_for"](sampler, token)
                    else:
                        journal = node_agent.control.Journal(root / project / scope, project, "aura")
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
                    self.assertEqual(request("one", "control/health", writer)[0], 200)
                    self.assertEqual(request("one", "control/restart", reader, "POST")[0], 401)
                    self.assertEqual(request("two", "control/health", writer)[0], 401)
                    self.assertEqual(request("unknown", "monitor/snapshot", reader)[0], 404)
                finally:
                    server.shutdown()
                    thread.join()

    def test_config_rejects_duplicate_unknown_and_path_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.yaml"
            for raw in ('{"a":"cascade_judge_api"}', '{"a":"aura","a":"e2e"}', '{"../a":"aura"}', '{"a":"unknown"}', '[]'):
                p.write_text(raw)
                with self.assertRaises(ValueError):
                    node_agent.load_config(p)
            p.write_text('{"a":"aura","b":"e2e"}')
            self.assertEqual(node_agent.load_config(p), {"a": "aura", "b": "e2e"})

    def test_shared_config(self):
        path = Path(__file__).resolve().parents[1] / "deploy/native/node-agent.shared.yaml"
        self.assertEqual(node_agent.load_config(path)["omniduplex-stages"], "cascade_shared")

    def test_instance_params_reject_credentials(self):
        from pipeline_config import load_instances
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instances.yaml"
            path.write_text('{"local":{"profile":"aura","environment":{"GPU_ID":"1","OMNI_PORT":"8091"}}}')
            self.assertEqual(load_instances(path)["local"]["environment"]["GPU_ID"], "1")
            path.write_text('{"local":{"profile":"aura","environment":{"OMNI_LLM_API_RESOLVE_TOKEN":"secret"}}}')
            with self.assertRaises(ValueError):
                load_instances(path)
