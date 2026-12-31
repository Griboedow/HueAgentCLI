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

from hue_agent_cli.effects import holiday_melody as melody
from hue_agent_cli import hue_agent as hue
from hue_agent_cli.printer import print_signal as sig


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
        assert 350<=duration<=melody.RESTORE_MS
        if duration != melody.RESTORE_MS:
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
            if duration != melody.RESTORE_MS:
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
        notes=[p for _,p in self.bridge.writes if p["dynamics"]["duration"]==melody.score.FADE_MS]
        self.assertGreater(len(notes),14)
        self.assertTrue(all(p["on"]["on"] and p["dimming"]["brightness"]<=15 for p in notes))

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

    def test_dynamic_score_both_fixtures_and_never_dark(self):
        for preset,limit in (("ambient",melody.score.PERIOD_BEATS),("welcome",melody.score.WELCOME_BEATS)):
            frames=[melody.score.frame(i,preset) for i in range(limit)]
            for f in frames:
                self.assertEqual(len(f),7)
                self.assertTrue(all(0<x<1 and 0<y<1 and x+y<1 and .25<=level<=1 for (x,y),level in f))
            for a,b in zip(frames,frames[1:]):
                self.assertTrue(any(x!=y for x,y in zip(a[:4],b[:4])))
                self.assertTrue(any(x!=y for x,y in zip(a[4:],b[4:])))
            for i in range(7):
                self.assertGreater(len(set(f[i][0] for f in frames)),2)

    def test_prewrite_transient_report_does_not_relinquish(self):
        request=self.bridge.request; glitched=[False]
        def transient(method,path):
            value=request(method,path);rid=path.split("/")[-1]
            entry=next((e for e in sig.load_json(self.journal,[]) if e["id"]==rid),{})
            if rid==IDS[0] and "expected_observed" in entry and not glitched[0]:
                glitched[0]=True
                value["data"][0]["color"]["xy"]["x"]+=.01
            return value
        with patch.object(self.bridge,"request",transient):
            result=self.call("--apply","--minutes",".16")
        self.assertTrue(glitched[0]);self.assertEqual(result["external_change"],0)
        self.assertEqual(result["verified"],7)

    def test_fast_tls_client_reuses_connection_and_never_retries_put(self):
        calls=[]; instances=[]
        class Response:
            status=200
            def read(self,_): return b'{"data":[]}'
        class Connection:
            def __init__(self,*args):instances.append(self);self.fail=False
            def request(self,method,path,**kwargs):
                calls.append(method)
                if self.fail:raise OSError("private details")
            def getresponse(self):return Response()
            def close(self):pass
        with patch.object(hue,"BridgeConnection",Connection):
            with melody.FastLocalClient(hue.Config("127.0.0.1","unit","unit")) as client:
                self.assertEqual(client.request("GET","/test"),{"data":[]})
                self.assertEqual(client.request("GET","/test"),{"data":[]})
                self.assertEqual(len(instances),1)
                instances[-1].fail=True
                self.assertEqual(client.request("GET","/test"),{"data":[]})
                self.assertEqual(len(instances),2)
                instances[-1].fail=True
                with self.assertRaises(melody.MelodyError):client.request("PUT","/test",{})
                self.assertEqual(calls.count("PUT"),1)
                self.assertEqual(len(instances),2)

    def test_welcome_exposes_priority_session_while_playing(self):
        seen=[]; original=self.bridge.sleep
        def observe(seconds):
            original(seconds)
            if not seen:
                session=sig.marker(self.base,sig.AMBIENT_SESSION)
                if session:seen.append(session)
        result=self.call("--apply","--preset","welcome",sleep=observe)
        self.assertEqual(result["verified"],7)
        self.assertTrue(seen and seen[0].get("preset")=="welcome")
        self.assertFalse(sig.marker(self.base,sig.AMBIENT_SESSION))

    def test_live_adjustment_applies_at_next_beat_no_restart(self):
        baseline=[sig.snapshot(v) for v in self.items.values()]
        state=[]
        def adjust_once(seconds):
            self.bridge.sleep(seconds)
            if not state:
                before=melody.run(melody.parser().parse_args(["--status"]),base=self.base)
                self.assertTrue(before["supports_live_adjustment"])
                result=melody.run(melody.parser().parse_args(["--adjust","--brightness","22","--tempo","1.2","--smoothness",".8"]),base=self.base)
                self.assertEqual(result["requested"]["revision"],1)
                self.assertEqual(result["requested"]["brightness"],22)
                state.append(result)
            elif len(state)==1:
                status=melody.run(melody.parser().parse_args(["--status"]),base=self.base)
                if status.get("applied") and status["applied"]["revision"]==1:state.append(status)
        result=self.call("--apply","--minutes",".18",sleep=adjust_once)
        self.assertEqual(result["verified"],7)
        self.assertEqual(result["external_change"],0)
        self.assertEqual(len(state),2)
        self.assertEqual(state[-1]["applied"]["brightness"],22)
        self.assertEqual(state[-1]["applied"]["fade_ms"],733)
        notes=[(rid,p) for rid,p in self.bridge.writes if p["dynamics"]["duration"]!=melody.RESTORE_MS]
        self.assertTrue(all(p["dimming"]["brightness"]<=15 for _,p in notes[:7]))
        self.assertTrue(any(p["dimming"]["brightness"]==22 for _,p in notes[7:]))
        self.assertTrue(any(rid==IDS[0] and p["dimming"]["brightness"]>6 for rid,p in notes[7:]))
        self.assertEqual([sig.snapshot(v) for v in self.items.values()],baseline)
        self.assertFalse((self.base/melody.controls.FILE).exists())
        self.assertEqual(melody.run(melody.parser().parse_args(["--status"]),base=self.base)["status"],"inactive")

    def test_startup_exact_brightness_and_fade(self):
        baseline=[sig.snapshot(v) for v in self.items.values()]
        state=[]
        def observe(seconds):
            self.bridge.sleep(seconds)
            if not state:
                current=melody.run(melody.parser().parse_args(["--status"]),base=self.base)
                state.append(current["requested"])
        result=self.call("--apply","--preset","welcome","--brightness","18","--fade-ms","1014",sleep=observe)
        self.assertEqual(result["verified"],7)
        self.assertEqual(state[0]["brightness"],18)
        self.assertEqual(state[0]["fade_ms"],1014)
        self.assertEqual(state[0]["beat_seconds"],1.134)
        notes=[p for _,p in self.bridge.writes if p["dynamics"]["duration"]!=melody.RESTORE_MS]
        self.assertTrue(all(p["dynamics"]["duration"]==1014 for p in notes))
        self.assertTrue(any(p["dimming"]["brightness"]==18 for p in notes[:7]))
        self.assertEqual([sig.snapshot(v) for v in self.items.values()],baseline)

    def test_live_controls_scoping_validation_and_reset(self):
        m=melody.controls
        now=sig.utc_now().timestamp()
        base=self.base
        sig.atomic_json(base/sig.AMBIENT_SESSION,{"token":"old","expiry":now+20,"preset":"ambient"})
        self.assertFalse(melody.run(melody.parser().parse_args(["--status"]),base=base)["supports_live_adjustment"])
        with self.assertRaises(melody.MelodyError):melody.run(melody.parser().parse_args(["--adjust","--brightness","20"]),base=base)
        marker={"token":"new","expiry":now+20,"preset":"ambient","control_version":1,"nominal_beat":melody.score.BEAT,"nominal_fade_ms":melody.score.FADE_MS}
        sig.atomic_json(base/sig.AMBIENT_SESSION,marker)
        sig.atomic_json(base/m.FILE,{"token":"wrong","brightness":30,"tempo":1.5,"smoothness":.9,"revision":1})
        self.assertEqual(m.status(base,melody.STATUS)["requested"]["brightness"],15)
        for args in (["--brightness","31"],["--tempo","2"],["--smoothness",".2"],["--brightness","nan"]):
            with self.assertRaises(melody.MelodyError):melody.run(melody.parser().parse_args(["--adjust",*args]),base=base)
        one=m.adjust(base,brightness=20); two=m.adjust(base,tempo=1.3)
        self.assertEqual(two["requested"]["brightness"],20);self.assertEqual(two["requested"]["revision"],2)
        reset=m.adjust(base,reset=True);self.assertFalse(reset["requested"]["brightness_override"])
        self.assertEqual(reset["requested"]["brightness"],15)
        self.assertEqual(reset["requested"]["tempo"],1)
        marker["token"]="later";sig.atomic_json(base/sig.AMBIENT_SESSION,marker)
        self.assertEqual(m.status(base,melody.STATUS)["requested"]["revision"],0)
        self.assertFalse(m.status(base,melody.STATUS)["requested"]["brightness_override"])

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
        notes=[(rid,p) for rid,p in self.bridge.writes if p["dynamics"]["duration"]==melody.score.FADE_MS]
        self.assertEqual({rid for rid,_ in notes},set(IDS[:6]))
        self.assertTrue(all(p["on"]["on"] and p["dimming"]["brightness"]<=15 for _,p in notes))
        self.assertTrue(all(p["dimming"]["brightness"]<=6 for rid,p in notes if rid==IDS[0]))
        self.assertGreater(result["diagnostics"]["beats"],3)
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
        first=[True]
        def manual(seconds):
            self.bridge.sleep(seconds)
            if first[0]:
                first[0]=False
                self.items[IDS[0]]["on"]["on"] = False
                self.items[IDS[2]]["effects"] = {"status": "candle"}
        request=self.bridge.request
        changed=[False]
        def tiny(method,path):
            rid=path.split("/")[-1]
            entry=next((e for e in sig.load_json(self.journal,[]) if e["id"]==rid),{})
            if rid==IDS[1] and "expected_observed" in entry and not changed[0]:
                changed[0]=True
                self.items[rid]["color"]["xy"]["x"]+=.0001
            return request(method,path)
        with patch.object(self.bridge,"request",tiny):
            result=self.call("--apply","--minutes",".2",sleep=manual)
        self.assertEqual(result["external_change"],3)
        for rid in IDS[:3]: self.assertEqual(sum(r==rid for r,_ in self.bridge.writes),1)
        self.assertFalse(self.items[IDS[0]]["on"]["on"])
        self.assertEqual(result["verified"],4)

    def test_marker_only_and_stop_mid_transition(self):
        def request_stop(seconds):
            self.bridge.sleep(seconds)
            if self.bridge.now == melody.score.FADE_MS/1000+.12:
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
            if (rid == IDS[2] and self.bridge.now >= melody.score.BEAT
                    and payload["dynamics"]["duration"] == melody.score.FADE_MS):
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
            self.assertEqual(sig.signal(None, IDS[:4], completion, printer, allow=lambda *a, **k: True), "suppressed_busy")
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
