"""Acknowledge explicitly supported live output configuration in Native."""
from omniduplex_native.patch_streaming_asr import edit

ACK = "omniduplex_console_output_updates"
RUNTIME = "_console_output_updates"
METADATA_ID = "omniduplex_console_output_id"


def patch():
    edit("vllm_omni.engine.duplex.session.engine_session", [(
        "        realtime_tool_choice = extra_body.get(\"realtime_tool_choice\")\n",
        """        from omniduplex_native.patch_console_output_modes import ACK, RUNTIME
        if self.runtime_config.get(RUNTIME) is True:
            payload[ACK] = True
        realtime_tool_choice = extra_body.get("realtime_tool_choice")
""",
    )])


if __name__ == "__main__":
    patch()
