"""V04 fixture preflight and proof through the actual vLLM WS adapter."""

import asyncio
import base64
import json
from pathlib import Path
import socket
import struct
import sys
import unittest
from unittest.mock import patch

from omniduplex_native.api_tts import VllmTTS, settings_from_config

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from realtime_acceptance_fixture import (
    DEFAULT_FIXTURE_PORT, FixtureProof, LABELS, preflight,
)
from realtime_paced_tts_fixture import STAGING_MODEL

# All credentials are synthetic test placeholders, not real App/provider keys.
TOKEN = "od_fixture_" + "a" * 64
APP_KEY = "od_sk_fixture_only"
BASE_KEYS = ("od_sk_base", "od_sk_local", "od_sk_api")


class Blocked(ValueError):
    pass


def require(condition, code, *, blocked=False):
    if not condition:
        if blocked:
            raise Blocked(code)
        raise AssertionError(code)


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def config(**updates):
    kwargs = {"mode": "staging", "confirmed": True, "api_key": APP_KEY,
              "reserved_keys": BASE_KEYS, "token": TOKEN, "port": free_port(),
              "require": require}
    return preflight(**{**kwargs, **updates})


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(.01)


def pcm_event(raw):
    return {"type": "response.output_audio.delta", "delta": base64.b64encode(raw).decode()}


def downconvert(raw):
    # Model the conservative allowed one-LSB float32 -> int16 round trip.
    values = (value - (1 if value > 0 else -1) for value, in struct.iter_unpack("<h", raw))
    return struct.pack("<" + "h" * (len(raw) // 2), *values)


def adapter(proof):
    env = {"OMNI_TTS_API_PROVIDER": "vllm", "OMNI_TTS_API_MODEL": STAGING_MODEL,
           "OMNI_TTS_API_VOICE": "vivian", "OMNI_TTS_API_BASE_URL": proof.fixture.base_url,
           "OMNI_TTS_API_KEY": TOKEN}
    profile, voice, language, instruct, *_ = settings_from_config(env)
    return VllmTTS(profile, voice, language, instruct, {}, env=env)


class PreflightTest(unittest.TestCase):
    def test_private_and_explicit_dedicated_staging_configuration(self):
        good = config(port=str(DEFAULT_FIXTURE_PORT))
        self.assertEqual(good.port, DEFAULT_FIXTURE_PORT)
        self.assertNotIn(TOKEN, repr(good))
        self.assertNotIn(APP_KEY, repr(good))
        for changes in ({"mode": "production"}, {"confirmed": "0"}, {"api_key": BASE_KEYS[2]},
                        {"api_key": ""}, {"token": "real-provider-key"}, {"port": 0},
                        {"port": 443}, {"port": "65536"}, {"port": True}):
            with self.subTest(changes=list(changes)), self.assertRaises(Blocked):
                config(**changes)


class ProofTest(unittest.IsolatedAsyncioTestCase):
    async def test_actual_adapter_three_unique_streams_split_pcm_and_quantization(self):
        with patch("realtime_acceptance_fixture.STAGING_DURATION_MS", 80):
            proof = FixtureProof(config(), require)
            async with proof:
                for index, label in enumerate(LABELS):
                    tts = adapter(proof)
                    captured = 0
                    try:
                        await tts.start()
                        await tts.append_text("synthetic fixture test")
                        await tts.finish()
                        stream = tts.receive_audio()
                        try:
                            async with asyncio.timeout(2):
                                first = await anext(stream)
                                # Match small packets then gate only after 64 samples.
                                proof.observe(label, pcm_event(first[:8]))
                                self.assertFalse(proof.proven(label))
                                proof.observe(label, pcm_event(downconvert(first[8:])))
                                self.assertTrue(proof.proven(label))
                                captured += len(first)
                                if index:
                                    async for frame in stream:
                                        proof.observe(label, pcm_event(frame))
                                        captured += len(frame)
                        finally:
                            await stream.aclose()
                            await tts.cancel()
                        proof.finish(label, "cancelled" if not index else "completed", captured)
                        await until(lambda: proof.fixture.active_connections == 0)
                    finally:
                        await tts.cancel()
                with self.assertRaisesRegex(Blocked, "v04_fixture_pcm_budget_or_terminal"):
                    proof.observe("negative_old", pcm_event(first))
            proof.assert_complete()
            summary = proof.summary()
            self.assertTrue(summary["closed"])
            self.assertFalse(summary["expired"])
            self.assertEqual(summary["accepted_utterances"], 3)
            self.assertEqual(summary["completed_utterances"], 2)
            self.assertEqual(summary["cancelled_utterances"], 1)
            self.assertEqual(summary["active_connections"], 0)
            self.assertEqual(summary["pcm_proof"]["positive_old"]["matched_pcm_bytes"], 960)
            self.assertEqual(summary["pcm_proof"]["positive_new"]["matched_pcm_bytes"], 3840)
            self.assertEqual(summary["pcm_proof"]["negative_old"]["matched_pcm_bytes"], 3840)
            self.assertEqual(len({record.proof_frame for record in proof.fixture.utterances}), 3)
            self.assertNotIn(TOKEN, json.dumps(summary))
            self.assertNotIn(APP_KEY, json.dumps(summary))

    async def test_no_local_route_or_foreign_pcm_fails_before_input(self):
        with patch("realtime_acceptance_fixture.STAGING_DURATION_MS", 80):
            proof = FixtureProof(config(), require)
            async with proof:
                with self.assertRaisesRegex(Blocked, "v04_fixture_utterance_unobserved"):
                    proof.observe("positive_old", pcm_event(bytes(960)))
                self.assertFalse(proof.proven("positive_old"))
                tts = adapter(proof)
                try:
                    await tts.start()
                    await tts.append_text("synthetic fixture test")
                    await tts.finish()
                    stream = tts.receive_audio()
                    try:
                        async with asyncio.timeout(2):
                            first = await anext(stream)
                        corrupt = struct.pack("<h", 30000) + first[2:]
                        with self.assertRaisesRegex(Blocked, "v04_fixture_pcm_mismatch"):
                            proof.observe("positive_old", pcm_event(corrupt))
                        self.assertFalse(proof.proven("positive_old"))
                    finally:
                        await stream.aclose()
                finally:
                    await tts.cancel()
            with self.assertRaisesRegex(Blocked, "v04_fixture_evidence_incomplete"):
                proof.assert_complete()

    async def test_port_collision_blocks_preflight_and_expiry_closes(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
            proof = FixtureProof(config(port=sock.getsockname()[1]), require)
            with self.assertRaisesRegex(Blocked, "v04_fixture_bind_failed"):
                async with proof:
                    self.fail("Must not enter fixture on an occupied port")
            self.assertEqual(proof.summary()["authorized_connections"], 0)
        proof = FixtureProof(config(), require, ttl=.05)
        async with proof:
            await until(lambda: proof.expired)
        self.assertTrue(proof.closed and proof.expired)
        with self.assertRaisesRegex(Blocked, "v04_fixture_evidence_incomplete"):
            proof.assert_complete()
