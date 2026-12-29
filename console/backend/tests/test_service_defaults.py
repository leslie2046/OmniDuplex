from types import SimpleNamespace as Box

from app.service_defaults import configured_defaults, display_defaults
from app.session_defaults import ServiceSessionDefaults


def cfg(values=None, hosted=None):
    return Box(session_defaults={} if values is None else {"cascade":ServiceSessionDefaults(**values)},
               cascade_hosted_session_defaults=None if hosted is None else ServiceSessionDefaults(**hosted))


def test_empty_and_absent_service_defaults_preserve_native_sampling():
    assert configured_defaults(cfg(), None, "cascade", None) == {}
    assert configured_defaults(cfg({}), None, "cascade", None) == {}
    assert configured_defaults(cfg({"temperature":0}), None, "cascade", None)=={"temperature":0}
    assert configured_defaults(cfg({"allow_override":False,"presence_penalty":1.5}), None, "cascade", None)=={
        "allow_override":False,"presence_penalty":1.5}
    view=display_defaults(cfg({}),"cascade")
    assert view.presence_penalty is None and view.temperature is None
    assert view.vad_mode=="semantic_vad"


def test_editor_does_not_invent_unreported_local_or_hosted_sampling():
    for mode,hosted in (("cascade",False),("cascade",True),("minicpm-o",False)):
        view=display_defaults(cfg(),mode,hosted=hosted)
        assert view.temperature is None and view.max_tokens is None
        assert view.tts_speaker is None and view.top_p is None
    assert display_defaults(cfg({"presence_penalty":1.5}),"cascade").presence_penalty==1.5
