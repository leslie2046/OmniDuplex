import json
import subprocess
from pathlib import Path
from datetime import datetime, timezone
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import stage_control as control
import stage_control_agent as agent

HEAD="a"*64
WORKER="b"*64
STAMP="2026-12-14T00:00:00+00:00"


def row(cid,service,**extra):
    return dict(dict(id=cid,project="omniduplex-stages",profile="aura",service=service,
                external="",running=True,started=STAMP),**extra)


class ControlTests(unittest.TestCase):
    def test_shared_lock_blocks_local_and_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"stage.lock"
            path.touch(mode=0o600)
            # The shell lock and Python lock must contend on the same inode.
            with agent.maintenance_lock(path):
                result=subprocess.run(["flock","-n",str(path),"true"],check=False)
                self.assertEqual(result.returncode,1)
                with self.assertRaisesRegex(control.Rejected,"maintenance_in_progress"):
                    with agent.maintenance_lock(path):
                        self.fail("Duplicate acquisition")
            result=subprocess.run(["flock","-n",str(path),"true"],check=False)
            self.assertEqual(result.returncode,0)
            with self.assertRaisesRegex(control.Rejected,"maintenance_lock_unavailable"):
                with agent.maintenance_lock(path.with_name("missing")):
                    self.fail("Missing lock must fail closed")
            link=path.with_name("link")
            link.symlink_to(path)
            with self.assertRaisesRegex(control.Rejected,"maintenance_lock_unavailable"):
                with agent.maintenance_lock(link):
                    self.fail("Symlink must fail closed")

    def test_log_preview_fixed_target_and_redaction(self):
        calls=[]
        def runner(args,timeout=5):
            if args[0]=="ps":
                return HEAD+"\n"+WORKER
            if args[0]=="inspect":
                return "\n".join(map(json.dumps,[row(HEAD,"head"),row(WORKER,"asr",running=False)]))
            raise AssertionError(args)
        def reader(cid,lines):
            calls.append((cid,lines))
            return "startup complete\nAuthorization: Bearer private\ntranscript: private speech\n"+("x"*3000),False
        result=control.log_preview("omniduplex-stages","aura","asr",WORKER[:12],50,runner,reader)
        self.assertEqual(calls,[(WORKER,50)])
        self.assertEqual(result["lines"][:3],["startup complete","[redacted sensitive line]","[redacted sensitive line]"])
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["lines"][-1]),2048)
        for service,replica,lines in (("webui",WORKER[:12],50),("head",WORKER[:12],50),
                                     ("asr",WORKER[:12],10000),("asr","--follow",50)):
            with self.assertRaises(control.Rejected):
                control.log_preview("omniduplex-stages","aura",service,replica,lines,runner,reader)
        self.assertEqual(len(calls),1)

    def test_exact_target_only(self):
        calls=[]
        restarted=False
        def runner(args,timeout=5):
            nonlocal restarted
            calls.append(args)
            if args[0]=="ps":
                return HEAD+"\n"+WORKER
            if args[0]=="inspect":
                return "\n".join(map(json.dumps,[row(HEAD,"head"),row(WORKER,"asr",started="2026-12-14T00:01:00+00:00" if restarted else STAMP)]))
            if args[0]=="exec":
                return json.dumps(dict(version=1,sampled_at=datetime.now(timezone.utc).timestamp(),warmup_pending=False,stages=[dict(stage_id=i,mode="coordinator",attached=1,routable=1) for i in range(4)]))
            if args[0]=="logs":
                return "[MembershipController] attached remote replica stage=0 replica=1 addr=private"
            if args[0]=="restart":
                restarted=True
            return WORKER
        result=control.restart("omniduplex-stages","aura","asr",WORKER[:12],STAMP,runner)
        self.assertIn(["restart","--time","30",WORKER],calls)
        self.assertTrue(result["readiness_verified"])
        self.assertEqual(result["state"],"service_routable")
        count=len(calls)
        with self.assertRaises(control.Rejected):
            control.restart("omniduplex-stages","aura","head",HEAD[:12],STAMP,runner)
        self.assertEqual(len(calls),count)
        with self.assertRaises(control.Rejected):
            control.restart("omniduplex-stages","aura","asr",WORKER[:12],"2026-12-13T00:00:00Z",runner)
        self.assertEqual(sum(c[0]=="restart" for c in calls),1)

    def test_no_fresh_event_never_reports_ready(self):
        ticks=[0]
        def runner(args,timeout=5):
            if args[0]=="ps":
                return HEAD+"\n"+WORKER
            if args[0]=="inspect":
                return "\n".join(map(json.dumps,[row(HEAD,"head"),row(WORKER,"asr",started="2026-12-14T00:01:00Z")]))
            if args[0]=="logs":
                return ""
            if args[0]=="exec":
                return json.dumps(dict(version=1,sampled_at=datetime.now(timezone.utc).timestamp(),warmup_pending=False,stages=[dict(stage_id=i,mode="coordinator",attached=1,routable=1) for i in range(4)]))
            raise AssertionError(args)
        result=control.verify_restart("omniduplex-stages","aura","asr",row(HEAD,"head"),row(WORKER,"asr"),runner,4,lambda:ticks[0],lambda seconds:ticks.__setitem__(0,ticks[0]+seconds))
        self.assertEqual(result["state"],"unknown")
        self.assertEqual(result["code"],"readiness_timeout")

    def test_head_generation_change(self):
        def runner(args,timeout=5):
            if args[0]=="ps":
                return HEAD+"\n"+WORKER
            if args[0]=="inspect":
                return "\n".join(map(json.dumps,[row(HEAD,"head",started="2026-12-14T00:02:00Z"),row(WORKER,"asr")]))
            raise AssertionError(args)
        result=control.verify_restart("omniduplex-stages","aura","asr",row(HEAD,"head"),row(WORKER,"asr"),runner,4,time.monotonic,time.sleep)
        self.assertEqual(result["code"],"head_generation_changed")

    def test_idempotency_and_serialization(self):
        with tempfile.TemporaryDirectory() as tmp:
            release=threading.Event()
            calls=[]
            def execute(*args):
                calls.append(args)
                release.wait(3)
                return {"state":"service_routable","code":None}
            journal=agent.Journal(Path(tmp),"omniduplex-stages","aura",execute)
            body=dict(id="1"*32,service="asr",replica=WORKER[:12],started_at=STAMP,confirm=True)
            try:
                journal.submit(body)
                journal.submit(body)
                with self.assertRaises(control.Rejected):
                    journal.submit(dict(body,service="llm"))
                with self.assertRaises(control.Rejected):
                    journal.submit(dict(body,id="2"*32))
            finally:
                release.set()
            for _ in range(100):
                if journal.get(body["id"])["state"]!="running":
                    break
                time.sleep(.02)
            self.assertEqual(journal.get(body["id"])["state"],"service_routable")
            journal.submit(body)
            self.assertEqual(len(calls),1)
            with journal.connect() as db:
                db.execute("UPDATE operations SET state='running'")
            recovered=agent.Journal(Path(tmp),"omniduplex-stages","aura",execute)
            self.assertEqual(recovered.get(body["id"])["state"],"unknown")
            recovered.submit(body)
            self.assertEqual(len(calls),1)


if __name__=="__main__":
    unittest.main()
