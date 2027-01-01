"""Exercise the pinned Master and real TCP ZMQ transport without weights or GPUs."""
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from omniduplex_native import remote_asr
from vllm_omni.engine import stage_engine_startup as startup
from vllm.utils.network_utils import get_open_ports_list


# Two loopback IPs stand in for the two WireGuard endpoint addresses. Linux
# selects 127.0.0.1 as the source when connecting to the other loopback IP.
HEAD, WORKER = "127.0.0.2", "127.0.0.1"


class NativeRegistration(unittest.TestCase):
    def test_remote_asr_registration(self):
        port, = get_open_ports_list(count=1)
        with patch.dict(os.environ, OMNI_ASR_ROLE="head", OMNI_CAPACITY_PROJECT="fixture",
                        OMNI_CAPACITY_PROFILE="cascade_shared", OMNI_LOCAL_ASR_MODEL="Qwen/Qwen3-ASR-0.6B",
                        _OD_ASR_PROFILE="fixture"), \
                patch.object(remote_asr, "addresses", return_value=(HEAD, WORKER)), \
                patch.object(startup, "_POLL_PERIOD_MS", 100):
            master = startup.OmniMasterServer(HEAD, port, [0])
            master.start()
            try:
                subprocess.run([sys.executable, __file__, str(port)], check=True, timeout=90,
                               env={**os.environ, "OMNI_ASR_ROLE": "worker"})
                self.assertEqual(master.get_replica_host(0), WORKER)
            finally:
                master.stop()


def worker(port):
    remote_asr.addresses = lambda: (HEAD, WORKER)
    startup._DEFAULT_STARTUP_TIMEOUT_S = 5
    options = dict(omni_master_address=HEAD, omni_master_port=port)
    generation = startup.fetch_deployment_id(**options, stage_init_timeout=5)

    def register():
        return startup.register_stage_with_omni_master(
            **options, omni_stage_id=0, replica_id=None, replica_bind_address=WORKER)

    case = unittest.TestCase()
    with patch.dict(os.environ, _OD_ASR_GENERATION="previous"), case.assertRaisesRegex(RuntimeError, "rejected"):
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
