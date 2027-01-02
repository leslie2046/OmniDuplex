"""Strict JSON-compatible YAML deployment mapping, without executable interpolation."""
import json
import os
from pathlib import Path
import re
import sys

PROFILES = {"cascade_judge_9b", "cascade_shared", "e2e"}
CLUSTERS = {"cluster_cascade": "cascade", "cluster_e2e": "minicpm-o"}
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
INSTANCE_KEYS = {
    "GPU_ID", "ASR_GPU_ID", "JUDGE_GPU_ID", "LLM_GPU_ID", "TALKER_GPU_ID",
    "CODEC_GPU_ID", "OMNI_PORT", "OMNI_MASTER_PORT", "WEB_BIND", "WEB_PORT",
    "OMNI_ALLOW_CONCURRENT", "OMNI_STAGE_INIT_TIMEOUT",
    "OMNI_INIT_TIMEOUT", "OMNI_INCREMENTAL_TTS",
}


def load_instances(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate config key")
            result[key] = value
        return result
    data = json.loads(path.read_text(), object_pairs_hook=unique)
    if not isinstance(data, dict) or not 1 <= len(data) <= 16:
        raise ValueError("Expected 1-16 project entries")
    instances = {}
    cluster_node = None
    for project, value in data.items():
        if not PROJECT.fullmatch(project):
            raise ValueError("Invalid project")
        row = {"profile": value} if isinstance(value, str) else value
        if isinstance(row, dict) and isinstance(row.get("profile"), str) and row["profile"] in CLUSTERS:
            mode = CLUSTERS[row["profile"]]
            match = re.fullmatch(r"od-([a-z][a-z0-9-]{0,30})-" + mode, project)
            node = row.get("node")
            if (not match or set(row) != {"profile", "node"} or not isinstance(node, str)
                    or not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", node)
                    or cluster_node not in (None, (match[1], node))):
                raise ValueError("Each host Agent requires one cluster and node identity")
            cluster_node = (match[1], node)
            instances[project] = {**row, "environment": {}}
            continue
        if not isinstance(row, dict) or set(row) - {"profile", "environment"}:
            raise ValueError("Invalid instance")
        profile, env = row.get("profile"), row.get("environment", {})
        if profile not in PROFILES or not isinstance(env, dict):
            raise ValueError("Invalid project/profile")
        for key, item in env.items():
            if key not in INSTANCE_KEYS or not isinstance(item, str) or not re.fullmatch(r"[A-Za-z0-9_.:,/-]{1,128}", item):
                raise ValueError("Invalid instance environment")
        instances[project] = {"profile": profile, "environment": env}
    if not instances:
        raise ValueError("No supported inference instances")
    return instances


def main():
    if len(sys.argv) < 3:
        raise SystemExit("Usage: pipeline.sh instance PROJECT ACTION")
    project = sys.argv[1]
    instance = load_instances(Path(os.environ.get("NODE_AGENT_CONFIG", "deploy/native/node-agent.yaml"))).get(project)
    if instance is None:
        raise SystemExit("Unknown instance")
    env = {**os.environ, **instance["environment"], "OMNI_PROJECT": project}
    profile = instance["profile"]
    if profile in CLUSTERS:
        raise SystemExit("Use pipeline.sh cascade or e2e cluster NODE ACTION")
    command = "cascade" if profile == "cascade_shared" else profile
    os.execvpe("sh", ["sh", "scripts/pipeline.sh", command, *sys.argv[2:]], env)


if __name__ == "__main__":
    main()
