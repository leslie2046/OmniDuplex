"""Private Stage observations are bounded and never infer hidden output."""
import base64
import hashlib
import hmac
import json
import unittest

from omniduplex_native.stage_io import (Capture, DOMAIN, ENABLED, FIELD,
                                        fields, messages_fields, proof_update, request_ref)
from omniduplex_native.prompt import native_prompt

class StageIOTests(unittest.TestCase):
    def token(self, expiry=160):
        payload = {"exp": expiry, "nonce": "a" * 32}
        encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        secret = "fixture-secret" * 3
        digest = hmac.new(secret.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()
        return "odr1_" + encoded + "." + digest, secret

    def test_authorization(self):
        token, secret = self.token()
        extra = {FIELD: token}
        cfg = proof_update(extra, {}, secret, clock=lambda: 100)
        self.assertTrue(cfg[ENABLED])
        self.assertNotIn(FIELD, extra)
        self.assertEqual(proof_update({}, {}, secret), {})
        self.assertEqual(proof_update({FIELD: token}, cfg, secret, clock=lambda: 170), {})
        for invalid, key in ((token, "wrong"), (token + "a", secret),
                             (self.token(99)[0], secret)):
            with self.assertRaises(ValueError):
                proof_update({FIELD: invalid}, {}, key, clock=lambda: 100)

    def test_actual_messages_and_redaction(self):
        rows = messages_fields([
            {"role": "system", "content": "system prompt"},
            {"role": "user", "content": "earlier"},
            {"role": "assistant", "content": "<think>private reasoning</think>hello"},
            {"role": "user", "content": "actual user question"},
            {"role": "assistant", "tool_calls": [{"arguments": "SECRET"}]},
            {"role": "tool", "content": "SENSITIVE result"},
        ])
        data = {r["label"]: r["value"] for r in rows}
        self.assertEqual(data["输入"], "actual user question")
        self.assertEqual(data["系统提示词"], "system prompt")
        self.assertIn("earlier", data["上下文"])
        self.assertNotIn("private reasoning", data["上下文"])
        self.assertNotIn("SECRET", data["上下文"])
        self.assertNotIn("SENSITIVE result", data["上下文"])
        hidden = fields(("输入", "od_sk_fixture0123456789 https://example.test/?token=fixture"))
        self.assertNotIn("fixture0123456789", hidden[0]["value"])
        self.assertNotIn("token=fixture", hidden[0]["value"])

    def test_capture_stage_fencing_and_bounds(self):
        c = Capture()
        c.input(0, fields(("输入", "[音频]")))
        c.output(0, fields(("输出", "你好")), finished=True)
        c.input(2, fields(("输入", "actual question")))
        c.input(3, fields(("输入", "你好")))
        c.input(3, fields(("输入", "世界")), append=True)
        c.output(3, fields(("输出", "[音频]")), finished=True)
        data = c.flush("req-1")
        self.assertEqual([r["stage_id"] for r in data], ["0", "3"])
        self.assertEqual(data[1]["fields"][0]["value"], "你好世界")
        self.assertTrue(all(r["request_ref"] == request_ref("req-1") for r in data))
        self.assertEqual(c.flush("req-1"), [])
        terminal = c.flush("req-1", terminal=True)
        self.assertEqual(terminal[0]["stage_id"], "2")
        self.assertEqual(terminal[0]["status"], "partial")
        self.assertEqual(Capture().flush("req-2", terminal=True), [])
        bounded = fields(("输入", "测试" * 10000))
        self.assertTrue(bounded[0]["truncated"])
        self.assertLessEqual(len(bounded[0]["value"].encode()), 12288)

    def test_render_capture_matches_post_budget(self):
        class Tokenizer:
            def apply_chat_template(self, messages, **kwargs):
                return json.dumps(messages, ensure_ascii=False)
            def encode(self, text, **kwargs):
                return list(text)
        capture = []
        rendered = native_prompt(Tokenizer(), "system", [
            {"role": "user", "content": "discarded" * 100},
            {"role": "assistant", "content": "old reply"},
            {"role": "user", "content": "last question"},
        ], [], budget=160, capture=capture)
        self.assertNotIn("discarded", rendered)
        self.assertEqual({row["label"]: row["value"] for row in capture},
                         {"输入": "last question", "系统提示词": "system", "上下文": ""})
