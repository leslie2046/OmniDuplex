"""Orchestrate existing public lifecycle scripts for one co-located deployment."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from pipeline_config import load_instances

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ("cascade", "cascade_judge_9b", "e2e")
PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
MONITOR_LABEL = "io.omniduplex.stage-profile"
PROJECT_LABEL = "com.docker.compose.project"
SERVICE_LABEL = "com.docker.compose.service"
SHARED_LABEL = "io.omniduplex.shared-llm"
CONSOLE_SERVICES = {"db", "api", "web"}


def run(*args, capture=False):
    result = subprocess.run(list(args), cwd=ROOT, check=True, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            timeout=30 if capture else None)
    return result.stdout if capture else ""


def docker(*args):
    return run("docker", *args, capture=True).strip()


def check_local_docker():
    # These wrappers operate on one local host, not a remote Docker context.
    host = os.environ.get("DOCKER_HOST")
    context_host = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if any(not value.startswith("unix://") for value in (context_host, host) if value) or not context_host:
        raise ValueError("Only a local Unix Docker socket is supported; use per-host deployment commands remotely.")


def select(args):
    if args.instance and args.profile:
        raise ValueError("Choose a profile or --instance, not both.")
    if args.instance:
        config = Path(os.environ.get("NODE_AGENT_CONFIG", "deploy/native/node-agent.yaml"))
        if not config.is_absolute():
            config = ROOT / config
        entry = load_instances(config).get(args.instance)
        if entry is None:
            raise ValueError("Unknown instance in Node Agent configuration.")
        profile = "cascade" if entry["profile"] == "cascade_shared" else entry["profile"]
        project = args.instance
        selector = ("instance", project)
    else:
        profile = args.profile or "cascade"
        project = os.environ.get("OMNI_PROJECT") or ("omniduplex-unified" if profile == "e2e" else "omniduplex-stages")
        selector = (profile,)
    if not PROJECT.fullmatch(project) or project in ("omniduplex-console", "omniduplex-node-agent"):
        raise ValueError("Invalid inference Compose project.")
    return profile, project, selector


def inventory(project, profile):
    # Labels distinguish same-host multiple pipelines and shared/local modes.
    fmt = '{{.Label "com.docker.compose.project"}}|{{.Label "io.omniduplex.stage-profile"}}|{{.Label "io.omniduplex.shared-llm"}}'
    running = set()
    for line in docker("ps", "--filter", "label="+MONITOR_LABEL, "--format", fmt).splitlines():
        fields = line.split("|")
        if len(fields) != 3 or not PROJECT.fullmatch(fields[0]):
            raise ValueError("Invalid inference container inventory.")
        running.add(fields[0])
    if running - {project}:
        raise ValueError("Other local inference projects are running. Use the existing per-component commands instead of changing shared Console/Agent.")
    expected = "cascade_judge_9b" if profile == "cascade" else profile
    actual = docker("ps", "-a", "--filter", "label="+PROJECT_LABEL+"="+project,
                    "--format", fmt)
    for line in actual.splitlines():
        fields = line.split("|")
        if len(fields) != 3 or fields[0] != project or fields[1] != expected:
            raise ValueError("Selected project/profile does not match its existing containers.")
        if expected == "cascade_judge_9b" and (fields[2] == "1") != (profile == "cascade"):
            raise ValueError("Selected project has the other Cascade mode; stop it using its original profile.")
    return project in running


def active_services(project):
    result = docker("ps", "--filter", "label="+PROJECT_LABEL+"="+project,
                    "--format", '{{.Label "com.docker.compose.service"}}|{{.Label "com.docker.compose.oneoff"}}')
    services = set()
    oneoff = False
    for line in result.splitlines():
        fields = line.split("|")
        if len(fields) != 2 or not fields[0] or fields[1].lower() not in ("true","false"):
            raise ValueError("Unexpected Compose service inventory.")
        if fields[1].lower() == "true":
            oneoff = True
        else:
            services.add(fields[0])
    return services, oneoff


def wait_healthy(project, services, *, clock=time.monotonic, sleep=time.sleep):
    # Use actual health checks already defined by Compose; never scrape secrets.
    deadline = clock() + 240
    while clock() < deadline:
        pending = False
        for service in sorted(services):
            ids = docker("ps", "--no-trunc", "-q", "--filter", "label="+PROJECT_LABEL+"="+project,
                         "--filter", "label="+SERVICE_LABEL+"="+service).splitlines()
            if len(ids) > 1 or any(not re.fullmatch(r"[0-9a-f]{64}", cid) for cid in ids):
                raise ValueError(f"Ambiguous container identity: {project}/{service}")
            if not ids:
                pending = True
                continue
            state = docker("inspect", "--format",
                           "{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}", ids[0])
            if state == "running|healthy":
                continue
            if state != "running|starting":
                raise ValueError(f"Container not healthy: {project}/{service}")
            pending = True
        if not pending:
            return
        sleep(2)
    raise ValueError(f"Timed out waiting for healthy containers: {project}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop", "upgrade"))
    parser.add_argument("profile", nargs="?", choices=PROFILES,
                        help="default: cascade")
    parser.add_argument("--instance", metavar="PROJECT", help="explicit configured instance instead of a profile")
    parser.add_argument("--drained", action="store_true",
                        help="operator confirms all affected clients and maintenance work are drained (not an automatic drain)")
    args = parser.parse_args(argv)
    try:
        if args.action in ("stop", "upgrade") and not args.drained:
            raise ValueError("Pause and drain all affected clients/instances first, then pass --drained.")
        if args.action == "upgrade" and os.environ.get("OMNI_CONFIRM_DRAINED") == "1":
            raise ValueError("Use pipeline.sh directly for immutable digest release; unset OMNI_CONFIRM_DRAINED for ordinary tag-based upgrade-all.")
        if os.environ.get("OMNI_STAGE_DEPLOY_DIR"):
            raise ValueError("Run from the normal deployment checkout, not an internal release directory.")
        if not all((ROOT / env).is_file() for env in (".env.console", ".env.pipeline")):
            raise ValueError("Configure .env.console and .env.pipeline first.")
        profile, project, selector = select(args)
        if profile == "cascade":
            settings = (ROOT / ".env.pipeline").read_text().splitlines()
            for key in ("OMNI_ASR_ROLE", "OMNI_NATIVE_ROLE"):
                role = next((line.partition("=")[2] for line in settings if line.startswith(key + "=")), "local")
                if os.environ.get(key, role) != "local":
                    raise ValueError("Use pipeline.sh on each host for remote stages.")
        check_local_docker()
        running = inventory(project, profile)
        agent, agent_oneoff = active_services("omniduplex-node-agent")
        console, console_oneoff = active_services("omniduplex-console")
        pipeline = ("sh", "scripts/pipeline.sh", *selector)
        agent_cmd = ("sh", "scripts/pipeline.sh", "agent")
        console_cmd = ("sh", "scripts/console.sh")
        print(f"{args.action}: local project {project} ({profile}), shared Console + Node Agent", flush=True)

        affects_console = args.action != "start" or args.drained or not CONSOLE_SERVICES <= console
        if agent_oneoff or (affects_console and console_oneoff):
            raise ValueError("A one-off maintenance container is running. Finish it before changing shared services.")
        if affects_console and "backup" in console:
            raise ValueError("Console backup worker is running. First use console.sh backup-stop with its existing configuration; restart it separately if needed.")
        if args.action == "upgrade" and (not running or "agent" not in agent or not CONSOLE_SERVICES <= console):
            raise ValueError("upgrade-all requires the selected running instance, Console and Agent; use start-all or repair first.")
        if args.action == "start" and console & CONSOLE_SERVICES and not CONSOLE_SERVICES <= console and not args.drained:
            raise ValueError("Console is partly running; drain affected clients before repair.")
        if args.action in ("start", "upgrade"):
            run(*console_cmd, "check")
            run(*pipeline, "ps", capture=True)
        if args.action == "start":
            # An already-running target must not be recreated by a repeated
            # start, in particular the E2E start path uses --force-recreate.
            if running and not args.drained:
                if "agent" not in agent or not CONSOLE_SERVICES <= console:
                    raise ValueError("Deployment is partly running. Drain affected clients and retry with --drained, or repair components individually.")
                wait_healthy("omniduplex-node-agent", {"agent"})
                wait_healthy("omniduplex-console", CONSOLE_SERVICES)
                run(*pipeline, "verify")
                print("Target already running; no services were restarted. Verify Console login separately.")
                return 0
            if "agent" not in agent or args.drained:
                run(*agent_cmd, "start")
            wait_healthy("omniduplex-node-agent", {"agent"})
            if not CONSOLE_SERVICES <= console or args.drained:
                run(*console_cmd, "start")
            wait_healthy("omniduplex-console", CONSOLE_SERVICES)
            run(*pipeline, "start")
            run(*pipeline, "verify")
        elif args.action == "stop":
            run(*pipeline, "stop")
            run(*console_cmd, "stop")
            run(*agent_cmd, "stop")
        else:
            # Pre-pull all required images before the first restart.
            # Each existing upgrade command still owns its change detection,
            # locks, actual pull and lifecycle; do not emulate them here.
            run(*agent_cmd, "pull")
            run(*console_cmd, "pull")
            run(*pipeline, "pull")
            run(*agent_cmd, "upgrade")
            wait_healthy("omniduplex-node-agent", {"agent"})
            run(*console_cmd, "upgrade")
            wait_healthy("omniduplex-console", CONSOLE_SERVICES)
            run(*pipeline, "upgrade")
            run(*pipeline, "verify")
        print("Completed selected local operation. No automatic traffic resume; verify actual service before resuming.")
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        if isinstance(exc, subprocess.TimeoutExpired):
            print("A readiness command timed out; remaining steps were not run.", file=sys.stderr)
            return 2
        if isinstance(exc, subprocess.CalledProcessError):
            # Commands already print diagnostics. Do not log their arguments
            # or environment, and never continue to another lifecycle step.
            print("A component command failed; remaining steps were not run. Inspect the actual state; no automatic recovery.", file=sys.stderr)
            return exc.returncode if exc.returncode > 0 else 1
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
