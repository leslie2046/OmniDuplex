#!/bin/sh
# Exercise the actual nginx image and its official envsubst entrypoint.
# No model, external upstream or GPU is started. All requests are loopback.
set -eu
cd "$(dirname "$0")/.."
image=nginx:1.28-alpine

for asr_size in 0.6B 1.7B; do
  for tts_size in 0.6B 1.7B; do
    docker run --rm --network none \
      -e WEB_BIND=127.0.0.1 -e WEB_PORT=18081 -e OMNI_PORT=8090 \
      -e OMNI_STAGE_PROFILE=cascade_judge_9b \
      -e OMNI_STAGE_MODEL="Qwen/Qwen3-ASR-$asr_size" \
      -e OMNI_LOCAL_TTS_MODEL="Qwen/Qwen3-TTS-12Hz-$tts_size-CustomVoice" \
      -e 'NGINX_ENVSUBST_FILTER=^(WEB_BIND|WEB_PORT|OMNI_PORT|OMNI_STAGE_MODEL|OMNI_STAGE_PROFILE|OMNI_LOCAL_TTS_MODEL)$' \
      -v "$PWD/deploy/native/nginx-stages.conf.template:/etc/nginx/templates/default.conf.template:ro" \
      --entrypoint sh "$image" -ec '
        cat >/etc/nginx/conf.d/loopback-fixture.conf <<EOF
server {
  listen 127.0.0.1:8090;
  location = /health { return 200 health; }
  location = /v1/models { return 200 models; }
  location = /v1/realtime { return 200 realtime; }
}
EOF
        /docker-entrypoint.sh nginx -t
        nginx
        trap "nginx -s stop" 0
        expected="$(printf "{\"backend\":\"nativecascade\",\"model\":\"%s\",\"tts_model\":\"%s\",\"judge\":true}" "$OMNI_STAGE_MODEL" "$OMNI_LOCAL_TTS_MODEL")"
        actual="$(wget -q -O - http://127.0.0.1:18081/native-profile.json)"
        [ "$actual" = "$expected" ]
        # The isolated loopback fixture checks unchanged proxy routes.
        [ "$(wget -q -O - http://127.0.0.1:18081/health)" = health ]
        [ "$(wget -q -O - http://127.0.0.1:18081/v1/models)" = models ]
        [ "$(wget -q -O - http://127.0.0.1:18081/v1/realtime)" = realtime ]
        [ "$(wget -q -O - http://127.0.0.1:18081/e2e/v1/realtime?model=fixture)" = realtime ]
      '
  done
done
# These two services use separate static configs. Validate their parsers too;
# no actual Pipecat or MiniCPM-o model/backend is needed.
docker run --rm --network none --add-host omni:127.0.0.1 \
  -v "$PWD/deploy/native/nginx.conf:/etc/nginx/conf.d/default.conf:ro" \
  "$image" nginx -t
docker run --rm --network none \
  -v "$PWD/deploy/nginx-pipecat.conf:/etc/nginx/conf.d/default.conf:ro" \
  "$image" nginx -t
