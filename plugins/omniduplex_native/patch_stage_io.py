"""Pinned input-boundary hooks; private capture data never reaches model processors."""
import ast
from pathlib import Path
from importlib.util import find_spec

BUILDER_OLD = '        return await super()._build_next_stage_request(req_id, next_stage_id, next_input, params, **kwargs)'
BUILDER_NEW = '''        from omniduplex_native.stage_io import PROMPT_FIELDS
        captured = None
        if isinstance(next_input, dict) and PROMPT_FIELDS in next_input:
            next_input = dict(next_input)
            captured = next_input.pop(PROMPT_FIELDS)
        request = await super()._build_next_stage_request(req_id, next_stage_id, next_input, params, **kwargs)
        observe = getattr(self.plugin, "observe_stage_input", None)
        if callable(observe):
            observe(req_id, next_stage_id, next_input, captured)
        return request'''
JUDGE_DEF = 'def _chat_prompt(spec: JudgeSpec, transcript: str, model_config: Any) -> dict[str, Any]:'
JUDGE_DEF_NEW = 'def _chat_prompt(spec: JudgeSpec, transcript: str, model_config: Any, *, stage_io_capture=None) -> dict[str, Any]:'
JUDGE_RETURN = '    return {"prompt": text}\n\n\ndef _chat_rejects'
JUDGE_RETURN_NEW = '''    if stage_io_capture is not None:
        try:
            from omniduplex_native.stage_io import judge_fields
            stage_io_capture.extend(judge_fields(messages, transcript))
        except Exception:
            pass
    return {"prompt": text}


def _chat_rejects'''
JUDGE_BUILD = '            next_input = build(spec, transcript, target_model_config)'
JUDGE_BUILD_NEW = '''            from omniduplex_native.stage_io import ENABLED, PROMPT_FIELDS
            source = prompts.get(request_id, {})
            info = source.get("additional_information") or {}
            if build is _chat_prompt and info.get(ENABLED) is True:
                private_fields = []
                next_input = build(spec, transcript, target_model_config, stage_io_capture=private_fields)
                next_input[PROMPT_FIELDS] = private_fields
            else:
                next_input = build(spec, transcript, target_model_config)'''


def apply(root):
    edits = {"engine/duplex_orchestrator.py": [(BUILDER_OLD, BUILDER_NEW)],
             "engine/duplex/response_judge.py": [(JUDGE_DEF, JUDGE_DEF_NEW),
                                                  (JUDGE_RETURN, JUDGE_RETURN_NEW),
                                                  (JUDGE_BUILD, JUDGE_BUILD_NEW)]}
    changed = {}
    for relative, pairs in edits.items():
        path = root / relative
        source = path.read_text()
        for old, new in pairs:
            if source.count(new) == 1:
                continue
            if source.count(old) != 1:
                raise RuntimeError("Unsupported Stage IO hook " + relative)
            source = source.replace(old, new, 1)
        ast.parse(source, filename=str(path))
        changed[path] = source
    for path, source in changed.items():
        path.write_text(source)


if __name__ == "__main__":
    apply(Path(find_spec("vllm_omni").origin).parent)
