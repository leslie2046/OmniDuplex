"""Install the read-only StagePool observer into the pinned API server."""
from omniduplex_native.patch_api_stage import edit


def patch():
    edit("vllm_omni.entrypoints.openai.api_server", [
        ("        await omni_init_app_state(engine_client, app.state, args)\n",
         "        await omni_init_app_state(engine_client, app.state, args)\n"
         "        if os.getenv(\"OMNI_STAGE_READINESS_ENABLED\") == \"1\":\n"
         "            from omniduplex_native.stage_readiness import install\n"
         "            install(app)\n"
         "        if os.getenv(\"OMNI_ASR_API_ENABLED\") == \"1\":\n"
         "            from omniduplex_native.api_asr_probe import install as install_asr_probe\n"
         "            install_asr_probe(app)\n"),
    ])


if __name__ == "__main__":
    patch()
