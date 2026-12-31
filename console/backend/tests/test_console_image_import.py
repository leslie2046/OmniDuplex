"""Smoke-test the API image's actual minimal Native COPY manifest, not the checkout."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]


def test_console_api_import_with_only_packaged_plugins(tmp_path):
    # Mirror the image's allowlisted COPY rather than expecting a specific
    # module list. A new transitive import must fail here if its file is absent.
    dockerfile = (ROOT / "Dockerfile.console").read_text().replace("\\\n", " ")
    copies = [shlex.split(line) for line in dockerfile.splitlines()
              if line.startswith("COPY plugins/omniduplex_native/")]
    assert len(copies) == 1
    _, *sources, destination = copies[0]
    assert destination == "/opt/omniduplex/plugins/omniduplex_native/"
    # Dockerfile-specific context denies everything by default. Ensure
    # each explicitly copied Native source is also explicitly included.
    context = (ROOT / "Dockerfile.console.dockerignore").read_text().splitlines()
    assert context[0] == "**"
    assert "!console/backend/app/providers/*/tts/*.yaml" in context
    for source in sources:
        assert f"!{source}" in context, f"Missing Docker build-context inclusion: {source}"
    site = tmp_path / "opt" / "omniduplex" / "plugins"
    package = site / "omniduplex_native"
    package.mkdir(parents=True)
    for source in sources:
        path = ROOT / source
        assert path.is_file() and path.parent == ROOT / "plugins" / "omniduplex_native"
        shutil.copyfile(path, package / path.name)
    service = tmp_path / "srv" / "console"
    shutil.copytree(ROOT / "console" / "backend" / "app", service / "app",
                    ignore=shutil.ignore_patterns("__pycache__"))
    # The subprocess has a temporary filesystem layout, not the image's
    # absolute /srv/console. Expose the same staged YAML at the Native lookup path.
    (package / "model_declarations").symlink_to(service / "app" / "providers", target_is_directory=True)
    env = dict(os.environ, PYTHONPATH=str(site), OMNI_OTEL_ENABLED="0",
               PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONHOME", None)
    cmd = """
from pathlib import Path
from app.main import create_app
from app.model_schema import catalog
from omniduplex_native import api_tts, api_tts_profile, provider_observation, otel_logs
assert callable(create_app)
assert api_tts.ADAPTERS and api_tts_profile.provider_catalog()
assert "qwen-audio-4-tts" in api_tts_profile.preset_tts_models("qwen")
# This is the actual lazy loader invoked by GET /api/me/apps/model-schema.
models = catalog()
assert "qwen-audio-4-asr-streaming" in models.asr_providers["qwen"]
from omniduplex_native import llm_thinking_profiles
assert models.providers["deepseek"]["deepseek-flash"].llm_thinking_parameters
assert llm_thinking_profiles.validate_overrides(
    llm_thinking_profiles.profile_for("deepseek", "deepseek-flash"), {"enable_thinking": False}
) == {"enable_thinking": False}
assert not otel_logs.enabled()
import os
package = Path(os.environ['PYTHONPATH']) / 'omniduplex_native'
for module in (api_tts, api_tts_profile, provider_observation, otel_logs, llm_thinking_profiles):
    assert Path(module.__file__).parent == package
"""
    run = subprocess.run([sys.executable, "-s", "-c", cmd], cwd=service,
                         env=env, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
