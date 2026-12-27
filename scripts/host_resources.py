"""Read exclusively explicit host bind mounts, not container resource totals."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler

MOUNTS = Path("/run/host-resources")
ENDPOINT = "/v1/monitor/host-resources"


def mounted(path):
    try:
        return any(line.split()[4] == str(path) for line in Path("/proc/self/mountinfo").read_text().splitlines())
    except (OSError, IndexError):
        return False


def cpu_delta(previous, current):
    if previous is None or len(previous) != len(current) or any(b < a for a, b in zip(previous, current)):
        return None
    delta = [b-a for a,b in zip(previous,current)]
    total = sum(delta)
    return round(100*(total-delta[3]-delta[4])/total, 1) if total else None


class HostSampler:
    def __init__(self, state, interval, root=MOUNTS, is_mounted=mounted):
        self.root, self.is_mounted, self.interval = root, is_mounted, interval
        self.stop = threading.Event()
        self.payload = None
        self.previous = None
        identity = state / "host-monitor-id"
        try:
            nonce = identity.read_text().strip()
        except FileNotFoundError:
            nonce = secrets.token_hex(32)
            with identity.open("x") as out:
                out.write(nonce)
        if len(nonce) != 64 or any(c not in "0123456789abcdef" for c in nonce):
            raise ValueError("Invalid host monitor identity")
        self.host_ref = hashlib.sha256((nonce+":"+os.environ.get("NODE_AGENT_HOST_HASH","")).encode()).hexdigest()

    def read(self, name):
        path = self.root / name
        if not self.is_mounted(path):
            raise OSError("Host bind not mounted")
        return path.read_text()

    def sample(self):
        values = dict(version=1,host_ref=self.host_ref,sampled_at=datetime.now(timezone.utc).isoformat(),
                      cpu_percent=None,cpu_threads=None,cpu_cores=None,memory_total_bytes=None,memory_used_bytes=None,
                      storage_total_bytes=None,storage_used_bytes=None)
        try:
            lines=self.read("stat").splitlines()
            fields=next(l for l in lines if l.startswith("cpu ")).split()[1:9]
            current=tuple(int(v) for v in fields)
            if len(current)!=8 or any(v<0 for v in current):
                raise ValueError("Invalid CPU counters")
            values["cpu_percent"]=cpu_delta(self.previous,current)
            self.previous=current
            values["cpu_threads"]=sum(l.split()[0][3:].isdigit() for l in lines if l.startswith("cpu")) or None
        except (OSError,ValueError,StopIteration,IndexError):
            self.previous=None
        try:
            # A unique socket/core pair is evidence of a physical core; do not
            # infer core count from threads when topology is not reported.
            blocks=[dict(line.split(":",1) for line in block.splitlines() if ":" in line)
                    for block in self.read("cpuinfo").strip().split("\n\n")]
            pairs=[]
            for block in blocks:
                values_by_key={k.strip():v.strip() for k,v in block.items()}
                if "processor" in values_by_key:
                    pairs.append((values_by_key["physical id"],values_by_key["core id"]))
            if pairs and len(pairs)==values["cpu_threads"]:values["cpu_cores"]=len(set(pairs))
        except (OSError,ValueError,KeyError):
            pass
        try:
            fields={}
            for line in self.read("meminfo").splitlines():
                key,val=line.split(":",1)
                if key in ("MemTotal","MemAvailable"):
                    amount,unit=val.split()
                    if unit!="kB":raise ValueError("Unexpected memory unit")
                    fields[key]=int(amount)*1024
            total,available=fields["MemTotal"],fields["MemAvailable"]
            if not 0<=available<=total or total<=0:raise ValueError("Invalid memory metrics")
            values.update(memory_total_bytes=total,memory_used_bytes=total-available)
        except (OSError,ValueError,KeyError):
            pass
        try:
            path=self.root/"storage"
            if os.environ.get("NODE_AGENT_STORAGE_ENABLED")=="1" and self.is_mounted(path) and path.is_dir():
                fs=os.statvfs(path)
                total=fs.f_blocks*fs.f_frsize
                used=(fs.f_blocks-fs.f_bfree)*fs.f_frsize
                if total>0 and 0<=used<=total:
                    values.update(storage_total_bytes=total,storage_used_bytes=used)
        except OSError:
            pass
        self.payload=json.dumps(values,separators=(",",":")).encode()
        return values

    def loop(self):
        while not self.stop.is_set():
            self.sample()
            self.stop.wait(self.interval)


def handler_for(sampler, token, endpoint=ENDPOINT):
    expected=("Bearer "+token).encode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*_):pass
        def do_GET(self):
            if self.path!=endpoint:
                self.send_error(404);return
            headers=self.headers.get_all("Authorization") or []
            if len(headers)!=1 or not secrets.compare_digest(headers[0].encode(),expected):
                self.send_error(401);return
            data=sampler.payload
            if data is None:
                self.send_error(503);return
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(data)
    return Handler
