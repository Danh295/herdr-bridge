"""Manual check for ticket 04 (run it from a terminal in the herdr session you want to test):

    python3 -m tests.live.manual_resize_check

Creates a throwaway `test-bridge-*` workspace running the fake agent, runs the bridge limited to
that workspace (so only the throwaway pane is mirrored and anchored), and prints every
`layout.updated` for it, the anchor's size and the fake agent's own size as they change.
Now resize your terminal window, zoom the throwaway pane (herdr's zoom key), split it, unzoom...
and watch whether the agent's size lands on the pane's inner size. Ctrl-C cleans everything up.
"""
import json
import os
import signal
import socket
import tempfile
import threading
import time
import unittest

from herdr_bridge.bridge import Bridge
from herdr_bridge.core_adapter import HcConnect
from herdr_bridge.herdr_adapter import HerdrSocket
from tests.live.harness import ThrowawayWorkspace


def stamp():
    return time.strftime("%H:%M:%S")


class Manual(unittest.TestCase):
    def runTest(self):
        os.environ["HERDR_PLUGIN_STATE_DIR"] = tempfile.mkdtemp(prefix="hb")
        ws = ThrowawayWorkspace(self)
        herdr = HerdrSocket(ws.herdr.socket_path, workspace_id=ws.workspace_id)
        core = HcConnect(ws.herdr.socket_path)
        self.addCleanup(core.close)
        bridge = Bridge(herdr, core)
        threading.Thread(target=bridge.run, daemon=True).start()
        self.addCleanup(self.remove_mirrors, bridge, core)
        self.addCleanup(bridge.stop)

        threading.Thread(target=self.print_layouts, args=(ws,), daemon=True).start()
        print(f"[{stamp()}] throwaway workspace {ws.label} ({ws.workspace_id}), pane {ws.pane_id}")
        print("Resize this terminal window, zoom/unzoom and split the throwaway pane. Ctrl-C to end.\n")
        last = None
        while True:
            time.sleep(1)
            t = bridge.tracked.get(ws.pane_id)
            try:
                now = (t.size if t else None, ws.reported_size())
            except Exception:
                continue
            if now != last:
                last = now
                anchor = f"{t.size.cols}x{t.size.rows}" if t else "-"
                print(f"[{stamp()}] anchor holds {anchor}; fake agent reports "
                      f"{now[1][0]}x{now[1][1]} (cols x rows)", flush=True)

    @staticmethod
    def remove_mirrors(bridge, core):
        for t in list(bridge.tracked.values()):
            try:
                core.stop_anchor(t.address)
                core.remove_mirror(t.address)
            except Exception:
                pass

    @staticmethod
    def print_layouts(ws):
        s = socket.socket(socket.AF_UNIX)
        s.connect(ws.herdr.socket_path)
        s.sendall((json.dumps({"id": "m", "method": "events.subscribe", "params": {
            "subscriptions": [{"type": "layout.updated"}]}}) + "\n").encode())
        f = s.makefile("rb")
        f.readline()
        for line in f:
            layout = json.loads(line).get("data", {}).get("layout", {})
            if layout.get("workspace_id") != ws.workspace_id:
                continue
            rects = {p["pane_id"]: f"{p['rect']['width']}x{p['rect']['height']}"
                     for p in layout.get("panes", [])}
            print(f"[{stamp()}] layout.updated zoomed={layout.get('zoomed')} "
                  f"area={layout.get('area', {}).get('width')}x{layout.get('area', {}).get('height')} "
                  f"rects={rects}", flush=True)


if __name__ == "__main__":
    def _stop(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _stop)  # also ends cleanly when run in the background
    signal.signal(signal.SIGINT, _stop)
    case = Manual()
    try:
        case.runTest()
    except KeyboardInterrupt:
        pass
    finally:
        case.doCleanups()
    print("\ncleaned up")
