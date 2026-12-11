"""Head generation heartbeat; transport recovery must be acknowledged separately."""
import logging
import threading

logger = logging.getLogger(__name__)


class HeadConnection:
    """Probe the fixed master endpoint without touching GPU engine state.

    A changed generation is deliberately NOT treated as a ready connection.
    The native transport must re-register and rebind before acknowledging it.
    """
    def __init__(self, probe, generation, *, interval=2, timeout=10, clock=None):
        import time
        if not generation or interval <= 0 or timeout < interval:
            raise ValueError("Invalid head heartbeat configuration")
        self.probe = probe
        self.generation = generation
        self.interval = interval
        self.timeout = timeout
        self.clock = clock or time.monotonic
        self.last_seen = self.clock()
        self.state = "CONNECTED"
        self.observed_generation = generation
        self._stop = threading.Event()
        self._thread = None

    def tick(self):
        try:
            observed = self.probe()
            if not isinstance(observed, str) or not observed:
                raise ValueError("Missing deployment id")
        except Exception:
            if self.clock() - self.last_seen >= self.timeout:
                self._transition("RECONNECTING")
            return self.state
        self.last_seen = self.clock()
        self.observed_generation = observed
        if observed != self.generation:
            self._transition("REBIND_REQUIRED")
        else:
            self._transition("CONNECTED")
        return self.state

    def _transition(self, state):
        if state != self.state:
            logger.warning("Head connection %s -> %s (model lifecycle unchanged)",
                           self.state, state)
            self.state = state

    def _run(self):
        while not self._stop.wait(self.interval):
            self.tick()

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Heartbeat already started")
        self._thread = threading.Thread(target=self._run, name="omni-head-heartbeat", daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.timeout + self.interval)


def monitor_registered_replica(manager, *, address, port, generation):
    """Attach a read-only monitor to an already registered native worker."""
    from vllm_omni.engine.stage_engine_startup import fetch_deployment_id
    import os
    interval = float(os.getenv("OMNI_HEAD_HEARTBEAT_INTERVAL_S", "2"))
    timeout = float(os.getenv("OMNI_HEAD_HEARTBEAT_TIMEOUT_S", "10"))
    def probe():
        return fetch_deployment_id(omni_master_address=address,
                                   omni_master_port=port, stage_init_timeout=2)
    monitor = HeadConnection(probe, generation, interval=interval, timeout=timeout)
    manager._omniduplex_head_connection = monitor
    monitor.start()
    return monitor
