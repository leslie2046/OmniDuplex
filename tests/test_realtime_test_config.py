"""The no-argument paths use only trusted local literal configuration."""
import asyncio
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave

from scripts import realtime_test_config as config
from test_realtime_acceptance import Fixture, KEY
from test_realtime_performance import trace
from websockets.asyncio.server import serve

ROOT = Path(__file__).resolve().parents[1]
ENDPOINT = "ws://127.0.0.1:9/v1/realtime"
PERF_LOCAL = "od_sk_local-fixture"
PERF_API = "od_sk_api-fixture"


def write_env(root, text):
    path = root / ".env.test"
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def install_copy(root):
    scripts = root / "scripts"
    scripts.mkdir()
    for filename in ("realtime-acceptance.py", "realtime-performance.py", "realtime_test_config.py",
                     "realtime_acceptance_voice.py", "realtime_acceptance_tools.py",
                     "realtime_acceptance_interrupt.py", "realtime_acceptance_recovery.py",
                     "realtime_acceptance_playback.py","realtime_acceptance_aggregate.py",
                     "realtime_acceptance_judges.py","realtime_acceptance_judge_offline.py", "realtime_acceptance_cancel.py",
                     "realtime_acceptance_fixture.py","realtime_paced_tts_fixture.py",
                     "realtime_acceptance_r01.py","realtime_r01_provider_fixture.py","realtime_acceptance_faults.py"):
        shutil.copyfile(ROOT / "scripts" / filename, scripts / filename)


def clean_env(**overrides):
    return {**{key: value for key, value in os.environ.items() if key not in config.ALLOWED}, **overrides}


def wav_fixture(root):
    path = root / "fixture.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(b"\x01\x00" * 320)
    return path


def values_for_performance(endpoint=ENDPOINT):
    return f"""OD_TEST_ENDPOINT={endpoint}
OD_PERF_WAV=fixture.wav
OD_PERF_SPEECH_END_SAMPLE=320
OD_PERF_CONCURRENCY=1
OD_PERF_REPEATS=1
OD_PERF_WARMUP=0
OD_PERF_TAIL_MS=2000
OD_PERF_MAX_TURNS=2
OD_PERF_TIMEOUT=5
OD_PERF_MAX_RUN_SECONDS=20
OD_PERF_LOCAL_KEY={PERF_LOCAL}
OD_PERF_API_KEY={PERF_API}
"""


class LiteralConfig(unittest.TestCase):
    def test_literal_no_interpolation_and_process_precedence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_env(root, f"""# test
OD_TEST_ENDPOINT="{ENDPOINT}"
OD_REALTIME_TEST_API_KEY='{KEY}'
OD_TEST_REPORT_DIR="folder $(touch harmless)"
OD_ACCEPTANCE_MAX_TURNS=4
""")
            values = config.read_literal_file(path)
            self.assertEqual(values["OD_TEST_REPORT_DIR"], "folder $(touch harmless)")
            prepared = config.load_config("acceptance", root=root, environ={"OD_ACCEPTANCE_MAX_TURNS": "6"})
            self.assertIn("--max-turns=6", prepared.argv)
            self.assertIn("--dry-run", prepared.argv)
            self.assertEqual(prepared.keys["OD_REALTIME_TEST_API_KEY"], KEY)
            self.assertNotIn(KEY, repr(prepared))
            self.assertFalse((root/"harmless").exists())

    def test_missing_confirmation_and_invalid_values(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for body, reason in (
                ("OD_TEST_RUN=1", "env_test_missing_OD_TEST_ENDPOINT"),
                (f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=1", "env_test_run_requires_confirmation"),
                (f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=yes", "env_test_invalid_boolean"),
                (f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_ENDPOINT=abc", "env_test_duplicate_option"),
                ("SECRET_DO_NOT_PRINT=private", "env_test_unknown_option"),
                ("export OD_TEST_RUN=1", "env_test_invalid_assignment"),
                ('OD_TEST_ENDPOINT="unclosed', "env_test_invalid_quote"),
            ):
                write_env(root, body)
                with self.subTest(reason=reason), self.assertRaisesRegex(config.TestConfigError, reason):
                    config.load_config("acceptance", root=root, environ={})

    def test_env_credentials_override_and_target_rebinding(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                            f"OD_REALTIME_TEST_API_KEY={KEY}\n")
            override = {"OD_TEST_ENDPOINT": "wss://alt.example.invalid/v1/realtime"}
            with self.assertRaisesRegex(config.TestConfigError, "override_requires_env_confirmation"):
                config.load_config("acceptance", root=root, environ=override)
            override.update(OD_TEST_RUN="1", OD_TEST_CONFIRM_TARGET="1")
            with self.assertRaisesRegex(config.TestConfigError, "override_requires_env_key"):
                config.load_config("acceptance", root=root, environ=override)
            override["OD_REALTIME_TEST_API_KEY"] = "od_sk_override-fixture"
            prepared = config.load_config("acceptance", root=root, environ=override)
            self.assertEqual(prepared.keys["OD_REALTIME_TEST_API_KEY"], "od_sk_override-fixture")
            self.assertIn("--confirm-test-target", prepared.argv)
            self.assertNotIn("--dry-run", prepared.argv)

    def test_canonical_keys_and_selected_suite_target_rebinding(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                            f"OD_REALTIME_TEST_API_KEY={KEY}\nOD_PERF_LOCAL_KEY={PERF_LOCAL}\n"
                            f"OD_PERF_API_KEY={PERF_API}\nOD_ACCEPTANCE_SUITE=full\n"
                            "OD_PERF_WAV=fixture.wav\nOD_ACCEPTANCE_VOICE_EXPECTED_ASR=synthetic\n")
            c = config.load_config("acceptance", root=root, environ={})
            self.assertEqual(c.keys, dict(zip(config.KEYS,(KEY, PERF_LOCAL, PERF_API))))
            self.assertIn("--voice-wav="+str(root/"fixture.wav"),c.argv)
            for key in c.keys.values():
                self.assertNotIn(key,str(c.argv))
            override = {"OD_TEST_ENDPOINT":"wss://alt.example.invalid/v1/realtime", "OD_TEST_RUN":"1",
                        "OD_TEST_CONFIRM_TARGET":"1", "OD_REALTIME_TEST_API_KEY":KEY}
            with self.assertRaisesRegex(config.TestConfigError,"override_requires_env_key"):
                config.load_config("acceptance",root=root,environ=override)
            override["OD_ACCEPTANCE_SUITE"]="smoke"
            self.assertEqual(config.load_config("acceptance",root=root,environ=override).keys,
                             {"OD_REALTIME_TEST_API_KEY":KEY})
            override.update(OD_ACCEPTANCE_SUITE="protocol", OD_PERF_LOCAL_KEY=PERF_LOCAL)
            self.assertEqual(set(config.load_config("acceptance",root=root,environ=override).keys),
                             set(config.KEYS[:2]))
            override.update(OD_ACCEPTANCE_SUITE="voice", OD_PERF_API_KEY=PERF_API,
                            OD_ACCEPTANCE_VOICE_WAV="different.wav")
            c = config.load_config("acceptance",root=root,environ=override)
            self.assertEqual(set(c.keys),set(config.KEYS[1:]))
            self.assertIn("--voice-wav="+str(root/"different.wav"),c.argv)

    def test_legacy_key_migration_never_silent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            common = (f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                      f"OD_PERF_LOCAL_KEY={PERF_LOCAL}\nOD_PERF_API_KEY={PERF_API}\n"
                      "OD_ACCEPTANCE_SUITE=full\n")
            for legacy, canonical in config.LEGACY_KEYS.items():
                key = dict(zip(config.KEYS,(KEY,PERF_LOCAL,PERF_API)))[canonical]
                write_env(root, common+f"{legacy}={key}\n")
                c=config.load_config("acceptance",root=root,environ={})
                self.assertNotIn(legacy,c.keys)
                write_env(root, common+f"{legacy}=different-private-key\n")
                with self.assertRaisesRegex(config.TestConfigError,"env_test_migrate_") as caught:
                    config.load_config("acceptance",root=root,environ={})
                self.assertNotIn("different-private-key",str(caught.exception))
            # Unselected roles cannot obstruct a basic suite.
            write_env(root, common+ "OD_ACCEPTANCE_VOICE_API_KEY=different-private-key\n")
            c=config.load_config("acceptance",root=root,environ={"OD_ACCEPTANCE_SUITE":"smoke"})
            self.assertEqual(c.keys,{"OD_REALTIME_TEST_API_KEY":KEY})
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_ACCEPTANCE_SUITE=voice\n"
                            f"OD_ACCEPTANCE_VOICE_API_KEY={PERF_LOCAL}\n")
            with self.assertRaisesRegex(config.TestConfigError,"env_test_migrate_"):
                config.load_config("acceptance",root=root,environ={})

    def test_suite_key_roles_match_actual_cases(self):
        from test_realtime_acceptance import runner
        for name,cases in runner.SUITES.items():
            self.assertEqual(config.SUITE_KEYS[name],config.acceptance_key_names(cases))

    def test_playback_selected_local_only(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                            f"OD_PERF_API_KEY={PERF_API}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                            f"OD_PERF_LOCAL_KEY={PERF_LOCAL}\nOD_ACCEPTANCE_SUITE=playback\n"
                            "OD_PERF_WAV=playback.wav\nOD_ACCEPTANCE_VOICE_EXPECTED_ASR=fixture text\n")
            prepared = config.load_config("acceptance", root=root, environ={})
            self.assertEqual(prepared.keys, {"OD_PERF_LOCAL_KEY": PERF_LOCAL})
            self.assertIn("--voice-wav="+str(root/"playback.wav"), prepared.argv)
            with self.assertRaisesRegex(config.TestConfigError, "override_requires_env_key"):
                config.load_config("acceptance", root=root, environ={
                    "OD_TEST_ENDPOINT":"wss://alternate.example.invalid/v1/realtime",
                    "OD_TEST_RUN":"1", "OD_TEST_CONFIRM_TARGET":"1", "OD_PERF_API_KEY":PERF_API})

    def test_interrupt_selected_api_only_and_new_fixture_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                            f"OD_PERF_API_KEY={PERF_API}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                            f"OD_PERF_LOCAL_KEY={PERF_LOCAL}\nOD_ACCEPTANCE_SUITE=interrupt\n"
                            "OD_ACCEPTANCE_INTERRUPT_POSITIVE_WAV=positive.wav\n"
                            "OD_ACCEPTANCE_INTERRUPT_POSITIVE_EXPECTED_ASR=synthetic positive\n"
                            "OD_ACCEPTANCE_INTERRUPT_NEGATIVE_WAV=negative.wav\n"
                            "OD_ACCEPTANCE_INTERRUPT_NEGATIVE_EXPECTED_ASR=synthetic negative\n")
            prepared=config.load_config("acceptance",root=root,environ={})
            self.assertEqual(prepared.keys,{"OD_PERF_API_KEY":PERF_API})
            self.assertIn("--interrupt-positive-wav="+str(root/"positive.wav"),prepared.argv)
            self.assertIn("--interrupt-negative-wav="+str(root/"negative.wav"),prepared.argv)
            override={"OD_TEST_ENDPOINT":"wss://alt.example.invalid/v1/realtime",
                      "OD_TEST_RUN":"1","OD_TEST_CONFIRM_TARGET":"1","OD_REALTIME_TEST_API_KEY":KEY}
            with self.assertRaisesRegex(config.TestConfigError,"override_requires_env_key"):
                config.load_config("acceptance",root=root,environ=override)
            override["OD_PERF_API_KEY"]=PERF_API
            self.assertEqual(config.load_config("acceptance",root=root,environ=override).keys,
                             {"OD_PERF_API_KEY":PERF_API})

    def test_single_profile_target_rebinding_requires_only_selected_process_key(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_env(root, values_for_performance()+"OD_PERF_PROFILE=api\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
            override = {"OD_TEST_ENDPOINT":"wss://alt.example.invalid/v1/realtime", "OD_TEST_RUN":"1",
                        "OD_TEST_CONFIRM_TARGET":"1", "OD_PERF_LOCAL_KEY":PERF_LOCAL}
            with self.assertRaisesRegex(config.TestConfigError, "override_requires_env_key"):
                config.load_config("performance", root=root, environ=override)
            override["OD_PERF_API_KEY"] = PERF_API
            prepared = config.load_config("performance", root=root, environ=override)
            self.assertIn("--profile=api", prepared.argv)
            self.assertEqual(prepared.keys, {"OD_PERF_API_KEY":PERF_API})
            override["OD_PERF_PROFILE"] = "both"
            self.assertEqual(len(config.load_config("performance", root=root, environ=override).keys),2)
            override["OD_PERF_PROFILE"] = "local"
            self.assertEqual(config.load_config("performance", root=root, environ=override).keys,{"OD_PERF_LOCAL_KEY":PERF_LOCAL})
            override["OD_PERF_PROFILE"] = "invalid"
            with self.assertRaisesRegex(config.TestConfigError, "env_test_invalid_runner_option"):
                config.load_config("performance", root=root, environ=override)

    def test_performance_unique_report_root_and_required_input(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\n")
            with self.assertRaisesRegex(config.TestConfigError, "missing_OD_PERF_WAV"):
                config.load_config("performance", root=root, environ={})
            write_env(root, values_for_performance())
            a = config.load_config("performance", root=root, environ={})
            b = config.load_config("performance", root=root, environ={})
            self.assertIsNotNone(a)
            self.assertIn("--wav="+str(root/"fixture.wav"), a.argv)
            self.assertNotEqual(a.argv, b.argv)
            self.assertFalse((root/"test-results").exists())

    @unittest.skipUnless(os.name == "posix", "POSIX file permission semantics")
    def test_secret_file_permission_and_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = write_env(root, f"OD_PERF_LOCAL_KEY={KEY}")
            path.chmod(0o644)
            with self.assertRaisesRegex(config.TestConfigError, "permissions_use_chmod_600"):
                config.read_literal_file(path)
            path.rename(root/"other")
            path.symlink_to(root/"other")
            with self.assertRaisesRegex(config.TestConfigError, "symlink_not_allowed"):
                config.read_literal_file(path)

    def test_explicit_cli_ignores_file_and_bad_config_never_echoes_value(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install_copy(root)
            # Test that explicit flags don't acquire a standing dotenv authorization.
            write_env(root, f"OD_TEST_ENDPOINT={ENDPOINT}\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                            f"OD_ACCEPTANCE_MAX_TURNS={KEY}\n")
            script = root/"scripts/realtime-acceptance.py"
            result = subprocess.run([sys.executable, str(script)], cwd=root,
                                    env=clean_env(), capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(KEY, result.stdout+result.stderr)
            self.assertIn("env_test_invalid_runner_option", result.stdout)
            explicit = subprocess.run([sys.executable, str(script), "--dry-run"],
                                      cwd=root, env=clean_env(), capture_output=True, text=True)
            self.assertEqual(explicit.returncode, 0)
            report = json.loads(explicit.stdout)
            self.assertEqual(report["actual_connection_attempts"], 0)

    def test_process_only_default_mode_no_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install_copy(root)
            result = subprocess.run([sys.executable, str(root/"scripts/realtime-acceptance.py")],
                cwd=root, env=clean_env(OD_TEST_ENDPOINT=ENDPOINT), capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "PLANNED")


class NoArgumentCLI(unittest.IsolatedAsyncioTestCase):
    async def child(self, root, name, **env):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(root/"scripts"/name), cwd=str(root/"scripts"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=clean_env(**env),
        )
        out, err = await asyncio.wait_for(proc.communicate(), 25)
        return proc.returncode, out.decode(), err.decode()

    async def test_acceptance_no_args_and_configured_dry_run(self):
        fixture = Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install_copy(root)
            async with serve(fixture, "127.0.0.1", 0) as server:
                url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                # Process key wins over wrong file key, defaults never run.
                common = f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY=od_sk_wrong-fixture\n"
                write_env(root, common)
                code, out, err = await self.child(root, "realtime-acceptance.py")
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["status"], "PLANNED")
                self.assertEqual(fixture.connections, 0)
                write_env(root, common+"OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                                     "OD_ACCEPTANCE_RELEASE_WAIT=0.1\n")
                code, out, err = await self.child(root, "realtime-acceptance.py", OD_REALTIME_TEST_API_KEY=KEY)
                self.assertEqual(code, 0, (out, err))
            self.assertEqual(fixture.requests, 4)
            report = json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
            self.assertEqual(report["status"], "PASS")
            self.assertNotIn(KEY, json.dumps(report)+out+err)

    async def test_fault_suite_uses_own_key_and_zero_network_preflight(self):
        fixture=Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                common=(f"OD_TEST_ENDPOINT={url}\nOD_ACCEPTANCE_SUITE=fault\n"
                        "OD_TEST_MODE=staging\nOD_ACCEPTANCE_MAX_TURNS=auto\n"
                        "OD_ACCEPTANCE_MAX_CONNECTIONS=auto\n"
                        f"OD_REALTIME_TEST_API_KEY={KEY}\n"
                        f"OD_ACCEPTANCE_FAULT_API_KEY={KEY}\n"
                        "OD_ACCEPTANCE_R01_FIXTURE_CONFIRMED=1\n"
                        "OD_ACCEPTANCE_R01_FIXTURE_HOST=127.0.0.1\n"
                        "OD_ACCEPTANCE_R01_FIXTURE_TOKEN=od_fixture_"+"0123456789abcdef"*4+"\n")
                write_env(root,common)
                code,out,err=await self.child(root,"realtime-acceptance.py")
                plan=json.loads(out)
                self.assertEqual(code,0,err)
                self.assertEqual((plan["planned_turns"],plan["planned_connections"]),(4,2))
                write_env(root,common+"OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,2,(out,err))
                report=json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
                self.assertEqual(report["reason"],"r01_dedicated_fixture_app_key_required")
                self.assertEqual(report["actual_connection_attempts"],0)
                self.assertEqual(fixture.connections,0)
                self.assertNotIn(KEY,json.dumps(report)+out+err)

    async def test_unified_no_args_once_config_auto_plan_only(self):
        fixture=Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                write_env(root, f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                                f"OD_PERF_LOCAL_KEY={PERF_LOCAL}\nOD_PERF_API_KEY={PERF_API}\n"
                                "OD_ACCEPTANCE_SUITE=all\nOD_ACCEPTANCE_EXPECT_CAPACITY=5\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,0,err)
                report=json.loads(out)
                self.assertEqual(report["status"],"PLANNED")
                self.assertEqual((report["planned_turns"],report["max_turns"]),(33,33))
                self.assertEqual((report["planned_connections"],report["max_connections"]),(47,47))
                self.assertEqual(report["actual_connection_attempts"],0)
                self.assertEqual(fixture.connections,0)
                self.assertNotIn(KEY,out+err)
                self.assertNotIn(PERF_API,out+err)

    async def test_unified_capacity_ten_no_args_plan_no_network(self):
        fixture=Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                common=(f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                        "OD_ACCEPTANCE_SUITE=all\nOD_ACCEPTANCE_MAX_TURNS=auto\n"
                        "OD_ACCEPTANCE_MAX_CONNECTIONS=auto\n")
                for capacity,expected in ((10,57),(17,None)):
                    write_env(root,common+f"OD_ACCEPTANCE_EXPECT_CAPACITY={capacity}\n")
                    code,out,err=await self.child(root,"realtime-acceptance.py")
                    report=json.loads(out)
                    if expected is None:
                        self.assertEqual(code,2,(out,err))
                        self.assertEqual(report["reason"],"env_test_invalid_runner_option")
                    else:
                        self.assertEqual(code,0,(out,err))
                        self.assertEqual(report["status"],"PLANNED")
                        self.assertEqual((report["planned_turns"],report["max_turns"]),(33,33))
                        self.assertEqual((report["planned_connections"],report["max_connections"]),(expected,expected))
                    self.assertNotIn(KEY,out+err)
                self.assertEqual(fixture.connections,0)

    async def test_unified_no_args_actual_loopback_retains_unverified(self):
        fixture=Fixture(full_protocol=True,capacity=3)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                write_env(root, f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                                "OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                                "OD_ACCEPTANCE_SUITE=all\nOD_ACCEPTANCE_EXPECT_CAPACITY=3\n"
                                "OD_ACCEPTANCE_RELEASE_WAIT=0.1\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,2,(out,err))
                report=json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
            cases={c["id"]:c for c in report["cases"]}
            for cid in ("P01","P03","C02","R02","T01","T02","C01","C03","P02"):
                self.assertEqual(cases[cid]["status"],"PASS",cases[cid])
            for cid in ("V04","R01","J04"):
                self.assertEqual(cases[cid]["status"],"BLOCKED")
            self.assertEqual(report["status"],"BLOCKED")
            self.assertEqual([r["status"] for r in report["offline_cases"] if r["id"].startswith("J")],["BLOCKED"]*3)
            self.assertEqual(fixture.requests,10)
            self.assertEqual(fixture.audio_frames,0)
            self.assertNotIn(KEY,json.dumps(report)+out+err)

    async def test_acceptance_full_no_args_previews_then_continues_independent_blocks(self):
        fixture = Fixture(full_protocol=True)
        local_calls = []
        async def routes(ws):
            if ws.request.headers.get("Authorization") != "Bearer " + PERF_LOCAL:
                return await fixture(ws)
            cfg = json.loads(await ws.recv())["session"]
            if cfg["output_modalities"] == ["audio"]:
                local_calls.append("P04")
                self.assertEqual(cfg["audio"]["input"]["turn_detection"]["create_response"],False)
                cfg["turn_detection"]={**cfg["audio"]["input"].pop("turn_detection"),"create_response":True}
            else:
                local_calls.append("V03")
                self.assertEqual(cfg["output_modalities"],["text"])
                # Incompatible V03 fixture acknowledges the session but does
                # not confirm requested PCM format; no generation allowed.
                cfg["audio"]={}
            sid="local-voice-fixture-"+str(len(local_calls))
            for kind in ("session.created","session.updated"):
                await ws.send(json.dumps({"type":kind,"session":{**cfg,"id":sid}}))
            self.assertEqual(json.loads(await ws.recv())["type"],"session.close")
            await ws.send(json.dumps({"type":"session.closed","session_id":sid,
                                      "reason":"client_close"}))
            await ws.close(code=1000)
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(routes,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                common=(f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                        "OD_ACCEPTANCE_SUITE=full\nOD_ACCEPTANCE_MAX_TURNS=11\n"
                        "OD_ACCEPTANCE_MAX_CONNECTIONS=19\nOD_ACCEPTANCE_RELEASE_WAIT=0.1\n"
                        f"OD_PERF_LOCAL_KEY={PERF_LOCAL}\n")
                write_env(root,common)
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,0,err)
                planned=json.loads(out)
                self.assertEqual(planned["planned_turns"],11)
                self.assertEqual(planned["planned_connections"],19)
                self.assertEqual(fixture.connections,0)
                self.assertEqual(local_calls,[])
                write_env(root,common+"OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,2,(out,err))
                report=json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
            rows={c["id"]:c for c in report["cases"]}
            self.assertEqual(report["status"],"BLOCKED")
            self.assertEqual(report["reason"],"independent_cases_blocked")
            self.assertEqual(rows["P04"]["reason"],"vad_unconfirmed")
            self.assertEqual(rows["P04"]["attempts"]["input_turns"],0)
            self.assertEqual(rows["V01"]["reason"],"voice_fixture_required")
            self.assertEqual(rows["F01"]["reason"],"tool_permission_unconfirmed")
            self.assertEqual(rows["T01"]["status"],"PASS")
            self.assertEqual(rows["C01"]["status"],"PASS")
            self.assertEqual(rows["P02"]["status"],"PASS")
            self.assertEqual(fixture.requests,4)
            self.assertEqual(local_calls,["P04","V03"])
            self.assertNotIn(PERF_LOCAL,json.dumps(report)+out+err)
            self.assertEqual(fixture.audio_frames,0)
            self.assertNotIn(KEY,json.dumps(report)+out+err)

    async def test_conflicting_legacy_key_never_connects(self):
        fixture=Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                write_env(root, f"OD_TEST_ENDPOINT={url}\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                                f"OD_REALTIME_TEST_API_KEY={KEY}\nOD_ACCEPTANCE_TOOL_API_KEY={PERF_API}\n"
                                "OD_ACCEPTANCE_SUITE=tools\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,2,(out,err))
                self.assertIn("env_test_migrate_OD_ACCEPTANCE_TOOL_API_KEY",out)
                self.assertEqual(fixture.connections,0)
                self.assertNotIn(KEY,out+err)
                self.assertNotIn(PERF_API,out+err)

    async def test_playback_no_args_missing_fixture_zero_network(self):
        fixture=Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                common=(f"OD_TEST_ENDPOINT={url}\nOD_PERF_LOCAL_KEY={PERF_LOCAL}\n"
                        "OD_ACCEPTANCE_SUITE=playback\nOD_ACCEPTANCE_MAX_TURNS=2\n"
                        "OD_ACCEPTANCE_MAX_CONNECTIONS=1\n")
                write_env(root,common)
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,0,err)
                planned=json.loads(out)
                self.assertEqual((planned["planned_turns"],planned["planned_connections"]),(2,1))
                self.assertEqual(planned["planned_audio_input_seconds_upper_bound"],27)
                write_env(root,common+"OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,2,(out,err))
                report=json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
                self.assertEqual(report["reason"],"voice_fixture_required")
                self.assertEqual(report["actual_connection_attempts"],0)
                self.assertEqual(fixture.connections,0)
                self.assertNotIn(PERF_LOCAL,json.dumps(report)+out+err)

    async def test_interrupt_no_args_missing_fixture_zero_network(self):
        fixture=Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            install_copy(root)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                common=(f"OD_TEST_ENDPOINT={url}\nOD_PERF_API_KEY={PERF_API}\n"
                        "OD_ACCEPTANCE_SUITE=interrupt\nOD_ACCEPTANCE_MAX_TURNS=4\n"
                        "OD_ACCEPTANCE_MAX_CONNECTIONS=2\n")
                write_env(root,common)
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,0,err)
                planned=json.loads(out)
                self.assertEqual((planned["planned_turns"],planned["planned_connections"]),(4,2))
                write_env(root,common+"OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
                code,out,err=await self.child(root,"realtime-acceptance.py")
                self.assertEqual(code,2,(out,err))
                report=json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
                self.assertEqual(report["reason"],"interrupt_fixtures_required")
                self.assertEqual(report["actual_connection_attempts"],0)
                self.assertEqual(fixture.connections,0)
                self.assertNotIn(PERF_API,json.dumps(report)+out+err)

    async def test_acceptance_no_args_budget_failure_safe_report(self):
        fixture = Fixture()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install_copy(root)
            async with serve(fixture, "127.0.0.1", 0) as server:
                url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                write_env(root, f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                                "OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n"
                                "OD_ACCEPTANCE_PARALLEL=4\nOD_ACCEPTANCE_MAX_TURNS=4\n"
                                "OD_ACCEPTANCE_MAX_CONNECTIONS=9\n")
                code, out, err = await self.child(root, "realtime-acceptance.py")
                self.assertEqual(code, 2, (out, err))
                screen = json.loads(out)
                report = json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
                self.assertEqual(report["reason"], "plan_over_budget")
                self.assertEqual(report["over_budget"], ["max_turns", "max_connections"])
                self.assertEqual(report["planned_turns"], 6)
                self.assertEqual(report["planned_connections"], 10)
                self.assertEqual(report["max_turns"], 4)
                self.assertEqual(report["max_connections"], 9)
                self.assertEqual({k: v for k, v in screen.items() if k != "report"}, report)
                for name in ("actual_turn_send_attempts", "actual_response_create_attempts",
                             "actual_connection_attempts"):
                    self.assertEqual(report[name], 0)
                self.assertEqual(report["cases"], [])
                self.assertNotIn(KEY, out+err+json.dumps(report))
                self.assertNotIn(url, out+err+json.dumps(report))
            self.assertEqual(fixture.connections, 0)
            self.assertEqual(fixture.requests, 0)

    async def test_performance_no_args_and_report(self):
        calls = 0
        keys_seen = []
        async def handler(ws):
            nonlocal calls
            calls += 1
            key = ws.request.headers.get("Authorization")
            keys_seen.append(key)
            self.assertIn(key, ("Bearer "+PERF_LOCAL, "Bearer "+PERF_API))
            profile = "local" if key == "Bearer "+PERF_LOCAL else "api"
            session = "fixture-session-"+profile
            first = json.loads(await ws.recv())["session"]
            self.assertIn("protocol=od-v2&diagnostics=performance", ws.request.path)
            self.assertEqual(first["output_modalities"], ["audio"])
            self.assertNotIn("turn_detection", first)
            self.assertNotIn("turn_detection", first["audio"]["input"])
            first["turn_detection"]={"type":"server_vad","create_response":True,
                                      "silence_duration_ms":500,"threshold":.5,"prefix_padding_ms":300}
            for kind in ("session.created", "session.updated"):
                await ws.send(json.dumps({"type": kind, "session": {"id": session, **first}}))
            replied = False
            async for raw in ws:
                event = json.loads(raw)
                if event["type"] == "session.close":
                    await ws.send(json.dumps({"type":"session.closed","session_id":session,"reason":"client_close"}))
                    break
                if event["type"] == "playback.ack":
                    continue
                self.assertEqual(event["type"], "input_audio_buffer.append")
                if not replied:
                    replied = True
                    inp, rid = "fixture-input-"+profile, "fixture-response-"+profile
                    await asyncio.sleep(.02)
                    for row in (
                        {"type": "input_audio_buffer.speech_stopped", "item_id": inp},
                        {"type": "conversation.item.input_audio_transcription.completed", "item_id": inp, "transcript": "private"},
                        {"type": "response.created", "response": {"id": rid, "output_modalities": ["audio"]}},
                        {"type": "response.output_audio.delta", "response_id": rid, "sample_rate_hz": 24000,
                         "delta": base64.b64encode(b"\x01\0"*100).decode()},
                        {"type": "response.done", "response": {"id": rid, "status": "completed"}},
                        {"type": "console.performance.response", "trace": trace(profile, rid, inp, session)},
                    ):
                        await ws.send(json.dumps(row))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            install_copy(root)
            wav_fixture(root)
            async with serve(handler, "127.0.0.1", 0) as server:
                url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                common = values_for_performance(url)
                write_env(root, common)
                code, out, err = await self.child(root, "realtime-performance.py")
                self.assertEqual(code, 0, err)
                self.assertEqual(json.loads(out)["mode"], "dry_run")
                self.assertEqual(calls, 0)
                write_env(root, common+"OD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
                code, out, err = await self.child(root, "realtime-performance.py")
                self.assertEqual(code, 0, (out, err))
                # Existing defaults still performed the two independent groups.
                self.assertEqual(calls,2)
                selected = {"OD_PERF_PROFILE":"api", "OD_PERF_CONCURRENCY":"5", "OD_PERF_MAX_TURNS":"5",
                            "OD_PERF_LOCAL_KEY":"", "OD_PERF_API_KEY":PERF_API}
                code, out, err = await self.child(root,"realtime-performance.py",**selected,
                                                   OD_TEST_RUN="0",OD_TEST_CONFIRM_TARGET="0")
                self.assertEqual(code,0,err)
                plan=json.loads(out)["plan"]
                self.assertEqual((plan["profiles"],plan["groups"],plan["planned_connections"],plan["planned_turns"]),(["api"],1,5,5))
                self.assertEqual(calls,2)
                code,out,err=await self.child(root,"realtime-performance.py",**{**selected,"OD_PERF_API_KEY":""})
                self.assertEqual(code,2,(out,err))
                self.assertEqual(calls,2)
                code,out,err=await self.child(root,"realtime-performance.py",**selected)
                self.assertEqual(code,0,(out,err))
            self.assertEqual(calls,7)
            self.assertEqual(keys_seen[2:],["Bearer "+PERF_API]*5)
            reports=[json.loads(p.read_text()) for p in (root/"test-results/performance").glob("run-*/report.json")]
            api_report=next(r for r in reports if r["plan"]["profiles"]==["api"])
            self.assertEqual(len(api_report["rows"]),5)
            self.assertTrue(all(r["profile"]=="api" and r["admitted_concurrency"]==5 for r in api_report["rows"]))
            self.assertEqual(api_report["status"],"complete")
            self.assertTrue(all(r["vad_readback"]=="confirmed" and r["vad_effective"]["type"]=="server_vad"
                                for r in api_report["rows"]))
            report = next((root/"test-results/performance").glob("run-*/report.json"))
            self.assertEqual(json.loads(report.read_text())["status"], "complete")
            self.assertEqual({p.name for p in report.parent.iterdir()},
                             {"report.json", "turns.csv", "stages.csv", "summary.csv", "analysis.csv", "milestones.csv"})
            for key in (PERF_LOCAL, PERF_API):
                self.assertNotIn(key, report.read_text()+out+err)


if __name__ == "__main__":
    unittest.main()
