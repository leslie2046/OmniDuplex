import base64
import hashlib
import hmac
import json
import os
import time
import unittest
from unittest.mock import patch

from omniduplex_native.api_routes import ROUTE_FIELD, ROUTE_INFO, SECRET_ENV, route_for_update, verify, LLM_THINKING_CLAIM, LLM_THINKING_INFO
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

    def test_thinking_claim_is_signed_immutable_and_not_route_descriptor(self):
        params = {"enable_thinking": False}
        token = sign({**A, LLM_THINKING_CLAIM: params})
        with self.assertRaises(ValueError):
            verify(token, KEY)
        current = route_for_update({ROUTE_FIELD: token}, {}, KEY)
        self.assertEqual(json.loads(current[ROUTE_INFO]), A)
        self.assertEqual(json.loads(current[LLM_THINKING_INFO]), params)
        for change in ({"enable_thinking": True}, {}, {"enable_thinking": 1}, {"api_key": "bad"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                route_for_update({ROUTE_FIELD: sign({**A, LLM_THINKING_CLAIM: change})}, current, KEY)
        with self.assertRaises(ValueError):
            route_for_update({ROUTE_FIELD: sign(A)}, current, KEY)
        info = {"instructions":"system", "cascade_prompt_budget":8192, "cascade_tools":[], **current}
        data = json.loads(api_prompt(info, [{"role":"user","content":"hello"}])["additional_information"][REQUEST_KEY])
        self.assertEqual(data[LLM_THINKING_CLAIM], params)
        self.assertEqual(data["route"], A)
        self.assertNotIn(LLM_THINKING_CLAIM, json.dumps(data["messages"]))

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
