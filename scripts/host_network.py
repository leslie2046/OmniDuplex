"""One bounded, read-only sampler per Linux host, never per container or Stage."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import threading
import time

from host_resources import MOUNTS, mounted

ENDPOINT = "/v1/monitor/host-network"
MAX_INTERFACES = 16
MAX_MINUTES = 4
MAX_COUNTER = 2**64 - 1
IFACE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,15}")


def parse_counters(raw):
    counters = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        name, fields = line.split(":", 1)
        name = name.strip()
        if not IFACE_NAME.fullmatch(name) or name == "lo":
            continue
        fields = fields.split()
        if len(fields) != 16:
            continue
        try:
            rx, tx = int(fields[0]), int(fields[8])
        except ValueError:
            continue
        if 0 <= rx <= MAX_COUNTER and 0 <= tx <= MAX_COUNTER:
            counters[name] = (rx, tx)
    return counters


def measure(previous, current, elapsed):
    if previous is None or not 0.1 <= elapsed <= 3 or any(b < a for a, b in zip(previous, current)):
        return None, None
    return tuple(round((b-a)*8/elapsed/1_000_000, 6) for a, b in zip(previous,current))


def interface_identity(path):
    # /sys/class/net entries are symlinks to host sysfs. Reading the link text
    # (not following it into /sys/devices) permits a narrowly scoped bind.
    # Includes PCI, virtio and other hardware-backed NICs; excludes all virtual
    # topology (veth, bridge, VLAN/bond, tunnel). Do not sum parents and members.
    try:
        target = path.readlink().as_posix()
        inode = path.lstat().st_ino
    except OSError:
        return None
    if not target.startswith("../../devices/") or target.startswith("../../devices/virtual/"):
        return None
    ref = hashlib.sha256((path.name + ":" + target).encode()).hexdigest()
    return ref, inode


class HostNetworkSampler:
    def __init__(self, host_ref, root=MOUNTS, is_mounted=mounted):
        self.host_ref = host_ref
        self.root = root
        self.is_mounted = is_mounted
        self.stop = threading.Event()
        self.payload = None
        self.previous = {}
        self.previous_time = None
        self.previous_wall = None
        self.minutes = {}

    def read(self):
        dev, sys = self.root/"net-dev", self.root/"net-class"
        if not self.is_mounted(dev) or not self.is_mounted(sys):
            return {}, False
        try:
            with dev.open() as source:
                raw = source.read(256*1024+1)
            if len(raw)>256*1024:
                return {}, False
            counters = parse_counters(raw)
            candidates = {}
            # Only host counters which also have hardware-backed sysfs evidence.
            for name, counts in sorted(counters.items()):
                identity = interface_identity(sys/name)
                if identity is not None:
                    candidates[name] = (identity, counts)
            truncated = len(candidates)>MAX_INTERFACES
            return dict(list(candidates.items())[:MAX_INTERFACES]), truncated
        except OSError:
            return {}, False

    def sample(self, *, stamp=None, clock=None):
        clock = time.monotonic() if clock is None else clock
        stamp = datetime.now(timezone.utc) if stamp is None else stamp
        bucket = stamp.replace(second=0, microsecond=0)
        if self.previous_wall is not None and stamp < self.previous_wall:
            # Do not join counters/peaks across a backwards UTC clock adjustment.
            self.previous = {}
            self.minutes = {}
            self.previous_time = None
        observed, truncated = self.read()
        elapsed = clock-self.previous_time if self.previous_time is not None else 0
        current = []
        minute = self.minutes.setdefault(bucket, {"bucket": bucket.isoformat(), "sampled_at": stamp.isoformat(), "interfaces": {}})
        minute["sampled_at"] = stamp.isoformat()
        for name, (identity, counters) in observed.items():
            ref, inode = identity
            prior = self.previous.get(name)
            before = prior[1] if prior and prior[0] == identity else None
            rx,tx = measure(before,counters,elapsed)
            current.append(dict(interface_ref=ref,name=name,rx_mbps=rx,tx_mbps=tx))
            if rx is None:
                continue
            peaks = minute["interfaces"]
            # A changed interface can coexist with earlier minute evidence, but
            # the payload remains bounded even under rapid link replacement.
            if ref not in peaks and len(peaks)>=MAX_INTERFACES:
                truncated=True
                continue
            if ref not in peaks:
                peaks[ref]=dict(interface_ref=ref,name=name,rx_peak_mbps=rx,tx_peak_mbps=tx)
            else:
                peak=peaks[ref]
                peak["rx_peak_mbps"]=max(peak["rx_peak_mbps"],rx)
                peak["tx_peak_mbps"]=max(peak["tx_peak_mbps"],tx)
        self.previous = observed
        self.previous_time = clock
        self.previous_wall = stamp
        self.minutes = {k:v for k,v in self.minutes.items()
                        if bucket-timedelta(minutes=MAX_MINUTES-1)<=k<=bucket}
        values = dict(version=1,host_ref=self.host_ref,sampled_at=stamp.isoformat(),truncated=truncated,
                      current=current,minutes=[dict(bucket=m["bucket"],sampled_at=m["sampled_at"],
                      interfaces=list(m["interfaces"].values())) for _,m in sorted(self.minutes.items())])
        self.payload=json.dumps(values,separators=(",",":")).encode()
        return values

    def loop(self):
        while not self.stop.is_set():
            started=time.monotonic()
            self.sample(clock=started)
            self.stop.wait(max(0,1-(time.monotonic()-started)))
