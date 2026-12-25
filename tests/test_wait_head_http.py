import subprocess
import sys
from pathlib import Path
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from wait_head_http import HEALTH_CODE, wait_head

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
