"""Exercise the pinned Master and real TCP ZMQ transport without weights or GPUs."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from omniduplex_native import remote_stages
from vllm_omni.engine import stage_engine_startup as startup
from vllm.utils.network_utils import get_open_ports_list


# Two loopback IPs stand in for the two WireGuard endpoint addresses. Linux
# selects 127.0.0.1 as the source when connecting to the other loopback IP.
HEAD, WORKER = "127.0.0.2", "127.0.0.1"


class NativeRegistration(unittest.TestCase):
    def test_remote_stages_registration(self):
        port, = get_open_ports_list(count=1)
        with patch.dict(os.environ, OMNI_NATIVE_ROLE="head", OMNI_CAPACITY_PROJECT="fixture",
                        OMNI_CAPACITY_PROFILE="cascade_shared", OMNI_LOCAL_ASR_MODEL="Qwen/Qwen3-ASR-0.6B",
                        OMNI_REMOTE_STAGES="asr,llm", _OD_REMOTE_PROFILES='{"llm":"two","asr":"zero"}'), \
                patch.object(remote_stages, "addresses", return_value=(HEAD, WORKER)), \
                patch.object(startup, "_POLL_PERIOD_MS", 100):
            master = startup.OmniMasterServer(HEAD, port, [0, 2])
            master.start()
            try:
                # The fresh process imports torch and vLLM before it connects.
                # Bound cold startup separately from the 5 s registration deadlines.
                subprocess.run([sys.executable, __file__, str(port)], check=True, timeout=180,
                               env={**os.environ, "OMNI_NATIVE_ROLE": "worker"})
                for sid in (0, 2):
                    self.assertEqual(master.get_replica_host(sid), WORKER)
            finally:
                master.stop()


def worker(port):
    remote_stages.addresses = lambda: (HEAD, WORKER)
    startup._DEFAULT_STARTUP_TIMEOUT_S = 5
    for name, sid in (("llm", 2), ("asr", 0)):
        with patch.dict(os.environ, OMNI_CAPACITY_SERVICE=name):
            register_stage(port, sid)


def register_stage(port, sid):
    options = dict(omni_master_address=HEAD, omni_master_port=port)
    generation = startup.fetch_deployment_id(**options, stage_init_timeout=5)

    def register():
        return startup.register_stage_with_omni_master(
            **options, omni_stage_id=sid, replica_id=None, replica_bind_address=WORKER)

    case = unittest.TestCase()
    with patch.dict(os.environ, _OD_REMOTE_GENERATION="previous"), case.assertRaisesRegex(RuntimeError, "rejected"):
        register()
    reply = register()
    case.assertEqual((reply.replica_id, reply.deployment_id), (0, generation))
    for address in (reply.input_address, reply.output_address, reply.handshake_address):
        case.assertTrue(address.startswith(f"tcp://{HEAD}:"))
    with case.assertRaisesRegex(RuntimeError, "rejected"):
        register()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].isdigit():
        worker(int(sys.argv[1]))
    else:
        unittest.main()
