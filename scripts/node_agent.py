"""One host agent; each configured Compose project has isolated credentials/journal."""
import argparse
from datetime import datetime, timezone
import urllib.request
from contextlib import ExitStack
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import runpy
import threading

import stage_control_agent as control
from stage_release import Release
from stage_capacity import CapacityStore
import host_resources
import host_network
from pipeline_config import CLUSTERS, load_instances

monitor = runpy.run_path(str(Path(__file__).with_name("inference-monitor.py")))
ROOT = Path("/state")
CONFIG = Path("/etc/omniduplex/node-agent.yaml")


def load_config(path):
    return {project: instance["profile"] for project, instance in load_instances(path).items()}


def credential(root, project, scope):
    directory = root / project / scope
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return control.token(directory)


def router(routes):
    class Router(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(5)
            super().setup()

        def log_message(self, *_):
            pass

        def dispatch(self):
            match = re.fullmatch(r"/projects/([a-z0-9][a-z0-9_-]{0,63})(/v1/.*)", self.path)
            if not match:
                self.send_error(404)
                return
            project, path = match.groups()
            scope = "host" if path == host_resources.ENDPOINT else "network" if path == host_network.ENDPOINT else "monitor" if path in ("/v1/monitor/snapshot", "/v1/monitor/snapshot?local_models=1") else "control"
            handler = routes.get((project, scope))
            method = getattr(handler, "do_" + self.command, None)
            if method is None or (scope == "control" and not path.startswith("/v1/control/")):
                self.send_error(404)
                return
            # Call the existing authenticated handlers, keeping their authorization,
            # limits, business logic and response shape unchanged.
            self.path = path
            self.__class__ = handler
            method(self)

        do_GET = dispatch
        do_POST = dispatch
    return Router


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=("serve", "token", "health", "capacity-rollback"), default="serve")
    parser.add_argument("project", nargs="?")
    parser.add_argument("scope", nargs="?")
    args = parser.parse_args()
    os.umask(0o077)
    instances = load_instances(CONFIG)
    projects = {project: instance["profile"] for project, instance in instances.items()}
    if args.action == "token":
        if args.project not in projects or args.scope not in ("monitor", "control") or (projects[args.project] == "e2e" and args.scope == "control"):
            parser.error("Specify a configured project and scope")
        print(credential(ROOT, args.project, args.scope))
        return
    if args.action == "capacity-rollback":
        profile = projects.get(args.project)
        if profile not in ("cascade_judge_9b", "cascade_shared") or not args.scope:
            parser.error("Specify a managed Native project and Stage")
        normalized = "cascade_judge_9b" if profile == "cascade_shared" else profile
        with control.maintenance_lock(control.MAINTENANCE_LOCK):
            result = CapacityStore(args.project, profile, normalized).rollback(args.scope)
        print("Saved previous capacity for next restart:", json.dumps(result, separators=(",", ":")))
        return
    if args.action == "health":
        for project, profile in projects.items():
            for scope, endpoint in (("monitor", "monitor/snapshot"), ("control", "control/health")):
                if scope == "control" and profile == "e2e":
                    continue
                req = urllib.request.Request(
                    f"http://127.0.0.1:8187/projects/{project}/v1/{endpoint}",
                    headers={"Authorization": "Bearer " + credential(ROOT, project, scope)})
                with urllib.request.urlopen(req, timeout=3) as response:
                    data = json.loads(response.read(65537))
                if scope == "monitor":
                    stamp = datetime.fromisoformat(data["sampled_at"])
                    if not -10 <= (datetime.now(timezone.utc) - stamp).total_seconds() <= 120:
                        raise ValueError("Stale snapshot")
        return
    interval = int(os.environ.get("NODE_AGENT_INTERVAL", "15"))
    if not 5 <= interval <= 60:
        raise ValueError("Invalid sampling interval")
    routes = {}
    samplers = []
    with ExitStack() as stack:
        guard = stack.enter_context((ROOT / "agent.lock").open("a"))
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            host = host_resources.HostSampler(ROOT, interval)
        except (OSError, ValueError):
            host = None
        if host is not None:
            samplers.append(host)
            network = host_network.HostNetworkSampler(host.host_ref)
            samplers.append(network)
        cluster_projects = {key: value for key, value in instances.items() if value["profile"] in CLUSTERS}
        if cluster_projects:
            import cluster_agent
            cluster_sampler = cluster_agent.Collector(cluster_projects, getattr(host, "host_ref", None), interval,
                                              monitor["sample_gpus"])
            samplers.append(cluster_sampler)
        for project, profile in projects.items():
            shared = profile == "cascade_shared"
            if shared:
                # Shared mode keeps the native five-stage inventory and labels.
                profile = "cascade_judge_9b"
            read = credential(ROOT, project, "monitor")
            if host is not None:
                routes[project, "host"] = host_resources.handler_for(host, read)
                routes[project, "network"] = host_resources.handler_for(network, read, host_network.ENDPOINT)
            if profile in CLUSTERS:
                routes[project, "monitor"] = monitor["handler_for"](cluster_sampler.views[project], read)
                routes[project, "control"] = cluster_agent.handler(
                    project, instances[project], credential(ROOT, project, "control"))
                continue
            local_sampler = monitor["Sampler"](project, profile, interval, readiness=True, stage_memory=True)
            samplers.append(local_sampler)
            routes[project, "monitor"] = monitor["handler_for"](local_sampler, read)
            if profile not in control.control.PROFILES:
                continue
            write = credential(ROOT, project, "control")
            release_dir = os.environ.get("CONTROL_RELEASE_DIR", "")
            release = (Release(release_dir, project, profile)
                       if not shared and release_dir and project == "omniduplex-stages" and profile == "cascade_judge_9b"
                       and not instances[project]["environment"] else None)
            capacity = CapacityStore(project, instances[project]["profile"], profile)
            journal = control.Journal(ROOT / project / "control", project, profile,
                                      execute=capacity.restart, release=release, parallel=True)
            routes[project, "control"] = control.handler(journal, write, capacity)
        with ThreadingHTTPServer(("0.0.0.0", 8187), router(routes)) as server:
            for sampler in samplers:
                threading.Thread(target=sampler.loop, daemon=True).start()
            try:
                server.serve_forever()
            finally:
                for sampler in samplers:
                    sampler.stop.set()


if __name__ == "__main__":
    main()
