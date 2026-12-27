import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import urllib.request
import urllib.error
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from host_network import HostNetworkSampler, ENDPOINT, parse_counters, measure
from host_resources import handler_for
from node_agent import router
from http.server import ThreadingHTTPServer


def line(name,rx,tx):
    return f"{name}: {rx} 0 0 0 0 0 0 0 {tx} 0 0 0 0 0 0 0\n"


class NetworkSamplerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.dev=self.root/"net-dev"
        self.sys=self.root/"net-class"
        self.sys.mkdir()
        self.nic=self.sys/"eth0"
        self.nic.symlink_to("../../devices/pci/virtio/net/eth0")
        (self.sys/"eth1").symlink_to("../../devices/platform/net/eth1")
        (self.sys/"docker0").symlink_to("../../devices/virtual/net/docker0")
        (self.sys/"veth1").symlink_to("../../devices/virtual/net/veth1")
        (self.sys/"bond0").symlink_to("../../devices/virtual/net/bond0")
        self.hostref='a'*64
        self.sampler=HostNetworkSampler(self.hostref,self.root,is_mounted=lambda p:True)
        self.stamp=datetime(2026,1,1,12,0,57,tzinfo=timezone.utc)

    def sample(self,t,rx,tx,*,stamp=None):
        self.dev.write_text(line("eth0",rx,tx)+line("eth1",0,0)+line("lo",1000000000,1000000000)+
                            "".join(line(x,1000000000,1000000000) for x in ("docker0","veth1","bond0")))
        return self.sampler.sample(stamp=stamp or self.stamp+timedelta(seconds=t),clock=t)

    def test_directional_rates_peaks_minute_rollover_and_virtual_exclusion(self):
        first=self.sample(0,0,0)
        assert [p["name"] for p in first["current"]]==["eth0","eth1"]
        assert first["current"][0]["rx_mbps"] is None
        second=self.sample(1,1000000,500000)
        self.assertEqual(second["current"][0]["rx_mbps"],8)
        self.assertEqual(second["current"][0]["tx_mbps"],4)
        third=self.sample(2,1250000,1500000)
        peaks=third["minutes"][0]["interfaces"][0]
        self.assertEqual((peaks["rx_peak_mbps"],peaks["tx_peak_mbps"]),(8,8))
        new=self.sample(3,1250000,1500000)
        self.assertEqual(new["current"][0]["rx_mbps"],0)
        self.assertEqual(new["minutes"][0]["interfaces"][0]["rx_peak_mbps"],8)
        self.assertEqual(new["minutes"][1]["interfaces"][0]["rx_peak_mbps"],0)
        self.assertEqual(new["minutes"][1]["bucket"],"2026-01-01T12:01:00+00:00")

    def test_clock_reset_mount_missing_and_reappearance(self):
        self.sample(0,100,100)
        self.assertIsNone(self.sample(1,99,999)["current"][0]["rx_mbps"])
        # 2 second interval divides by real elapsed time.
        self.assertEqual(self.sample(3,1000099,1000999)["current"][0]["rx_mbps"],4)
        self.assertIsNone(self.sample(10,1000100,1001000)["current"][0]["rx_mbps"])
        old=self.nic
        old.unlink()
        old.symlink_to("../../devices/pci/different/net/eth0")
        self.assertIsNone(self.sample(11,9999999,9999999)["current"][0]["rx_mbps"])
        self.sampler.is_mounted=lambda p:p.name!="net-dev"
        self.assertEqual(self.sample(12,10000000,10000000)["current"],[])
        self.sampler.is_mounted=lambda p:True
        self.assertIsNone(self.sample(13,10000001,10000001)["current"][0]["rx_mbps"])
        backwards=self.sample(14,10000002,10000002,stamp=self.stamp)
        self.assertIsNone(backwards["current"][0]["rx_mbps"])
        self.assertEqual(len(backwards["minutes"]),1)
        self.assertEqual(backwards["minutes"][0]["interfaces"],[])

    def test_bounded_window_and_invalid_counters(self):
        for i in range(10):
            out=self.sample(i*60,0,0)
        self.assertLessEqual(len(out["minutes"]),4)
        self.assertEqual(parse_counters("eth0: -1 0\n"+line("bad",2**64,0)),{})
        self.assertEqual(measure((0,0),(1,1),0),(None,None))
        self.assertLess(len(self.sampler.payload),65536)

    def test_shared_host_monitor_token_only(self):
        self.sample(0,0,0)
        tokens={"one":"a","two":"b"}
        routes={(p,"network"):handler_for(self.sampler,t,ENDPOINT) for p,t in tokens.items()}
        server=ThreadingHTTPServer(("127.0.0.1",0),router(routes))
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            for project,token in tokens.items():
                url=f"http://127.0.0.1:{server.server_port}/projects/{project}{ENDPOINT}"
                good=urllib.request.Request(url,headers={"Authorization":"Bearer "+token})
                payload=json.loads(urllib.request.urlopen(good,timeout=3).read())
                self.assertEqual(payload["host_ref"],self.hostref)
                bad=urllib.request.Request(url,headers={"Authorization":"Bearer wrong"})
                with self.assertRaises(urllib.error.HTTPError) as ex:urllib.request.urlopen(bad,timeout=3)
                self.assertEqual(ex.exception.code,401)
        finally:server.shutdown();server.server_close();thread.join(2)
