"""Pinned upstream hooks: report post-construction scheduler/admission values."""
import importlib.util
from pathlib import Path

HOOKS = {
 'vllm_omni.engine.stage_engine_core_proc': (
    '        _bind_first_audio_sink(self.model_executor, self.output_queue, self.scheduler)\n',
    '        from omniduplex_native.inference_capacity import report_loaded\n'
    '        report_loaded(getattr(self.scheduler, "max_num_running_reqs", None), "stage")\n'),
 'vllm_omni.engine.duplex_orchestrator': (
    '    def duplex_stage_names(self) -> list[str]:\n',
    '        from omniduplex_native.inference_capacity import report_loaded\n'
    '        report_loaded(min(admission_limit, duplex_session_config.max_sessions) if admission_limit is not None else duplex_session_config.max_sessions, "head")\n\n'),
}


def patch():
    for module, (anchor, hook) in HOOKS.items():
        spec = importlib.util.find_spec(module)
        if spec is None or spec.origin is None:
            raise RuntimeError('Unsupported upstream capacity hook')
        path = Path(spec.origin)
        source = path.read_text()
        if hook in source:
            continue
        if source.count(anchor) != 1:
            raise RuntimeError('Unsupported upstream capacity anchor')
        if module.endswith('stage_engine_core_proc'):
            source = source.replace(anchor, anchor + hook)
        else:
            source = source.replace(anchor, hook + anchor)
        compile(source, str(path), 'exec')
        path.write_text(source)


if __name__ == '__main__':
    patch()
