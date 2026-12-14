"""Native trace metadata works without any OTEL SDK or GPU dependency."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from omniduplex_native.request_trace import request_trace_snapshot
from omniduplex_native.patch_request_trace import apply, RELATIVE, OLD


class RequestTraceTests(TestCase):
    def test_private_snapshot_without_otel(self):
        result = {"data_plane_request_id":"private-request", "stage_metrics":{
            "1":{"omni_observed_submit_ms":2, "omni_observed_first_ms":12,
                 "private":"secret", "omni_llm_output_tokens":True},
            "2":{"omni_observed_finish_ms":float("nan")},
            "unknown":{"omni_observed_submit_ms":0}}}
        with patch.dict("os.environ", {"OMNI_OTEL_ENABLED":"0"}):
            trace = request_trace_snapshot(result)
            self.assertEqual(trace["stages"], {"1":{"omni_observed_submit_ms":2,
                                                    "omni_observed_first_ms":12}})
            self.assertEqual(len(trace["request_ref"]),64)
            self.assertEqual(trace,request_trace_snapshot(result))
            self.assertNotEqual(trace["request_ref"],request_trace_snapshot({
                **result,"data_plane_request_id":"different"})["request_ref"])
            self.assertNotIn("private-request",repr(trace))
            self.assertNotIn("secret",repr(trace))
            for bad in ({}, {"data_plane_request_id":"x","stage_metrics":{}},
                        {**result,"data_plane_request_id":"x"*257}):
                self.assertIsNone(request_trace_snapshot(bad))

    def test_patch_preserves_aggregate_and_adds_request_snapshot(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/RELATIVE
            path.parent.mkdir(parents=True)
            path.write_text("class Channel:\n    def metadata(self, model_result, stage_metrics, response_request_metrics):\n"
                            "        metadata = {'stage_metrics': stage_metrics}\n" + OLD +
                            "\n        return metadata\n")
            apply(root)
            once=path.read_text()
            apply(root)
            self.assertEqual(once,path.read_text())
            ns={}
            exec(compile(once,str(path),"exec"),ns)
            own={"0":{"omni_observed_submit_ms":1}}
            aggregate={"0":{"omni_observed_submit_ms":999}}
            data=ns["Channel"]().metadata({"data_plane_request_id":"native","stage_metrics":own},
                                            aggregate,{"other":1})
            self.assertEqual(data["stage_metrics"],aggregate)
            self.assertEqual(data["omniduplex_request_trace"]["stages"],own)
            self.assertEqual(data["response_request_metrics"],{"other":1})
            path.write_text("unrecognized upstream source")
            with self.assertRaisesRegex(RuntimeError,"Unexpected native runtime"):
                apply(root)
