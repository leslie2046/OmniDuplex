import unittest
from omniduplex_native.api_tts import TTSTiming
from omniduplex_native.tts_performance import from_worker, sanitize, CACHE_HIT, WS_REUSED, TEXT, AUDIO, DELAY
from omniduplex_native.request_trace import request_trace_snapshot


class TTSPerformanceTraceTest(unittest.TestCase):
    def test_worker_duration_and_actual_state_only_on_stage5(self):
        timing = TTSTiming()
        assert from_worker(timing) == {}
        timing.cache_hit = True
        timing.reused = False
        timing.points["wire_text_sent_ms"] = 42
        timing.points["first_pcm_ms"] = 142
        result = {CACHE_HIT:True,WS_REUSED:False,TEXT:42,AUDIO:142,DELAY:100}
        assert from_worker(timing) == result
        trace = request_trace_snapshot({"data_plane_request_id":"fixture", "stage_metrics":{
            "5":{**result,"secret":"not propagated"}, "2":result,
            "0":{"omni_api_asr_completed":True,"omni_api_asr_total_ms":10,"omni_asr_streaming":False}}})
        assert trace["stages"]["5"] == result
        assert "2" not in trace["stages"]
        assert trace["stages"]["0"]["omni_asr_streaming"] is False
        assert sanitize({CACHE_HIT:1,WS_REUSED:"reused",TEXT:42,AUDIO:10,DELAY:100}) == {}
