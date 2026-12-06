# AURA 2.0 on a single L20 (experimental)

Upstream image: `vllm/vllm-omni:nightly-ec4b3cb5021a84a44b9f28757136262b78b43d4f`. This revision contains AURA_v2 and the orchestrator-fed ASR token delivery fix. The v0.34.0 image does not support AURA_v2. Deployment uses the official BF16 checkpoint and a reduced 8192-token context. GPU budgets 0.14/0.55/0.12/0.12 are initial estimates, not measured L20 qualification.

```sh
sh scripts/aura-v2.sh prepare
WEB_BIND=0.0.0.0 sh scripts/aura-v2.sh start
sh scripts/aura-v2.sh logs
```

Use WEB_BIND=127.0.0.1 (default) unless public binding is intentional. Existing .env cache, ports and GPU selection are reused. The old Compose project is stopped, not removed; do not use docker compose down or force-recreate on it. Roll back with `sh scripts/aura-v2.sh rollback`. If startup fails after Compose accepts the container, run rollback manually.

Refresh browser after health and warmup. Smart Turn uses the existing server-side semantic_vad configuration; actual compatibility on v2 must be tested. Tools are not wired into this WebUI. The model uses CC BY-NC 4.0; commercial deployment needs separate authorization.

Upstream: https://github.com/vllm-project/vllm-omni/blob/ec4b3cb5021a84a44b9f28757136262b78b43d4f/vllm_omni/deploy/aura_omni_v2.yaml
