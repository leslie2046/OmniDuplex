import base64
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import patch

from omniduplex_native.api_routes import (ROUTE_FIELD, ROUTE_INFO, SECRET_ENV, CATALOG_ENV,
    catalog_from_env, route_for_update, verify)
from omniduplex_native.api_profile import api_prompt, REQUEST_KEY

KEY = "test-only-route-signing-key-at-least-32-bytes"
A = {"route":"a","connection_ref":"one","model_id":"qwen-a"}
B = {"route":"b","connection_ref":"two","model_id":"qwen-b"}


def sign(route, expires=None):
    data = {**route,"exp":int(time.time())+60 if expires is None else expires,"nonce":"0"*32}
    encoded = base64.urlsafe_b64encode(json.dumps(data,separators=(",",":")).encode()).decode().rstrip("=")
    sig = hmac.new(KEY.encode(),b"omniduplex-api-route-v1\0"+encoded.encode(),hashlib.sha256).hexdigest()
    return "odr1_"+encoded+"."+sig


class ApiRouteTests(unittest.TestCase):
    def test_proof_and_immutable_hot_update(self):
        token = sign(A)
        self.assertEqual(verify(token,KEY),A)
        self.assertRaises(ValueError,verify,token,"wrong")
        self.assertRaises(ValueError,verify,token[:-1]+("0" if token[-1]!="0" else "1"),KEY)
        self.assertRaises(ValueError,verify,sign(A,int(time.time())-1),KEY)
        self.assertRaises(ValueError,verify,sign(A,int(time.time())+1000),KEY)
        self.assertRaises(ValueError,verify,token,"")
        current = route_for_update({ROUTE_FIELD:token},{},KEY)
        self.assertEqual(json.loads(current[ROUTE_INFO]),A)
        self.assertNotIn(token,repr(current))
        self.assertEqual(route_for_update({},current,KEY),{})
        self.assertEqual(route_for_update({ROUTE_FIELD:token},current,KEY),{})
        self.assertRaises(ValueError,route_for_update,{ROUTE_FIELD:sign(B)},current,KEY)

    def test_prompt_keeps_route_in_tool_continuation_not_messages(self):
        info = {"instructions":"system","cascade_prompt_budget":8192,"cascade_tools":[],
                ROUTE_INFO:json.dumps(A)}
        history = [{"role":"user","content":"weather"}]
        exchanges = [[{"call_id":"call","name":"weather","arguments":"{}","output":"sunny"}]]
        with patch.dict(os.environ,{SECRET_ENV:KEY}):
            for batch in ([],exchanges):
                data = json.loads(api_prompt(info,history,batch)["additional_information"][REQUEST_KEY])
                self.assertEqual(data["route"],A)
                self.assertNotIn("connection_ref",json.dumps(data["messages"]))
            with self.assertRaisesRegex(ValueError,"authorization required"):
                api_prompt({k:v for k,v in info.items() if k!=ROUTE_INFO},history)

    def test_named_provider_route_selects_official_endpoint(self):
        raw = json.dumps({"a":{"connection_ref":"one","model":"qwen-a","provider":"qwen",
                                "api_key":"private-key","enable_thinking":False}})
        with patch.dict(os.environ, {CATALOG_ENV: raw}):
            config = catalog_from_env({}).select(A)
            self.assertEqual(config.provider, "qwen")
            self.assertEqual(config.endpoint, "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions")
            self.assertFalse(config.enable_thinking)
        with patch.dict(os.environ, {CATALOG_ENV: raw.replace("false", '"false"')}):
            with self.assertRaisesRegex(ValueError, "Invalid API worker route catalog"):
                catalog_from_env({})

    def test_catalog_secret_and_mismatch(self):
        raw = json.dumps({"a":{"connection_ref":"one","model":"qwen-a","base_url":"http://router/v1","api_key":"private-key"}})
        with patch.dict(os.environ,{CATALOG_ENV:raw}):
            catalog = catalog_from_env({"timeout":2})
            self.assertEqual(catalog.select(A).api_key,"private-key")
            self.assertNotIn("private-key",repr(catalog))
            for route in (None,B,{**A,"model_id":"different"}):
                with self.assertRaisesRegex(RuntimeError,"unavailable or mismatched"):
                    catalog.select(route)
        with patch.dict(os.environ,{CATALOG_ENV:'{"a":{"connection_ref":"one","model":"x","base_url":"http://user:private@router"}}'}):
            with self.assertRaisesRegex(ValueError,"Invalid API worker route catalog"):
                catalog_from_env({})
