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
import stage_release as release

HEAD="a"*64
WORKER="b"*64
STAMP="2026-12-14T00:00:00+00:00"


def row(cid,service,**extra):
    return dict(dict(id=cid,project="omniduplex-stages",profile="cascade_judge_9b",service=service,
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
            with agent.maintenance_lock(path, shared=True):
                with agent.maintenance_lock(path, shared=True):
                    self.assertNotEqual(subprocess.run(["flock","-n",str(path),"true"],check=False).returncode,0)
                    self.assertEqual(subprocess.run(["flock","-s","-n",str(path),"true"],check=False).returncode,0)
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
        result=control.log_preview("omniduplex-stages","cascade_judge_9b","asr",WORKER[:12],50,runner,reader)
        self.assertEqual(calls,[(WORKER,50)])
        self.assertEqual(result["lines"][:3],["startup complete","[redacted sensitive line]","[redacted sensitive line]"])
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["lines"][-1]),2048)
        for service,replica,lines in (("webui",WORKER[:12],50),("head",WORKER[:12],50),
                                     ("asr",WORKER[:12],10000),("asr","--follow",50)):
            with self.assertRaises(control.Rejected):
                control.log_preview("omniduplex-stages","cascade_judge_9b",service,replica,lines,runner,reader)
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
                if "api-tts" in args[2]:
                    return "0"
                return "\n".join(map(json.dumps,[row(HEAD,"head"),row(WORKER,"asr",started="2026-12-14T00:01:00+00:00" if restarted else STAMP)]))
            if args[0]=="exec":
                return json.dumps(dict(version=1,sampled_at=datetime.now(timezone.utc).timestamp(),warmup_pending=False,stages=[dict(stage_id=i,mode="coordinator",attached=1,routable=1) for i in range(5)]))
            if args[0]=="logs":
                return "[MembershipController] attached remote replica stage=0 replica=1 addr=private"
            if args[0]=="restart":
                restarted=True
            return WORKER
        result=control.restart("omniduplex-stages","cascade_judge_9b","asr",WORKER[:12],STAMP,runner)
        self.assertIn(["restart","--time","30",WORKER],calls)
        self.assertTrue(result["readiness_verified"])
        self.assertEqual(result["state"],"service_routable")
        count=len(calls)
        with self.assertRaises(control.Rejected):
            control.restart("omniduplex-stages","cascade_judge_9b","head",HEAD[:12],STAMP,runner)
        self.assertEqual(len(calls),count)
        with self.assertRaises(control.Rejected):
            control.restart("omniduplex-stages","cascade_judge_9b","asr",WORKER[:12],"2026-12-13T00:00:00Z",runner)
        self.assertEqual(sum(c[0]=="restart" for c in calls),1)

    def test_cascade_native_restart_matches_deployed_api_tts_topology(self):
        # Exercise the same preflight + post-restart observation as Control API.
        for enabled in ("0", "1", "<no value>"):
            for service, stage_id in (("asr", 0), ("talker", 3)):
                with self.subTest(enabled=enabled, service=service):
                    calls = []
                    restarted = False
                    ticks = [0]
                    profile = "cascade_judge_9b"
                    def runner(args, timeout=5):
                        nonlocal restarted
                        calls.append(args)
                        if args[0]=="ps":
                            return HEAD+"\n"+WORKER
                        if args[0]=="inspect":
                            if args[2]==control.FORMAT:
                                return "\n".join(map(json.dumps, [
                                    row(HEAD,"head",profile=profile),
                                    row(WORKER,service,profile=profile,
                                        started="2026-12-14T00:01:00Z" if restarted else STAMP)]))
                            if "api-tts-topology" in args[2]:
                                self.assertEqual(args[-1], HEAD)
                                return "shared"
                            if "api-tts" in args[2]:
                                self.assertEqual(args[-1], HEAD)
                                return enabled
                        if args[0]=="exec":
                            stages=[dict(stage_id=i,mode="coordinator",attached=1,routable=1) for i in range(5)]
                            if enabled=="1":
                                stages.append(dict(stage_id=5,mode="local",attached=1,routable=1))
                            return json.dumps(dict(version=1,sampled_at=time.time(),warmup_pending=False,stages=stages))
                        if args[0]=="logs":
                            return f"[MembershipController] attached remote replica stage={stage_id} replica=1 addr=private"
                        if args[0]=="restart":
                            restarted=True
                            return WORKER
                        raise AssertionError(args)
                    result=control.restart("omniduplex-stages",profile,service,WORKER[:12],STAMP,runner,
                        wait_seconds=4,clock=lambda:ticks[0],sleep=lambda s:ticks.__setitem__(0,ticks[0]+s))
                    self.assertEqual(result["state"],"service_routable")
                    self.assertEqual([c for c in calls if c[0]=="restart"],[["restart","--time","30",WORKER]])
                    self.assertTrue(result["readiness_verified"])
                    with self.assertRaisesRegex(control.Rejected,"ambiguous_replica"):
                        # A Head-local stage 5 alone is not an API TTS container.
                        control.restart("omniduplex-stages",profile,"tts-api",WORKER[:12],STAMP,runner)

    def test_cascade_native_restart_rejects_inconsistent_topology_before_docker(self):
        for failure in ("missing_bridge","unexpected_bridge","wrong_bridge_mode","wrong_bridge_id",
                        "wrong_remote_mode","extra_stage","bad_counts","target_unroutable",
                        "target_multiple","stale","warming","legacy_topology","bad_label"):
            with self.subTest(failure=failure):
                calls=[]
                profile="cascade_judge_9b"
                enabled="0" if failure=="unexpected_bridge" else "invalid" if failure=="bad_label" else "1"
                ds=[dict(stage_id=i,mode="coordinator",attached=1,routable=1) for i in range(5)]
                if failure!="missing_bridge":
                    ds.append(dict(stage_id=5,mode="local",attached=1,routable=1))
                if failure=="wrong_bridge_mode": ds[5]["mode"]="coordinator"
                if failure=="wrong_bridge_id": ds[5]["stage_id"]=4
                if failure=="wrong_remote_mode": ds[0]["mode"]="local"
                if failure=="extra_stage": ds.append(dict(stage_id=6,mode="local",attached=1,routable=1))
                if failure=="bad_counts": ds[5]["routable"]=2
                if failure=="target_unroutable": ds[0]["routable"]=0
                if failure=="target_multiple": ds[0].update(attached=2,routable=2)
                def runner(args,timeout=5):
                    calls.append(args)
                    if args[0]=="ps": return HEAD+"\n"+WORKER
                    if args[0]=="inspect":
                        if args[2]==control.FORMAT:
                            return "\n".join(map(json.dumps,[
                                row(HEAD,"head",profile=profile),row(WORKER,"asr",profile=profile)]))
                        if "api-tts-topology" in args[2]: return "legacy" if failure=="legacy_topology" else "shared"
                        if "api-tts" in args[2]: return enabled
                    if args[0]=="exec":
                        return json.dumps(dict(version=1,sampled_at=time.time()-(30 if failure=="stale" else 0),
                            warmup_pending=failure=="warming",stages=ds))
                    raise AssertionError(args)
                with self.assertRaisesRegex(control.Rejected,"baseline_readiness_unavailable"):
                    control.restart("omniduplex-stages",profile,"asr",WORKER[:12],STAMP,runner)
                self.assertFalse(any(c[0]=="restart" for c in calls))

    def test_api_asr_restart_checks_real_socket_and_new_generation(self):
        calls = []
        restarted = False
        healthy, enabled, socket = True, True, True
        ticks = [0]
        def runner(args, timeout=5):
            nonlocal restarted
            calls.append(args)
            if args[0]=="ps":
                return HEAD+"\n"+WORKER
            if args[0]=="inspect":
                if args[2]==control.FORMAT:
                    return "\n".join(map(json.dumps,[
                        row(HEAD,"head",profile="cascade_judge_9b"),
                        row(WORKER,"asr-api",profile="cascade_judge_9b",
                            started="2026-12-14T00:01:00Z" if restarted else STAMP)]))
                if "io.omniduplex.api-asr" in args[2]:
                    return "1" if enabled else "0"
                if args[2]=="{{.State.Health.Status}}":
                    return "healthy" if healthy else "unhealthy"
            if args[0]=="exec":
                self.assertEqual(args,["exec",HEAD,"python","-m","omniduplex_native.api_asr_worker","--check"])
                if not socket:
                    raise subprocess.CalledProcessError(1,args)
                return ""
            if args[0]=="restart":
                restarted = True
                return WORKER
            raise AssertionError(args)
        for failure in ("disabled","unhealthy","unreachable"):
            enabled,healthy,socket = failure!="disabled",failure!="unhealthy",failure!="unreachable"
            with self.assertRaisesRegex(control.Rejected,"baseline_readiness_unavailable"):
                control.restart("omniduplex-stages","cascade_judge_9b","asr-api",WORKER[:12],STAMP,runner)
        self.assertFalse(restarted)
        enabled=healthy=socket=True
        result = control.restart("omniduplex-stages","cascade_judge_9b","asr-api",WORKER[:12],STAMP,runner)
        self.assertEqual(result["state"],"service_routable")
        self.assertEqual([a for a in calls if a[0]=="restart"],[["restart","--time","30",WORKER]])
        self.assertFalse(any(a[0]=="logs" for a in calls))
        socket=False
        result=control.verify_restart("omniduplex-stages","cascade_judge_9b","asr-api",
            row(HEAD,"head",profile="cascade_judge_9b"),row(WORKER,"asr-api",profile="cascade_judge_9b"),
            runner,4,lambda:ticks[0],lambda seconds:ticks.__setitem__(0,ticks[0]+seconds))
        self.assertEqual(result["code"],"readiness_timeout")
        self.assertFalse(result["readiness_verified"])

    def test_api_llm_tts_independent_socket_and_exact_generation(self):
        for service,label,module in (("llm-api","api-worker","api_worker"),("tts-api","api-tts","api_tts_worker")):
            with self.subTest(service=service):
                calls=[]
                restarted=False
                enabled=True
                healthy=True
                socket=True
                topology="shared"
                def runner(args, timeout=5):
                    nonlocal restarted
                    calls.append(args)
                    if args[0]=="ps":
                        return HEAD+"\n"+WORKER
                    if args[0]=="inspect":
                        if args[2]==control.FORMAT:
                            return "\n".join(map(json.dumps,[row(HEAD,"head",profile="cascade_judge_9b"),
                                row(WORKER,service,profile="cascade_judge_9b",
                                    started="2026-12-14T00:01:00+00:00" if restarted else STAMP)]))
                        if "api-tts-topology" in args[2]:
                            return topology
                        if "io.omniduplex."+label in args[2]:
                            return "1" if enabled else "0"
                        if args[2]=="{{.State.Health.Status}}":
                            return "healthy" if healthy else "unhealthy"
                    if args[0]=="exec":
                        self.assertEqual(args,["exec",HEAD,"python","-m","omniduplex_native."+module,"--check"])
                        if not socket: raise subprocess.CalledProcessError(1,args)
                        return ""
                    if args[0]=="restart":
                        restarted=True
                        return WORKER
                    raise AssertionError(args)
                for failure in ("disabled","unhealthy","socket")+ (("legacy",) if service=="tts-api" else ()):
                    enabled,healthy,socket= failure!="disabled",failure!="unhealthy",failure!="socket"
                    topology="legacy" if failure=="legacy" else "shared"
                    with self.assertRaisesRegex(control.Rejected,"baseline_readiness_unavailable"):
                        control.restart("omniduplex-stages","cascade_judge_9b",service,WORKER[:12],STAMP,runner)
                self.assertFalse(restarted)
                enabled=healthy=socket=True;topology="shared"
                result=control.restart("omniduplex-stages","cascade_judge_9b",service,WORKER[:12],STAMP,runner)
                self.assertEqual(result["state"],"service_routable")
                self.assertEqual([x for x in calls if x[0]=="restart"],[["restart","--time","30",WORKER]])
                self.assertFalse(any(x[0]=="logs" for x in calls))

    def test_journal_runs_distinct_targets_in_parallel_rejects_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            entered={k:threading.Event() for k in ("asr","talker","tts-api")}
            finish={k:threading.Event() for k in entered}
            calls=[]
            def execute(project,profile,service,replica,started):
                calls.append(service);entered[service].set()
                finish[service].wait(3)
                if service=="talker":return {"state":"unknown","code":"readiness_timeout"}
                return {"state":"service_routable"}
            class NoRelease:
                def run(self,_):raise AssertionError("release must remain exclusive")
            journal=agent.Journal(Path(tmp),"omniduplex-stages","cascade_judge_9b",execute,release=NoRelease(),parallel=True)
            body=dict(id="1"*32,service="asr",replica=WORKER[:12],started_at=STAMP,confirm=True)
            try:
                self.assertEqual(journal.submit(body)["state"],"running")
                self.assertTrue(entered["asr"].wait(1))
                for n,service in enumerate(("talker","tts-api"),2):
                    self.assertEqual(journal.submit(dict(body,id=str(n)*32,service=service))["state"],"running")
                    self.assertTrue(entered[service].wait(1))
                duplicate=journal.submit(dict(body,id="4"*32))
                self.assertEqual((duplicate["state"],duplicate["code"]),("rejected","operation_in_progress"))
                self.assertEqual(journal.submit(dict(body,id="4"*32)),duplicate)
                released=journal.submit(dict(body,id="6"*32,service="release",replica=HEAD[:12],release_ref="c"*64))
                self.assertEqual((released["state"],released["code"]),("rejected","operation_in_progress"))
                self.assertEqual(journal.submit(body)["state"],"running")
                finish["talker"].set()
                for _ in range(100):
                    if journal.get("2"*32)["state"]!="running":break
                    time.sleep(.01)
                self.assertEqual(journal.get("2"*32)["state"],"unknown")
                refused=journal.submit(dict(body,id="5"*32,service="judge"))
                self.assertEqual((refused["state"],refused["code"]),("rejected","operation_in_progress"))
                self.assertEqual(journal.get("1"*32)["state"],"running")
                self.assertEqual(journal.get("3"*32)["state"],"running")
            finally:
                for event in finish.values():event.set()
                for _ in range(100):
                    if all(journal.get(str(n)*32)["state"]!="running" for n in (1,2,3)):break
                    time.sleep(.01)
            self.assertEqual(journal.get("1"*32)["state"],"service_routable")
            self.assertEqual(journal.get("3"*32)["state"],"service_routable")
            self.assertCountEqual(calls,["asr","talker","tts-api"])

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
                return json.dumps(dict(version=1,sampled_at=datetime.now(timezone.utc).timestamp(),warmup_pending=False,stages=[dict(stage_id=i,mode="coordinator",attached=1,routable=1) for i in range(5)]))
            raise AssertionError(args)
        result=control.verify_restart("omniduplex-stages","cascade_judge_9b","asr",row(HEAD,"head"),row(WORKER,"asr"),runner,4,lambda:ticks[0],lambda seconds:ticks.__setitem__(0,ticks[0]+seconds))
        self.assertEqual(result["state"],"unknown")
        self.assertEqual(result["code"],"readiness_timeout")

    def test_head_generation_change(self):
        def runner(args,timeout=5):
            if args[0]=="ps":
                return HEAD+"\n"+WORKER
            if args[0]=="inspect":
                return "\n".join(map(json.dumps,[row(HEAD,"head",started="2026-12-14T00:02:00Z"),row(WORKER,"asr")]))
            raise AssertionError(args)
        result=control.verify_restart("omniduplex-stages","cascade_judge_9b","asr",row(HEAD,"head"),row(WORKER,"asr"),runner,4,time.monotonic,time.sleep)
        self.assertEqual(result["code"],"head_generation_changed")

    def test_idempotency_and_serialization(self):
        with tempfile.TemporaryDirectory() as tmp:
            release=threading.Event()
            calls=[]
            def execute(*args):
                calls.append(args)
                release.wait(3)
                return {"state":"service_routable","code":None}
            journal=agent.Journal(Path(tmp),"omniduplex-stages","cascade_judge_9b",execute)
            body=dict(id="1"*32,service="asr",replica=WORKER[:12],started_at=STAMP,confirm=True)
            try:
                journal.submit(body)
                journal.submit(body)
                with self.assertRaises(control.Rejected):
                    journal.submit(dict(body,service="llm"))
                duplicate=journal.submit(dict(body,id="2"*32))
                self.assertEqual((duplicate["state"],duplicate["code"]),("rejected","operation_in_progress"))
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
                db.execute("UPDATE operations SET state='running' WHERE id=?", (body["id"],))
            recovered=agent.Journal(Path(tmp),"omniduplex-stages","cascade_judge_9b",execute)
            self.assertEqual(recovered.get(body["id"])["state"],"unknown")
            recovered.submit(body)
            self.assertEqual(len(calls),1)


class ReleaseTests(unittest.TestCase):
    def test_approved_release_and_old_generation_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp).resolve()
            image="registry.internal/omniduplex@sha256:"+"1"*64
            image_id="sha256:"+"2"*64
            old_id="sha256:"+"3"*64
            env_file=directory/".env.pipeline"
            env_file.write_text("OMNI_IMAGE="+image+"\nPRIVATE_KEY=not-for-output\n")
            calls=[]
            executed=[]
            upgraded=False
            def runner(args,timeout=5):
                calls.append(args)
                services=("head","asr","judge","llm","talker","code2wav","asr-api","llm-api","tts-api")
                rows=[row((str(i+1)*64 if i else HEAD if not upgraded else "f"*64),name,
                    started="2026-12-14T00:01:00+00:00" if upgraded else STAMP)
                    for i,name in enumerate(services)]
                if args[0]=="image":
                    self.assertEqual(args[-1],image)
                    return image_id
                if args[0]=="ps":
                    return "\n".join(r["id"] for r in rows)
                if args[0]=="inspect" and args[2]==control.FORMAT:
                    return "\n".join(map(json.dumps,rows))
                if args[0]=="inspect" and args[2]=="{{.Image}}":
                    return image_id if upgraded else old_id
                raise AssertionError(args)
            def execute(args,**kwargs):
                nonlocal upgraded
                executed.append(args)
                self.assertEqual(args,["/bin/sh","/srv/control/_stages.sh","cascade_judge_9b","upgrade"])
                env=kwargs["env"]
                self.assertEqual(env["OMNI_IMAGE"],image)
                self.assertEqual(env["OMNI_EXPECTED_HEAD_ID"],HEAD)
                self.assertEqual(env["OMNI_EXPECTED_HEAD_STARTED_AT"],STAMP)
                self.assertEqual(env["OMNI_EXPECTED_RELEASE_REF"],release.fingerprint(image))
                self.assertEqual(env["OMNI_STAGE_LOCK_READONLY"],"1")
                self.assertEqual(env["OMNI_RELEASE_PREPULLED"],"1")
                self.assertNotIn("PRIVATE_KEY",env)
                self.assertEqual(kwargs["timeout"],release.TIMEOUT)
                upgraded=True
            executor=release.Release(directory,"omniduplex-stages","cascade_judge_9b",runner,execute)
            status=executor.status()
            self.assertFalse(status["installed"])
            self.assertNotIn(image,json.dumps(status))
            self.assertNotIn("PRIVATE_KEY",json.dumps(status))
            body=dict(id="1"*32,service="release",replica=HEAD[:12],started_at=STAMP,
                      confirm=True,release_ref=release.fingerprint(image))
            with self.assertRaisesRegex(control.Rejected,"release_disabled"):
                agent.validate(body,"cascade_judge_9b")
            agent.validate(body,"cascade_judge_9b",release_enabled=True)
            for bad in (dict(body,image=image),dict(body,release_ref="not-a-digest")):
                with self.assertRaises(control.Rejected):
                    agent.validate(bad,"cascade_judge_9b",release_enabled=True)
            with self.assertRaisesRegex(control.Rejected,"release_identity_changed"):
                executor.run(dict(body,release_ref="9"*64))
            with self.assertRaisesRegex(control.Rejected,"stale_target"):
                executor.run(dict(body,replica="e"*12))
            self.assertEqual(executed,[])
            result=executor.run(body)
            self.assertEqual(result["state"],"service_routable")
            self.assertTrue(executor.status()["installed"])
            self.assertEqual(len(executed),1)
            env_file.write_text("OMNI_IMAGE=mutable:tag\n")
            with self.assertRaisesRegex(control.Rejected,"release_not_prepared"):
                executor.status()

    def test_release_journal_does_not_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            class Executor:
                def run(self,body):
                    calls.append(body)
                    return {"state":"service_routable","code":None}
            executor=Executor()
            journal=agent.Journal(Path(tmp),"omniduplex-stages","cascade_judge_9b",release=executor)
            body=dict(id="1"*32,service="release",replica=HEAD[:12],started_at=STAMP,
                confirm=True,release_ref="1"*64)
            journal.submit(body)
            for _ in range(100):
                if journal.get(body["id"])["state"]!="running":
                    break
                time.sleep(.02)
            self.assertEqual(journal.get(body["id"])["state"],"service_routable")
            journal.submit(body)
            self.assertEqual(len(calls),1)
            with self.assertRaisesRegex(control.Rejected,"idempotency_conflict"):
                journal.submit(dict(body,release_ref="2"*64))
            with journal.connect() as db:
                db.execute("UPDATE operations SET state='running'")
            recovered=agent.Journal(Path(tmp),"omniduplex-stages","cascade_judge_9b",release=executor)
            self.assertEqual(recovered.get(body["id"])["state"],"unknown")
            recovered.submit(body)
            self.assertEqual(len(calls),1)


if __name__=="__main__":
    unittest.main()
