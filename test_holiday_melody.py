"""Local fake clock, Hue resources and write outcomes. No paired client needed."""
import copy
import json
import math
from pathlib import Path
import tempfile
import unittest
import threading
import time
from unittest.mock import patch

import holiday_melody as melody
import hue_agent as hue
import print_signal as sig


IDS = [f"10000000-0000-4000-8000-{i:012d}" for i in range(8)]
NAMES = [f"Test voice {i}" for i in range(8)]


class Bridge:
    _data = staticmethod(hue.Client._data)

    def __init__(self, base):
        self.base = base
        self.now = 0.
        self.ready = {}
        self.writes = []
        self.offline = False
        self.items = {rid: {
            "id": rid, "metadata": {"name": name}, "on": {"on": True},
            "dimming": {"brightness": 6 if i == 0 else 52, "min_dim_level": 1},
            "color_temperature": {"mirek_valid": True, "mirek": 370},
            "color": {"xy": {"x": .42, "y": .39}, "gamut": {
                "red": {"x": .7, "y": .3}, "green": {"x": .2, "y": .7},
                "blue": {"x": .1, "y": .1}}},
        } for i, (rid, name) in enumerate(zip(IDS, NAMES))}

    def sleep(self, seconds):
        self.now += seconds

    def resources(self, kind):
        assert kind == "light"
        return copy.deepcopy(list(self.items.values()))

    def request(self, method, path):
        assert method == "GET" and path.startswith("/clip/v2/resource/light/")
        rid = path.split("/")[-1]
        assert self.now >= self.ready.get(rid, 0), "checked ownership mid-transition"
        if self.offline:
            raise hue.HueError("disconnected")
        return {"data": [copy.deepcopy(self.items[rid])]}

    def update(self, kind, rid, payload):
        assert kind == "light" and rid in IDS[:7]
        with sig.effect_lock(self.base) as acquired:
            assert not acquired, "write outside the effect lock"
        journal = sig.load_json(self.base / sig.HOLIDAY_JOURNAL, [])
        entry = next(e for e in journal if e["id"] == rid)
        duration = payload["dynamics"]["duration"]
        assert duration >= 2000
        if duration == melody.FADE_MS:
            assert entry["expected"] == {k: v for k, v in payload.items() if k != "dynamics"}
        self.ready[rid] = self.now + duration / 1000
        self.writes.append((rid, copy.deepcopy(payload)))
        item = self.items[rid]
        if not payload["on"]["on"] and payload.get("dimming", {}).get("brightness", 0) > 20:
            assert not item["on"]["on"], "bright remembered level restored while lit"
        item["on"].update(payload["on"])
        item["dimming"].update(payload.get("dimming", {"brightness": 0}))
        if "color" in payload:
            xy = copy.deepcopy(payload["color"]["xy"])
            if duration == melody.FADE_MS:
                xy["x"] += .001  # Bridge quantization is not a manual edit.
            item["color"]["xy"] = xy
            item["color_temperature"]["mirek_valid"] = False
        if "color_temperature" in payload:
            item["color_temperature"].update(payload["color_temperature"], mirek_valid=True)


class MelodyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.journal = self.base / sig.HOLIDAY_JOURNAL
        self.bridge = Bridge(self.base)
        self.items = self.bridge.items

    def call(self, *options, selectors=NAMES[:7], sleep=None):
        argv = [x for name in selectors for x in ("--light", name)] + list(options)
        return melody.run(melody.parser().parse_args(argv), client=self.bridge, base=self.base,
                          clock=lambda: self.bridge.now, sleep=sleep or self.bridge.sleep)

    def test_smooth_period_and_seven_phases(self):
        self.assertEqual(len({melody.palette(0, i) for i in range(7)}), 7)
        for i in range(7):
            for t in range(0, int(melody.PERIOD), 5):
                xy = melody.palette(t, i)
                self.assertLess(math.dist(xy, melody.palette(t + melody.PERIOD, i)), 1e-12)
                self.assertLess(math.dist(xy, melody.palette(t + melody.FRAME, i)), .06)
                self.assertTrue(0 < xy[0] < 1 and 0 < xy[1] < 1 and sum(xy) < 1)
                self.assertGreater(math.dist(xy,(.3127,.3290)),.07)
        for i in range(7):
            cycle=melody.ambient._COOL if i%2 else melody.ambient._WARM
            delay=(6-i)*melody.ambient._BEAT if i%2 else i*melody.ambient._BEAT
            for t in (delay,delay+cycle/2):
                self.assertLess(math.dist(melody.palette(t-.01,i),melody.palette(t+.01,i)),1e-8)
        for t in range(0,int(melody.PERIOD),5):
            values=[melody.palette(t,i) for i in range(7)]
            self.assertGreater(min(math.dist(a,b) for i,a in enumerate(values) for b in values[i+1:]),.04)

    def test_welcome_distinct_and_bounded(self):
        plan = self.call("--preset", "welcome")
        self.assertEqual((plan["preset"], plan["duration_seconds"], plan["period_seconds"]), ("welcome",20,None))
        self.assertNotEqual(melody.welcome_palette(10,0),melody.welcome_palette(10,6))
        self.assertNotEqual(melody.welcome_palette(10,0),melody.palette(10,0))
        for i in range(7):
            self.assertEqual(melody.welcome_palette(30,i),melody.welcome_palette(15,i))
        for beat in range(4):
            colors=[melody.welcome_palette(beat*5,i) for i in range(7)]
            self.assertEqual(colors.count(melody.bouquet._RASPBERRY),1)
            self.assertEqual(colors[beat],melody.bouquet._RASPBERRY)
        for t in range(20):
            for i in range(7):
                x,y=melody.welcome_palette(t,i)
                self.assertTrue(x>0 and y>0 and x+y<1)
        with self.assertRaises(melody.MelodyError):
            self.call("--preset", "welcome", "--minutes", "2")
        actual = self.call("--apply", "--preset", "welcome")
        self.assertEqual((actual["status"],actual["verified"]),("expired",7))
        self.assertEqual(len([p for _,p in self.bridge.writes if p["dynamics"]["duration"]==melody.FADE_MS]),28)
        self.assertTrue(all(not p["on"]["on"] or p["dimming"]["brightness"]<=20 for _,p in self.bridge.writes[:28]))

    def test_realistic_delayed_quantization_and_restore(self):
        request=self.bridge.request
        # All seven finish later than advertised; early reads through the
        # transition are neither successful ownership nor an external edit.
        def delayed(method,path):
            value=request(method,path); rid=path.split("/")[-1]
            end=self.bridge.ready.get(rid,0)
            if end and self.bridge.now < end+1.0:
                item=value["data"][0]
                if not item["color_temperature"].get("mirek_valid"):
                    item["color"]["xy"]["x"]+=.025
                else:
                    item["color_temperature"]["mirek"]+=12
            return value
        baseline=[sig.snapshot(v) for v in self.items.values()]
        with patch.object(self.bridge,"request",delayed):
            result=self.call("--apply","--minutes",".2")
        self.assertEqual((result["verified"],result["external_change"],result["pending"]),(7,0,0))
        self.assertEqual([sig.snapshot(v) for v in self.items.values()],baseline)

    def test_priority_actual_shared_lock_handoff_and_receipt(self):
        lease=melody.EffectLease(self.base); self.assertTrue(lease.acquire())
        session="unit-ambient"
        sig.atomic_json(self.base/sig.AMBIENT_SESSION,{"token":session,"expiry":sig.utc_now().timestamp()+40})
        sig.atomic_json(self.journal,[{"placeholder":"ambient baseline retained"}])
        printer=self.base/sig.PRINT_JOURNAL
        completion=sig.Completion("unit-job",sig.utc_now(),("FF0000",))
        results=[]
        calls=[]
        def cue(*args,**kwargs):
            with sig.effect_lock(self.base) as acquired: self.assertFalse(acquired)
            self.assertTrue(sig.holiday_pending(self.base))
            self.assertEqual(sig.marker(self.base,sig.PRIORITY_REQUEST),sig.marker(self.base,sig.PRIORITY_YIELD))
            calls.append(True)
            kwargs["handoff_receipt"][IDS[0]]={"before":{"a":1},"after":{"a":2}}
            return "signaled"
        def printer_worker():
            results.append(sig.signal(None,IDS[:4],completion,printer,allow=lambda *a,**k:True,sleeper=lambda _:time.sleep(.02)))
        try:
            with patch.object(sig,"_signal_locked",cue):
                thread=threading.Thread(target=printer_worker,daemon=True);thread.start()
                for _ in range(100):
                    if sig.marker(self.base,sig.PRIORITY_REQUEST):break
                    time.sleep(.01)
                self.assertTrue(sig.marker(self.base,sig.PRIORITY_REQUEST))
                receipt=melody.priority_checkpoint(lease,session,lambda _:time.sleep(.02))
                thread.join(3)
                self.assertFalse(thread.is_alive())
            self.assertEqual(results,["signaled"]); self.assertEqual(calls,[True]); self.assertTrue(lease.acquired)
            self.assertEqual(receipt,{IDS[0]:{"before":{"a":1},"after":{"a":2}}})
            self.assertTrue(sig.holiday_pending(self.base))
            self.assertFalse(sig.marker(self.base,sig.PRIORITY_REQUEST));self.assertFalse(sig.marker(self.base,sig.PRIORITY_YIELD))
            self.assertFalse(sig.marker(self.base,sig.PRIORITY_RESULT))
        finally: lease.release()

    def test_priority_never_request_quiet_stale_or_welcome(self):
        lease=melody.EffectLease(self.base); self.assertTrue(lease.acquire())
        try:
            now=sig.utc_now(); printer=self.base/sig.PRINT_JOURNAL
            sig.atomic_json(self.base/sig.AMBIENT_SESSION,{"token":"unit","expiry":now.timestamp()+20})
            result=sig.signal(None,IDS[:4],sig.Completion("job",now,()),printer,allow=lambda *a,**k:False)
            self.assertEqual(result,"suppressed")
            self.assertFalse(sig.marker(self.base,sig.PRIORITY_REQUEST))
            (self.base/sig.AMBIENT_SESSION).unlink()
            result=sig.signal(None,IDS[:4],sig.Completion("job2",now,()),printer,allow=lambda *a,**k:True)
            self.assertEqual(result,"suppressed_busy")
            self.assertFalse(sig.marker(self.base,sig.PRIORITY_REQUEST))
        finally: lease.release()

    def test_exact_distinct_seven_and_read_only_preview(self):
        for invalid in (NAMES[:6], NAMES, NAMES[:6]+[NAMES[0]], NAMES[:6]+[IDS[0]],
                        NAMES[:6]+["Test voice"], NAMES[:6]+[" "]):
            with self.assertRaises(hue.HueError):
                self.call("--apply", selectors=invalid)
        plan = self.call(selectors=[IDS[0]] + NAMES[1:7])
        self.assertEqual((plan["status"], plan["minutes"]), ("dry-run", 20))
        self.assertFalse(any(s in json.dumps(plan) for s in IDS + NAMES))
        self.assertEqual(list(self.base.iterdir()), [self.base / "hue-effect.lock"])
        self.assertEqual(self.bridge.writes, [])
        self.items[IDS[7]]["metadata"]["name"] = NAMES[3]
        with self.assertRaises(hue.HueError):
            self.call()

    def test_preflight_and_duration_limits(self):
        for value in ("0", "-1", "nan", "inf", "61"):
            with self.assertRaises(melody.MelodyError):
                self.call("--apply", "--minutes", value)
        self.items[IDS[6]]["dimming"]["min_dim_level"] = 21
        with self.assertRaises(melody.MelodyError):
            self.call("--apply")
        self.assertFalse(self.bridge.writes)

    def test_cap_stable_frames_expiry_and_restoration(self):
        self.items[IDS[6]]["on"]["on"] = False
        self.items[IDS[2]]["color_temperature"]["mirek_valid"] = False
        original = [sig.snapshot(r) for r in self.items.values()]
        result = self.call("--apply", "--minutes", ".18")  # Beats at 0, 5, 10 s.
        self.assertEqual((result["status"], result["verified"]), ("expired", 6))
        self.assertEqual([rid for rid, _ in self.bridge.writes], IDS[:6]*4)
        levels = [p["dimming"]["brightness"] for _, p in self.bridge.writes[:18]]
        self.assertEqual(levels, ([6] + [15]*5)*3)
        self.assertEqual([sig.snapshot(r) for r in self.items.values()], original)
        self.assertEqual(sig.load_json(self.journal, None), [])

    def test_opt_in_off_hidden_and_bright_remembered_levels(self):
        for rid in IDS[5:7]:
            self.items[rid]["on"]["on"] = False
        self.items[IDS[5]]["dimming"]["brightness"] = 0
        result = self.call("--apply", "--allow-off", "--minutes", ".05")
        self.assertEqual(result["hidden_level_unverified"], 1)
        self.assertEqual(result["verified"], 6)
        self.assertTrue(all(p["dimming"]["brightness"] <= 20 for _, p in self.bridge.writes[:7]))
        self.assertFalse(any(self.items[r]["on"]["on"] for r in IDS[5:7]))

    def test_manual_changes_during_and_after_fade_never_rejoin(self):
        def manual(seconds):
            self.bridge.sleep(seconds)
            if self.bridge.now == melody.SETTLE:
                self.items[IDS[0]]["on"]["on"] = False
                self.items[IDS[2]]["effects"] = {"status": "candle"}
            if self.bridge.now == melody.FRAME:
                e = sig.load_json(self.journal, [])[0]
                self.assertNotEqual(e["expected"], e["expected_observed"])
                # Smaller than command tolerance, but not the observed fingerprint.
                self.items[IDS[1]]["color"]["xy"]["x"] += .0001
        result = self.call("--apply", "--minutes", ".2", sleep=manual)
        self.assertEqual(result["external_change"], 3)
        for rid in IDS[:3]:
            self.assertEqual(sum(r == rid for r, _ in self.bridge.writes), 1)
        self.assertFalse(self.items[IDS[0]]["on"]["on"])
        self.assertEqual(result["verified"], 4)

    def test_marker_only_and_stop_mid_transition(self):
        def request_stop(seconds):
            self.bridge.sleep(seconds)
            if self.bridge.now == melody.SETTLE:
                with patch.object(hue, "load_config", side_effect=AssertionError):
                    melody.run(melody.parser().parse_args(["--stop"]), base=self.base)
                self.assertTrue((self.base / melody.STOP).exists())
        result = self.call("--apply", sleep=request_stop)
        self.assertEqual((result["status"], result["verified"]), ("stopped", 7))
        self.assertEqual(len(self.bridge.writes), 14)
        self.assertFalse((self.base / melody.STOP).exists())

    def test_ctrl_c_waits_for_settlement(self):
        def interrupt(seconds):
            if not self.bridge.now:
                self.bridge.sleep(.1)
                raise KeyboardInterrupt
            self.bridge.sleep(seconds)
        result = self.call("--apply", sleep=interrupt)
        self.assertEqual((result["status"], result["verified"]), ("interrupted", 7))

    def test_uncertain_put_strands_then_recovers_only_authorized_ids(self):
        update = self.bridge.update

        def lost(*args):
            update(*args)
            self.bridge.offline = True
            raise hue.HueError("lost reply")

        with patch.object(self.bridge, "update", lost), self.assertRaises(hue.HueError):
            self.call("--apply")
        self.assertEqual(len(sig.load_json(self.journal, [])), 1)
        self.bridge.offline = False
        with self.assertRaises(melody.MelodyError):
            self.call("--apply")
        with self.assertRaises(melody.MelodyError):
            self.call("--recover", selectors=NAMES[1:])
        self.assertEqual(self.call("--recover")["verified"], 1)
        self.assertEqual(sig.load_json(self.journal, None), [])
        self.assertEqual(len(self.bridge.writes), 2)

    def test_interrupted_replacement_preserves_previous_fingerprint(self):
        update = self.bridge.update

        def lost(kind, rid, payload):
            if (rid == IDS[2] and self.bridge.now >= melody.FRAME
                    and payload["dynamics"]["duration"] == melody.FADE_MS):
                raise hue.HueError("not delivered")
            update(kind, rid, payload)

        with patch.object(self.bridge, "update", lost), self.assertRaises(hue.HueError):
            self.call("--apply")
        self.assertTrue(all(r["color_temperature"]["mirek_valid"] for r in self.items.values()))
        self.assertEqual(sig.load_json(self.journal, None), [])

    def test_lock_suppresses_writes_and_completion_is_consumed(self):
        now = sig.utc_now()
        detector = sig.Detector()
        running = {"job_id": "abc-12345", "gcode_state": "RUNNING"}
        finished = {**running, "gcode_state": "FINISH"}
        detector.observe(running, now)
        completion = detector.observe(finished, now)
        history = self.base / "history.json"
        printer = self.base / sig.PRINT_JOURNAL
        sig.atomic_json(printer, [{"id": IDS[0]}])
        with sig.effect_lock(self.base) as acquired:
            self.assertTrue(acquired)
            sig.mark_history(history, [], completion, "committed")
            self.assertEqual(sig.signal(None, IDS[:4], completion, printer), "suppressed_busy")
            self.assertEqual(sig.recover(None, printer, IDS[:4]), 1)
            for mode in ("--apply", "--recover"):
                with self.assertRaises(melody.MelodyError):
                    self.call(mode)
        for d in (detector, sig.Detector(seen={e["job_hash"] for e in sig.load_json(history, [])})):
            d.observe(running, now)
            self.assertIsNone(d.observe(finished, now))
        with self.assertRaises(melody.MelodyError):  # A stranded printer restore also blocks play.
            self.call("--apply")
        self.assertFalse(self.bridge.writes)


if __name__ == "__main__":
    unittest.main()
