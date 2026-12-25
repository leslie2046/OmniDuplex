import subprocess
import json
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from wait_head_http import HEALTH_CODE, STAGE_CODE, stage_state, wait_head, wait_stage_readiness

HEAD="a"*64
GEN=HEAD+" 2026-12-25T00:00:00Z true"


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.now=0
        self.probes=[]
        self.calls=[]
        self.codes=[0]
        self.generation=GEN
        self.current=HEAD
        self.change_after_probe=None
        self.change_identity_after_probe=False

    def clock(self): return self.now
    def sleep(self, seconds): self.now+=seconds

    def runner(self, args, *, timeout, **kwargs):
        self.calls.append(args)
        self.assertGreater(timeout,0)
        self.assertLessEqual(timeout,5)
        if args[1]=="ps":
            self.assertIn("label=com.docker.compose.project=instance-a",args)
            self.assertIn("label=com.docker.compose.service=head",args)
            return subprocess.CompletedProcess(args,0,self.current+"\n","")
        if args[1]=="inspect":
            self.assertEqual(args[-1],HEAD)
            return subprocess.CompletedProcess(args,0,self.generation+"\n","")
        self.assertEqual(args[1:5],["exec",HEAD,"python","-c"])
        self.assertIn('"/health"',args[-1])
        self.assertNotIn("stage-readiness",args[-1])
        code=self.codes[min(len(self.probes),len(self.codes)-1)]
        self.probes.append(code)
        if self.change_after_probe:
            self.generation=self.change_after_probe
        if self.change_identity_after_probe:
            self.current="b"*64
        return subprocess.CompletedProcess(args,code,"","")

    def wait(self, wait_seconds=8):
        wait_head("instance-a",GEN,runner=self.runner,clock=self.clock,
                  sleep=self.sleep,wait_seconds=wait_seconds)

    def test_refused_then_ready(self):
        self.codes=[75,75,0]
        self.wait()
        self.assertEqual(self.probes,[75,75,0])
        self.assertEqual(self.now,4)

    def test_permanently_refused_is_bounded(self):
        self.codes=[75]
        with self.assertRaisesRegex(ValueError,"deadline exceeded"):
            self.wait(5)
        self.assertEqual(self.probes,[75,75,75])
        self.assertEqual(self.now,5)

    def test_generation_changed_even_after_success(self):
        self.change_after_probe=HEAD+" 2026-12-25T00:01:00Z true"
        with self.assertRaisesRegex(ValueError,"generation changed"):
            self.wait()
        self.assertEqual(self.probes,[0])

    def test_replaced_even_after_success(self):
        self.change_identity_after_probe=True
        with self.assertRaisesRegex(ValueError,"generation changed"):
            self.wait()
        self.assertEqual(self.probes,[0])

    def test_stopped_or_ambiguous_no_http(self):
        for current in ("",HEAD+"\n"+"b"*64):
            self.current=current
            with self.assertRaisesRegex(ValueError,"generation changed"):
                self.wait()
        self.assertEqual(self.probes,[])

    def test_nontransient_no_retry(self):
        self.codes=[1]
        with self.assertRaisesRegex(ValueError,"non-transient"):
            self.wait()
        self.assertEqual(self.probes,[1])
        self.assertEqual(self.now,0)

    def test_http_probe_codes(self):
        # Execute the actual remote snippet with a simulated socket.
        import http.client
        class Fake:
            status=200
            error=None
            def __init__(self,*a,**k): pass
            def request(self,method,path):
                self.assert_request=(method,path)
                if self.error: raise self.error
            def getresponse(self): return self
            def close(self): pass
        for status,error,expected in ((200,None,0),(503,None,75),(404,None,1),
                                      (200,ConnectionRefusedError(),75),(200,TimeoutError(),75)):
            with self.subTest(status=status,error=error):
                Fake.status,Fake.error=status,error
                with patch.dict("os.environ",{"OMNI_PORT":"8090"}),patch.object(http.client,"HTTPConnection",Fake):
                    with self.assertRaises(SystemExit) as caught:
                        exec(HEALTH_CODE,{})
                self.assertEqual(caught.exception.code,expected)

class StageWaitTests(unittest.TestCase):
    def setUp(self):
        self.now=0
        self.current=HEAD
        self.generation=GEN
        self.results=[]
        self.probes=0
        self.messages=[]
        self.replace_after_probe=False
        self.expected=6

    def snapshot(self, *, blocked=None, size=6, warmup=False, age=0):
        return {"version":1, "sampled_at":1000-age, "warmup_pending":warmup,
                "stages":[{"stage_id":i,"mode":"local" if i==5 else "coordinator",
                           "attached":1,"routable":0 if i==blocked else 1}
                          for i in range(size)]}

    def runner(self,args,*,timeout,**kwargs):
        self.assertGreater(timeout,0)
        self.assertLessEqual(timeout,5)
        if args[1]=="ps":
            self.assertIn("label=com.docker.compose.project=instance-a",args)
            self.assertIn("label=com.docker.compose.service=head",args)
            return subprocess.CompletedProcess(args,0,self.current+"\n","")
        if args[1]=="inspect":
            self.assertEqual(args[-1],HEAD)
            return subprocess.CompletedProcess(args,0,self.generation+"\n","")
        self.assertEqual(args[1:5],["exec",HEAD,"python","-c"])
        self.assertIn("/internal/omniduplex/stage-readiness",args[-1])
        result=self.results[min(self.probes,len(self.results)-1)]
        self.probes+=1
        if self.replace_after_probe:
            self.current="b"*64
        code,body=result if isinstance(result,tuple) else (0,json.dumps(result))
        return subprocess.CompletedProcess(args,code,body,"")

    def wait(self, seconds=8):
        def sleep(value):self.now+=value
        wait_stage_readiness("instance-a",GEN,self.expected,runner=self.runner,
                             clock=lambda:self.now,wall=lambda:1000+self.now,
                             sleep=sleep,wait_seconds=seconds,report=self.messages.append)

    def test_same_head_zero_routable_then_success(self):
        self.results=[self.snapshot(blocked=5),self.snapshot()]
        self.wait()
        self.assertEqual(self.probes,2)
        self.assertEqual(self.now,2)
        self.assertIn("Stage 5 (local, attached=1, routable=0)",self.messages[0])

    def test_permanent_zero_fails_with_exact_stage(self):
        self.results=[self.snapshot(blocked=2)]
        with self.assertRaisesRegex(ValueError,r"deadline exceeded: Stage 2 .*routable=0"):
            self.wait(5)
        self.assertEqual(self.probes,3)
        self.assertEqual(self.now,5)

    def test_deterministic_topology_mode_counts_fail_without_retry(self):
        bad_mode=self.snapshot()
        bad_mode["stages"][5]["mode"]="coordinator"
        bad_count=self.snapshot()
        bad_count["stages"][3]["routable"]=2
        wrong_id=self.snapshot()
        wrong_id["stages"][0]["stage_id"]=9
        for data,pattern in ((self.snapshot(size=5),"expected 6, observed 5"),
                             (bad_mode,"Stage 5 mode mismatch: expected local, observed coordinator"),
                             (bad_count,"Stage 3 invalid replica counts"),
                             (wrong_id,"expected Stage 0 at index 0"),
                             ({"version":2},"contract")):
            with self.subTest(pattern=pattern):
                self.results=[data,self.snapshot()]
                self.probes,self.now=0,0
                with self.assertRaisesRegex(ValueError,pattern):
                    self.wait()
                self.assertEqual(self.probes,1)
                self.assertEqual(self.now,0)

    def test_temporary_endpoint_stale_and_warmup_then_success(self):
        self.results=[(75,""),self.snapshot(age=18),self.snapshot(warmup=True),self.snapshot()]
        self.wait()
        self.assertEqual(self.probes,4)
        self.assertEqual(self.now,6)
        self.assertIn("temporarily unavailable",self.messages[0])
        self.assertIn("stale readiness snapshot",self.messages[1])
        self.assertIn("warmup pending",self.messages[2])

    def test_replaced_head_never_passes(self):
        self.results=[self.snapshot()]
        self.replace_after_probe=True
        with self.assertRaisesRegex(ValueError,"generation changed"):
            self.wait()
        self.assertEqual(self.probes,1)

    def test_http_nontransient_or_invalid_json_not_retried(self):
        for result in ((1,""),(0,"{"),(0," "*8193)):
            self.results=[result,self.snapshot()]
            self.probes,self.now=0,0
            with self.assertRaises(ValueError):
                self.wait()
            self.assertEqual(self.probes,1)

    def test_five_stage_non_api_and_simultaneous_snapshot(self):
        self.expected=5
        self.results=[self.snapshot(size=5,blocked=0),self.snapshot(size=5,blocked=4),self.snapshot(size=5)]
        self.wait()
        self.assertEqual(self.probes,3)
        self.assertIn("Stage 0",self.messages[0])
        self.assertIn("Stage 4",self.messages[1])

    def test_stage_probe_checks_status_and_bounded_body(self):
        import http.client
        import io
        from contextlib import redirect_stdout
        class Fake:
            status=200
            body=b'{"version":1}'
            error=None
            def __init__(self,*a,**k):pass
            def request(self,method,path):
                if self.error:raise self.error
            def getresponse(self):return self
            def read(self,n): return self.body
            def close(self):pass
        for status,body,error,expected in (
            (200,b'{"version":1}',None,0),(503,b'',None,75),(404,b'',None,1),
            (200,b'x'*8193,None,1),(200,b'',ConnectionRefusedError(),75)):
            Fake.status,Fake.body,Fake.error=status,body,error
            output=io.BytesIO()
            with patch.dict("os.environ",{"OMNI_PORT":"8090"}),patch.object(http.client,"HTTPConnection",Fake),redirect_stdout(io.TextIOWrapper(output,write_through=True)):
                if expected:
                    with self.assertRaises(SystemExit) as caught:exec(STAGE_CODE,{})
                    self.assertEqual(caught.exception.code,expected)
                else:
                    exec(STAGE_CODE,{})
                    self.assertEqual(output.getvalue(),body)
