#!/bin/sh
# Isolated CPU lab. Two underlay networks, three IPC/network namespaces and
# three short-lived WireGuard keys. Never join a running deployment or publish ports.
set -eu
cd "$(dirname "$0")/.."
[ "$#" -ge 1 ] && [ "$#" -le 2 ] || { echo "usage: $0 NATIVE_IMAGE [path-to-wg]" >&2; exit 2; }
image=$(docker image inspect --format '{{.Id}}' "$1")
wg=${2:-$(command -v wg || :)}
[ -x "$wg" ] || { echo 'Install wireguard-tools or pass the wg executable' >&2; exit 2; }
wg=$(realpath "$wg")
lab=$(mktemp -d)
prefix="od-net-$(basename "$lab" | tr '[:upper:]' '[:lower:]')"
ids=
networks=
cleanup() {
    for id in $ids; do docker rm -f -v "$id" >/dev/null || :; done
    for net in $networks; do docker network rm "$net" >/dev/null || :; done
    rm -f "$lab/cluster.json"
    rmdir "$lab"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
python3 - "$lab/cluster.json" <<'PY'
import json, sys
from pathlib import Path
data = json.loads(Path("deploy/native/cluster-example/cluster.json").read_text())
# Exercise all remote edges, including a second ASR and Thinker.
cascade = data["pipelines"]["cascade"]["workers"]
cascade["gate"]["node"] = "b"
cascade["voice"]["node"] = "c"
cascade["ear-two"] = dict(cascade["ear"], node="c")
mini = data["pipelines"]["minicpm-o"]["workers"]
mini["brain-two"] = dict(mini["brain"], node="c")
Path(sys.argv[1]).write_text(json.dumps(data))
PY
for peer in b c; do
    net=$(docker network create --internal "$prefix-$peer")
    networks="$networks $net"
done
for node in a b c; do
    net=$node
    [ "$node" != a ] || net=b
    id=$(docker create --name "$prefix-$node" --network "$prefix-$net" --cap-add NET_ADMIN \
        --security-opt no-new-privileges --ipc private --tmpfs /run --tmpfs /tmp:exec \
        --mount "type=bind,source=$wg,target=/usr/bin/wg,readonly" \
        --mount "type=bind,source=$lab,target=/etc/omniduplex,readonly" \
        --mount "type=bind,source=$PWD/tests/cluster_transport.py,target=/lab.py,readonly" \
        --mount "type=bind,source=$PWD/deploy/native/cascade_judge_9b.yaml,target=/cascade.yaml,readonly" \
        --mount "type=bind,source=$PWD/deploy/native/minicpmo.yaml,target=/minicpm-o.yaml,readonly" \
        -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -e OMP_NUM_THREADS=1 \
        --entrypoint sleep "$image" 900)
    ids="$ids $id"
    docker start "$id" >/dev/null
    if [ "$node" = a ]; then docker network connect "$prefix-c" "$id"; fi
    case "$node" in a) ip=1 ;; b) ip=2 ;; c) ip=3 ;; esac
    docker exec "$id" sh -ec '
        umask 077
        wg genkey > /run/key
        ip link add wg0 type wireguard
        ip address add "10.78.0.$1/32" dev wg0
        wg set wg0 private-key /run/key listen-port 51111
        rm /run/key
        ip link set wg0 up
    ' sh "$ip"
done
head="$prefix-a"
pub=$(docker exec "$head" wg show wg0 public-key)
for peer in b c; do
    case "$peer" in b) ip=2 ;; c) ip=3 ;; esac
    endpoint=$(docker inspect --format "{{(index .NetworkSettings.Networks \"$prefix-$peer\").IPAddress}}" "$head")
    key=$(docker exec "$prefix-$peer" wg show wg0 public-key)
    docker exec "$head" wg set wg0 peer "$key" allowed-ips "10.78.0.$ip/32"
    docker exec "$head" ip route add "10.78.0.$ip/32" dev wg0
    docker exec "$prefix-$peer" wg set wg0 peer "$pub" allowed-ips 10.78.0.1/32 endpoint "$endpoint:51111"
    docker exec "$prefix-$peer" ip route add 10.78.0.1/32 dev wg0
done
docker exec "$head" python /lab.py a &
ha=$!
docker exec "$prefix-b" python /lab.py b &
wb=$!
docker exec "$prefix-c" python /lab.py c &
wc=$!
for pid in "$ha" "$wb" "$wc"; do wait "$pid" || exit 1; done
