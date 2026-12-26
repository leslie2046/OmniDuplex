"""Attach operational Stage diagnostics inside the actual pinned EngineCore child."""
from omniduplex_native.patch_streaming_asr import edit

MODULE = "vllm_omni.engine.stage_engine_core_proc"
EDITS = [
    ('''        engine_core: StageEngineCoreProc | None = None
        coord_client = None
''',
     '''        from omniduplex_native.stage_otel import begin_core
        od_operational_logs = begin_core(omni_stage_id)
        engine_core: StageEngineCoreProc | None = None
        coord_client = None
'''),
    ('''                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
''',
     '''                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                od_operational_logs.finish()
'''),
]


def patch():
    edit(MODULE, EDITS)


if __name__ == "__main__":
    patch()
