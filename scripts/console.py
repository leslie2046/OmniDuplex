"""Build and operate the standalone OmniDuplex console with Docker Compose."""
import argparse
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

from console_backup import operate as database_operation, directory as private_directory


ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env.console"
PROBE = """
from http.client import HTTPConnection, HTTPException
from time import sleep
for attempt in range(8):
    conn = HTTPConnection('web', 8080, timeout=5)
    try:
        conn.request('GET', '/api/me')
        response = conn.getresponse()
        if response.status == 401 and b'session_expired' in response.read():
            break
    except (OSError, HTTPException):
        pass
    finally:
        conn.close()
    sleep(2)
else:
    raise SystemExit('Unexpected anonymous /api/me response. Check API and database logs.')
print('Console proxy, API and database ready.')

"""

AGENT_PROBE = """
import json
import os
import httpx
from urllib.parse import urlsplit

with httpx.Client(timeout=3, trust_env=False, follow_redirects=False) as client:
    for key, suffix in [('OD_INFERENCE_MONITORS', ''), ('OD_STAGE_CONTROLS', '/health')]:
        for name, cfg in json.loads(os.getenv(key) or '{}').items():
            url = cfg['endpoint'].rstrip('/') + suffix
            if urlsplit(url).hostname not in ('agent', 'omniduplex-node-agent', 'omniduplex-node-agent-agent-1'):
                continue
            try:
                with client.stream('GET', url, headers={'Authorization': 'Bearer ' + cfg['token']}) as response:
                    status = response.status_code
                print(key, name, 'HTTP', status, '' if status == 200 else 'WARNING: check endpoint and token')
            except httpx.HTTPError as exc:
                print('WARNING:', key, name, type(exc).__name__,
                      'check agent:8187 and CONSOLE_OMNI_NETWORK=omniduplex-node-agent_default')
"""



CONSOLE_PROJECT = "omniduplex-console"
LEGACY_RELAY = "omniduplex-console-stage-relay"
STOP_FORMAT = ('{{.ID}}\t{{.Names}}\t{{.Label "com.docker.compose.project"}}'
               '\t{{.Label "com.docker.compose.service"}}'
               '\t{{.Label "com.docker.compose.oneoff"}}')


def stop_console(run):
    """Stop the actual Console project, including optional Compose overlays.

    The exact legacy standalone relay name is also supported, but never
    take over a relay owned by a different Compose project. Keep scheduled
    backup and one-off maintenance jobs under their independent lifecycle.
    """
    selected = {}
    for selector in ("label=com.docker.compose.project=" + CONSOLE_PROJECT,
                     "name=^/" + LEGACY_RELAY + "$"):
        result = run("ps", "--no-trunc", "--filter", selector,
                     "--format", STOP_FORMAT, capture_output=True, text=True)
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if len(fields) != 5:
                raise ValueError("Unexpected Docker container listing")
            container, name, project, service, oneoff = fields
            if project != CONSOLE_PROJECT and not (
                    name == LEGACY_RELAY and not project):
                continue
            if service == "backup" or oneoff.lower() == "true":
                continue
            if not re.fullmatch(r"[0-9a-f]{64}", container):
                raise ValueError("Invalid Docker container ID")
            selected[container] = (name, service)

    if not selected:
        print("No running Console services or relays.")
        return
    # Stop the web/API/relay tier before PostgreSQL. Use full immutable
    # container IDs so a replacement with the same name is not stopped.
    for database in (False, True):
        ids = [container for container, (name, service) in selected.items()
               if (service == "db") == database]
        if ids:
            print("Stopping " + ", ".join(selected[container][0] for container in ids),
                  flush=True)
            run("stop", *ids)
    print("Console services stopped; containers and volumes retained.")


def initialize():
    template = (ROOT / ".env.console.example").read_text(encoding="utf-8")
    content = template.replace("POSTGRES_PASSWORD=", "POSTGRES_PASSWORD=" + secrets.token_hex(32), 1)
    content = content.replace("OD_ADMIN_USERNAME=", "OD_ADMIN_USERNAME=admin", 1)
    content = content.replace("OD_ADMIN_PASSWORD=", "OD_ADMIN_PASSWORD=" + secrets.token_hex(24), 1)
    try:
        fd = os.open(ENV, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit(".env.console already exists. Existing configuration unchanged.")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(content)
    print("Created private .env.console with generated local administrator credentials. Configure OD_ORIGIN and OD_OIDC_* before deployment.")


def deployment_settings():
    # Only these simple, single-line settings belong to the launcher.
    # Compose handles all other entries, including credentials and JSON.
    keys = {"CONSOLE_TAG", "CONSOLE_REGISTRY", "CONSOLE_OMNI_NETWORK",
            "CONSOLE_AURA_HOST", "CONSOLE_PROVIDER_RESOLVER_HOST", "CONSOLE_E2E_NETWORK"}
    settings = {}
    if not ENV.is_file():
        return settings
    for line in ENV.read_text(encoding="utf-8").splitlines():
        name, sep, value = line.strip().removeprefix("export ").partition("=")
        name = name.strip()
        if name not in keys:
            continue
        value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        if len(value) >= 2 and value[0] in ("'", '"') and value[-1] == value[0]:
            value = value[1:-1]
        if not sep or name in settings:
            raise SystemExit("Missing assignment or duplicate setting: " + name)
        settings[name] = value
    return settings


def enabled(settings, name):
    value = settings.get(name, "false").lower()
    if value not in ("true", "false", "1", "0"):
        raise SystemExit("Expected true/false or 1/0 for " + name)
    return value in ("true", "1")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "build", "push", "pull", "upgrade", "check", "deploy", "status", "logs", "stop", "reset-admin", "backup", "backup-list", "backup-check", "restore", "backup-start", "backup-stop", "backup-status", "backup-now", "backup-logs", "backup-build", "backup-push", "backup-pull"])
    parser.add_argument("--admin-subject", help="Initialize the first admin during deployment (OIDC sub)")
    parser.add_argument("--backup-dir", type=Path, default=ROOT / "backups" / "console")
    parser.add_argument("--file", type=Path, help="Trusted PostgreSQL custom archive for check or restore")
    parser.add_argument("--confirm", action="store_true", help="Explicitly authorize database replacement")
    args = parser.parse_args()
    backup_actions = ("backup", "backup-list", "backup-check", "restore")
    if (args.action in ("backup-check", "restore")) != (args.file is not None):
        parser.error("--file is required only for backup-check and restore")
    if args.confirm and args.action != "restore":
        parser.error("--confirm requires restore")
    if args.action == "restore" and not args.confirm:
        parser.error("restore requires --confirm")
    if args.action == "backup-list":
        database_operation(args.action, None, args.backup_dir.absolute())
        return
    if args.action not in ("deploy", "upgrade") and args.admin_subject is not None:
        parser.error("--admin-subject requires deploy or upgrade")
    if args.admin_subject is not None and not (args.admin_subject.isascii() and 0 < len(args.admin_subject) <= 255):
        parser.error("Expected the exact OIDC subject (1-255 ASCII characters)")
    if args.action == "init":
        initialize()
        return

    # Keep unrelated host database, OIDC and pipeline settings out of
    # Console Compose interpolation; TTL belongs to its own .env.console.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OD_", "CONSOLE_", "COMPOSE_"))
           and k not in ("POSTGRES_PASSWORD", "OMNI_API_RESOLVER_CACHE_TTL_S")}

    def run(*command, **kwargs):
        return subprocess.run(["docker", *command], cwd=ROOT, env=env, check=True, **kwargs)

    if args.action == "stop":
        stop_console(run)
        return
    if args.action in ("build", "push", "backup-build", "backup-push"):
        from build_env import build_settings
        settings = build_settings()
    else:
        settings = deployment_settings()
    tag = settings.get("CONSOLE_TAG", "v1")
    if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", tag):
        parser.error("Invalid CONSOLE_TAG")
    env["CONSOLE_TAG"] = tag
    default = settings.get("BUILD_REGISTRY", "testdify.njueai.cn:6000/leslie2046")
    prefix = settings.get("CONSOLE_REGISTRY", default).rstrip("/")
    if prefix and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./:_-]*", prefix):
        parser.error("Invalid registry prefix")
    env["CONSOLE_IMAGE_PREFIX"] = prefix + "/" if prefix else ""

    def image(target):
        return f"{env['CONSOLE_IMAGE_PREFIX']}omniduplex-console-{target}:{tag}"

    # Backup reuses the API image. Only explicit build actions may invoke Docker build.
    action = args.action.removeprefix("backup-")
    if action in ("build", "push", "pull"):
        targets = ("api",) if args.action.startswith("backup-") else ("api", "web")
        if action == "build":
            for target in targets:
                run("build", "-f", "Dockerfile.console", "--target", target,
                    "-t", image(target), ".")
            if args.action == "backup-build" or settings.get("PUSH") != "1":
                return
            action = "push"
        for target in targets:
            run(action, image(target))
        return
    if not ENV.is_file():
        parser.error("Missing .env.console. Run init first.")
    base = ["compose", "-p", "omniduplex-console", "--env-file", ENV.name, "-f", "docker-compose.console.yml"]
    network = settings.get("CONSOLE_OMNI_NETWORK")
    if network:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", network):
            parser.error("Invalid CONSOLE_OMNI_NETWORK")
        env["CONSOLE_OMNI_NETWORK"] = network
        base.extend(["-f", "deploy/console/omni-network.yml"])
    e2e_network = settings.get("CONSOLE_E2E_NETWORK")
    if e2e_network:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", e2e_network) or e2e_network == network:
            parser.error("Invalid or duplicate CONSOLE_E2E_NETWORK")
        env["CONSOLE_E2E_NETWORK"] = e2e_network
        base.extend(["-f", "deploy/console/e2e-network.yml"])
    if enabled(settings, "CONSOLE_AURA_HOST"):
        base.extend(["-f", "deploy/console/aura-host.yml"])
    if enabled(settings, "CONSOLE_PROVIDER_RESOLVER_HOST"):
        base.extend(["-f", "deploy/console/provider-resolver-host.yml"])

    def compose(*command, **kwargs):
        return run(*base, *command, **kwargs)

    if args.action in backup_actions:
        database_operation(args.action, compose, args.backup_dir.absolute(), args.file, args.confirm)
        return

    worker_actions = ("backup-start", "backup-stop", "backup-status", "backup-now", "backup-logs")
    if args.action in worker_actions:
        env["CONSOLE_BACKUP_UID"] = str(os.getuid())
        env["CONSOLE_BACKUP_GID"] = str(os.getgid())
        env["CONSOLE_BACKUP_DIR"] = str(private_directory(args.backup_dir.absolute()))
        base.extend(["-f", "deploy/console/backup.yml"])
        if args.action == "backup-start":
            compose("up", "-d", "--no-build", "--no-deps", "backup")
        elif args.action == "backup-stop":
            compose("stop", "backup")
        elif args.action == "backup-status":
            compose("ps", "-a", "backup")
        elif args.action == "backup-logs":
            compose("logs", "--tail", "100", "backup")
        else:
            compose("run", "--rm", "--no-deps", "-T", "backup", "once")
        return
    if args.action == "status":
        compose("ps", "-a")
    elif args.action == "logs":
        compose("logs", "--tail", "100", "-f")
    elif args.action == "reset-admin":
        compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "150", "db")
        compose("run", "--rm", "--no-deps", "-T", "api", "python", "-m", "app.local_admin", "--rotate")
    else:
        compose("config", "--quiet")
        if args.action == "check":
            print("Compose configuration valid.")
            return
        for configured_network in (network,e2e_network):
            if configured_network:
                run("network", "inspect", "--format", "{{.Name}}", configured_network)
        images = {target: image(target) for target in ("api", "web")}
        if args.action == "upgrade":
            from image_upgrade import images_changed

            for ref in images.values():
                run("pull", ref)
            if not images_changed(run, CONSOLE_PROJECT, images):
                print("No image updates for deployed containers.")
                return
        for ref in images.values():
            run("image", "inspect", "--format", "{{.Id}}", ref)
        if args.action == "upgrade":
            stop_console(run)
        compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "150", "db")
        job = ("run", "--rm", "--no-deps", "-T", "api", "python", "-m")
        compose(*job, "alembic", "upgrade", "head")
        compose(*job, "app.local_admin")
        if args.admin_subject:
            compose(*job, "app.access", "--subject=" + args.admin_subject)
        compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "150")
        compose("exec", "-T", "api", "python", "-c", PROBE)
        try:
            compose("exec", "-T", "api", "python", "-c", AGENT_PROBE, timeout=12)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            print("WARNING: Node Agent diagnostics incomplete.", file=sys.stderr)
        compose("ps")


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError as exc:
        sys.exit(f"Command or file not found: {exc.filename}")
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
