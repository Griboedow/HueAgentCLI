import copy
import datetime as dt
import json
import pathlib
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from hue_agent_cli.printer import bambu_reports as bambu
from hue_agent_cli import hue_agent as hue
from hue_agent_cli.printer import print_signal as sig

T=dt.datetime(2027,1,1,11,0,tzinfo=dt.timezone.utc)
IDS=[f"00000000-0000-4000-8000-00000000000{i}" for i in range(1,5)]


def report(state,job="abc-12345",**values):
    return {"gcode_state":state,"job_id":job,**values}


def resource(rid):
    return {
        "id":rid,"on":{"on":False},"dimming":{"brightness":35,"min_dim_level":1},
        "color_temperature":{"mirek":380,"mirek_valid":True,"mirek_schema":{"mirek_minimum":153,"mirek_maximum":500}},
        "color":{"xy":{"x":.4,"y":.4},"gamut":{"red":{"x":.7,"y":.3},"green":{"x":.2,"y":.7},"blue":{"x":.1,"y":.1}}},
        "effects":{"status":"no_effect"},"dynamics":{"status":"none"},
    }


class FakeLights:
    def __init__(self):
        self.items={i:resource(i) for i in IDS+["not-selected"]}
        self.writes=[]
        self.write_old_power=[]
        self.fail_once=False

    def get(self,rid):
        return copy.deepcopy(self.items[rid])

    def set(self,rid,payload):
        self.writes.append((rid,copy.deepcopy(payload)))
        self.write_old_power.append(self.items[rid]["on"]["on"])
        res=self.items[rid]
        res["on"].update(payload["on"])
        if "dimming" in payload:
            res["dimming"].update(payload["dimming"])
        elif payload["on"]["on"] is False:
            res["dimming"]["brightness"]=0
        if "color" in payload:
            res["color"].update(payload["color"])
            res["color_temperature"]["mirek_valid"]=False
        if "color_temperature" in payload:
            res["color_temperature"].update(payload["color_temperature"])
            res["color_temperature"]["mirek_valid"]=True
        if self.fail_once:
            self.fail_once=False
            raise hue.HueError("Unknown write outcome")


class DetectionTests(unittest.TestCase):
    def test_filament_colors_keep_chroma_and_black_is_finite(self):
        self.assertGreater(sig.color_xy("FF0000")[0], .60)
        self.assertGreater(sig.color_xy("00FF00")[1], .58)
        x,y=sig.color_xy("000000")
        self.assertTrue(.30 < x < .33 and .31 < y < .35)
        self.assertAlmostEqual(sig.color_xy("FFFFFF")[0],sig.color_xy("000000")[0],places=6)
        self.assertLess(sig.color_xy("A4DBE8")[0], .25)

    def test_task_mapping_preferred_and_resets(self):
        ams={"tray_now":"2","ams":[{"id":"0","tray":[{"id":"2","tray_color":"00FF00FF"}]},{"id":"1","tray":[{"id":"3","tray_color":"AABBCCFF"},{"id":"0","tray_color":"FFFFFFFF"}]}]}
        r=report("RUNNING",layer_num=2,ams=ams,mapping=[259,256,65535])
        self.assertEqual(bambu.mapped_filament_colors(r),("AABBCC","FFFFFF"))
        d=sig.Detector(); d.observe(r,T)
        c=d.observe(report("FINISH"),T+dt.timedelta(seconds=1))
        self.assertEqual(c.colors,("AABBCC","FFFFFF"))
        self.assertEqual(bambu.mapped_filament_colors({**r,"mapping":[259,257]}),())
        self.assertEqual(d.mapped_palette,())

    def test_cli_help_entrypoint(self):
        p=subprocess.run([sys.executable,str(pathlib.Path(__file__).resolve().parents[1] / "print_signal.py"),"--help"],capture_output=True,text=True)
        self.assertEqual(p.returncode,0)
        self.assertIn("--apply",p.stdout)

    def test_stale_finish(self):
        self.assertIsNone(sig.Detector().observe(report("FINISH"),T))

    def test_matched_running_finish_once(self):
        d=sig.Detector()
        self.assertIsNone(d.observe(report("RUNNING"),T))
        c=d.observe(report("FINISH",print_error=0),T+dt.timedelta(seconds=3))
        self.assertEqual(c.job_hash,bambu.job_identity(report("RUNNING")))
        self.assertIsNone(d.observe(report("FINISH"),T+dt.timedelta(seconds=5)))
        self.assertIsNone(sig.Detector(seen={c.job_hash}).observe(report("FINISH"),T))

    def test_reconnect_clears_armed_state_and_preserves_seen(self):
        d=sig.Detector()
        d.observe(report("RUNNING"),T)
        d.reset_connection()
        self.assertIsNone(d.observe(report("FINISH"),T))
        d.observe(report("RUNNING"),T)
        c=d.observe(report("FINISH"),T)
        self.assertIsNotNone(c)
        d.reset_connection()
        self.assertIn(c.job_hash,d.seen)
        d.observe(report("RUNNING"),T)
        self.assertIsNone(d.observe(report("FINISH"),T))

    def test_prepare_pause_finish(self):
        d=sig.Detector()
        d.observe(report("PREPARE"),T)
        d.observe(report("PAUSE"),T)
        self.assertIsNotNone(d.observe(report("FINISH"),T+dt.timedelta(seconds=1)))

    def test_failure_cancel_and_error(self):
        for state in ("FAILED","CANCELLED","CANCELED","IDLE"):
            d=sig.Detector()
            d.observe(report("RUNNING"),T)
            d.observe(report(state),T)
            self.assertIsNone(d.observe(report("FINISH"),T))
        d=sig.Detector();d.observe(report("RUNNING"),T)
        self.assertIsNone(d.observe(report("FINISH",print_error=1),T))

    def test_identity_change_and_missing_and_stale(self):
        for finish in (report("FINISH","other"),{"gcode_state":"FINISH"},report("FINISH","0")):
            d=sig.Detector()
            d.observe(report("RUNNING"),T)
            self.assertIsNone(d.observe(finish,T))
        d=sig.Detector();d.observe(report("RUNNING"),T)
        self.assertIsNone(d.observe(report("FINISH"),T+dt.timedelta(minutes=16)))

    def test_observed_filament_color(self):
        ams={"tray_now":"5","ams":[{"id":"1","tray":[{"id":"1","tray_color":"4080C0FF"}]}]}
        r=report("RUNNING",layer_num=2,ams=ams)
        self.assertEqual(bambu.current_filament_color(r),"4080C0")
        d=sig.Detector();d.observe(r,T)
        c=d.observe(report("FINISH"),T)
        self.assertEqual(c.colors,("4080C0",))
        self.assertIsNone(bambu.current_filament_color(report("PREPARE",layer_num=0,ams=ams)))

    def test_no_mqtt_publish(self):
        with self.assertRaises(hue.HueError):
            bambu._packet(0x30,b"anything")
        sub=bambu.ReportSubscriber(bambu.Printer("192.168.1.50","dummyserial","dummy",pathlib.Path("dummy")))
        sub.buffer=b"\x90\x03\x00"
        self.assertIsNone(sub._take())
        sub.buffer+=b"\x01\x00"
        self.assertEqual(sub._take(),(0x90,b"\x00\x01\x00"))


class WatcherEntryTests(unittest.TestCase):
    """Run the scheduled wrapper with a temporary state directory and fake transports."""

    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=pathlib.Path(tmp.name)
        self.fake=FakeLights()
        self.now=T
        self.failures=0
        self.reads=0

    def request(self,method,path,body=None):
        rid=path.rsplit("/",1)[1]
        self.assertIn(rid,IDS)
        if method=="GET":
            self.reads+=1
            if self.failures:
                self.failures-=1
                raise ConnectionResetError("sensitive transport details")
            return {"data":[self.fake.get(rid)]}
        self.assertEqual(method,"PUT")
        self.fake.set(rid,body)
        return {"data":[]}

    def run_watch(self, sleeper=lambda _:None):
        root=pathlib.Path(__file__).resolve().parents[1]
        stop=self.base/"print-signal-stop"
        stop.unlink(missing_ok=True)
        ams={"tray_now":"5","ams":[{"id":"1","tray":[{"id":"1","tray_color":"4080C0FF"}]}]}
        def reports(*,heartbeat):
            yield report("FINISH")
            yield report("RUNNING",layer_num=2,ams=ams)
            yield report("FINISH",print_error=0)
            yield report("FINISH")
            stop.touch()

        with (patch.object(sig,"private_dir",return_value=self.base),
              patch.object(sig,"config",return_value=(object(),IDS)),
              patch.object(sig,"WatchLock"),
              patch.object(sig,"ReportSubscriber") as subscriber,
              patch.object(hue,"load_config",return_value=hue.Config("mock","mock","mock")),
              patch.object(hue,"BridgeConnection") as bridge,
              patch.object(sig,"utc_now",side_effect=lambda:self.now),
              patch.object(sig.time,"sleep",side_effect=sleeper),
              patch.object(sys,"argv",["print_signal.py","--apply"])):
            subscriber.return_value.__enter__.return_value.reports.side_effect=reports
            conn=bridge.return_value
            def handle(method,path,body,headers):
                response=self.request(method,path,json.loads(body) if body else None)
                conn.getresponse.return_value.status=200
                conn.getresponse.return_value.read.return_value=json.dumps(response).encode()
            conn.request.side_effect=handle
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(root/"print_signal.py"),run_name="__main__")
            self.assertEqual(result.exception.code,0)
        history=sig.load_json(self.base/"print-signal-history.json",[])
        self.assertEqual(len(history),1)
        self.assertEqual(history[0]["known_color_count"],1)
        return history[0]

    def test_one_reset_then_single_color_restored_and_no_replay(self):
        self.failures=1
        before=[sig.snapshot(self.fake.get(i)) for i in IDS]
        self.assertEqual(self.run_watch()["result"],"signaled")
        self.assertEqual([sig.snapshot(self.fake.get(i)) for i in IDS],before)
        self.assertEqual([i for i,_ in self.fake.writes[:8]],[i for i in IDS for _ in range(2)])
        self.assertEqual(len({str(p["color"]) for _,p in self.fake.writes[:8]}),1)
        self.assertEqual(sig.load_json(self.base/sig.PRINT_JOURNAL,None),[])
        count=len(self.fake.writes)
        self.run_watch()
        self.assertEqual(len(self.fake.writes),count)

    def test_persistent_failure_is_bounded_and_redacted(self):
        self.failures=3
        record=self.run_watch()
        self.assertEqual(record["result"],"signal_error")
        self.assertEqual(record["error_code"],"preflight_transport")
        self.assertNotIn("sensitive",str(record))
        self.assertEqual(self.reads,2)
        self.run_watch()
        self.assertEqual(self.reads,2)
        self.assertFalse(self.fake.writes)

    def test_reset_cannot_extend_window(self):
        self.failures=1
        self.now=T.replace(hour=21,minute=59,second=29,microsecond=900000)
        def advance(seconds):
            self.now+=dt.timedelta(seconds=seconds)
        self.assertEqual(self.run_watch(advance)["result"],"suppressed")
        self.assertEqual(self.reads,1)
        self.assertFalse(self.fake.writes)

    def test_external_effect_is_never_retried(self):
        self.fake.items[IDS[0]]["effects"]["status"]="candle"
        self.assertEqual(self.run_watch()["error_code"],"preflight_state")
        self.assertEqual(self.reads,1)
        self.assertFalse(self.fake.writes)

    def test_lost_put_ack_restores_without_repeating_accent(self):
        original=self.request
        def lose_ack(method,path,body):
            reply=original(method,path,body)
            if method=="PUT" and len(self.fake.writes)==1:
                raise ConnectionResetError()
            return reply
        self.request=lose_ack
        before=sig.snapshot(self.fake.get(IDS[0]))
        self.assertEqual(self.run_watch()["result"],"signal_error")
        self.assertEqual(sum(p["on"]["on"] for _,p in self.fake.writes),1)
        self.assertEqual(sig.snapshot(self.fake.get(IDS[0])),before)

    def test_prague_boundaries(self):
        for hour,minute,second in [(7,59,59),(21,59,30),(22,0,0)]:
            with self.subTest(hour=hour):
                self.now=T.replace(hour=hour,minute=minute,second=second)
                self.assertEqual(self.run_watch()["result"],"suppressed")
                self.assertFalse(self.reads)
                (self.base/"print-signal-history.json").unlink()
        self.now=T.replace(hour=8)
        self.assertEqual(self.run_watch()["result"],"signaled")

    def test_priority_and_manual_override(self):
        sig.atomic_json(self.base/sig.HOLIDAY_JOURNAL,[{"ambient":True}])
        sig.atomic_json(self.base/sig.AMBIENT_SESSION,{"token":"test","expiry":T.timestamp()+40})
        def checkpoint(_):
            request=sig.marker(self.base,sig.PRIORITY_REQUEST)
            if request and not sig.marker(self.base,sig.PRIORITY_YIELD):
                sig.atomic_json(self.base/sig.PRIORITY_YIELD,request)
            if len(self.fake.writes)==1:
                self.fake.items[IDS[0]]["dimming"]["brightness"]=77
        self.assertEqual(self.run_watch(checkpoint)["result"],"external_change_preserved")
        self.assertEqual(self.fake.items[IDS[0]]["dimming"]["brightness"],77)
        self.assertEqual(sum(i==IDS[0] for i,_ in self.fake.writes),1)
        self.assertFalse(sig.marker(self.base,sig.PRIORITY_REQUEST))
        self.assertTrue(sig.marker(self.base,sig.PRIORITY_RESULT))
        self.assertTrue(sig.holiday_pending(self.base))


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.fake=FakeLights()
        self.tmp=tempfile.TemporaryDirectory()
        self.path=pathlib.Path(self.tmp.name)/"restore.json"
        self.c=sig.Completion("hash",T,("4080C0",))

    def tearDown(self):
        self.tmp.cleanup()

    def run_signal(self,**kwargs):
        return sig.signal(self.fake,IDS,self.c,self.path,clock=lambda:T,
                          sleeper=kwargs.pop("sleeper",lambda _:None),
                          allow=kwargs.pop("allow",lambda *a,**kw:True),**kwargs)

    def test_window(self):
        d=T.date()
        self.assertFalse(sig.open_hours(dt.datetime.combine(d,dt.time(8,59,59))))
        self.assertTrue(sig.open_hours(dt.datetime.combine(d,dt.time(9,0))))
        self.assertTrue(sig.open_hours(dt.datetime.combine(d,dt.time(22,59,59))))
        self.assertFalse(sig.open_hours(dt.datetime.combine(d,dt.time(23,0))))
        self.assertFalse(sig.open_hours(dt.datetime.combine(d,dt.time(22,59,45)),guard=30))

    def test_restore_exact_four_and_brightness_cap(self):
        # Preserve on/off, original dim light, white/color modes.
        self.fake.items[IDS[0]]["on"]["on"]=True
        self.fake.items[IDS[0]]["dimming"]["brightness"]=12
        self.fake.items[IDS[1]]["color_temperature"]["mirek_valid"]=False
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        self.assertEqual(self.run_signal(),"signaled")
        self.assertEqual({i for i,_ in self.fake.writes},set(IDS))
        wave=self.fake.writes[:8]
        self.assertEqual([i for i,_ in wave], [rid for rid in IDS for _ in range(2)])
        self.assertAlmostEqual(wave[0][1]["dimming"]["brightness"],12)
        self.assertTrue(all(x["dimming"]["brightness"]<=15 for _,x in wave))
        self.assertAlmostEqual(wave[1][1]["dimming"]["brightness"],2.4)
        for i in range(0,8,2):
            self.assertEqual(wave[i][1]["color"],wave[i+1][1]["color"])
            self.assertLessEqual(wave[i+1][1]["dimming"]["brightness"],3)
        self.assertTrue(all(sig.snapshot(self.fake.get(i))==originals[i] for i in IDS))
        self.assertEqual(sig.load_json(self.path,None),[])

    def test_eight_colors_second_wave_and_exact_restore(self):
        self.c=sig.Completion("hash",T,("FF0000","00FF00","0000FF","FF00FF","FFFF00","00FFFF","AABBCC","FFAABB"))
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        self.assertEqual(self.run_signal(),"signaled")
        wave=self.fake.writes[:16]
        self.assertEqual([i for i,_ in wave], [rid for rid in IDS*2 for _ in range(2)])
        self.assertEqual(len({(v["color"]["xy"]["x"],v["color"]["xy"]["y"]) for _,v in wave[::2]}),8)
        self.assertTrue(all(v["dimming"]["brightness"]<=15 for _,v in wave))
        for accent,trail in zip(wave[::2],wave[1::2]):
            self.assertEqual(accent[0],trail[0])
            self.assertEqual(accent[1]["color"],trail[1]["color"])
            self.assertEqual(accent[1]["dimming"]["brightness"],15)
            self.assertEqual(trail[1]["dimming"]["brightness"],3)
        self.assertTrue(all(sig.snapshot(self.fake.get(i))==originals[i] for i in IDS))

    def test_dim_original_limits_both_accent_and_trail(self):
        self.fake.items[IDS[0]]["on"]["on"]=True
        self.fake.items[IDS[0]]["dimming"]["brightness"]=2
        self.assertEqual(self.run_signal(),"signaled")
        first=[v for rid,v in self.fake.writes if rid==IDS[0]]
        self.assertEqual([v["dimming"]["brightness"] for v in first],[2,1,2])

    def test_fade_order_pairs_before_single_settle(self):
        counts=[]
        self.assertEqual(self.run_signal(sleeper=lambda _:counts.append(len(self.fake.writes))),"signaled")
        # One initial accent, then decay+accent on each beat, final decay.
        # Multiple bounded readback polls/holds can share each write count,
        # but no wait separates a preceding trail from the next accent.
        first_seen=list(dict.fromkeys(counts))
        self.assertEqual(first_seen[:5],[1,3,5,7,8])

    def test_quiet_guard_stops_new_trails_and_restores(self):
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        allowed=lambda *args,**kw:len(self.fake.writes)<1
        self.assertEqual(self.run_signal(allow=allowed),"signaled")
        self.assertEqual(sum(v["on"]["on"] for rid,v in self.fake.writes),1)
        self.assertEqual({i:sig.snapshot(self.fake.get(i)) for i in IDS},originals)

    def test_zero_dim_off_state_suppresses_before_any_writes(self):
        self.fake.items[IDS[-1]]["dimming"]["brightness"]=0
        self.assertEqual(self.run_signal(),"suppressed_unrestorable")
        self.assertEqual(self.fake.writes,[])

    def test_explicit_off_cue_visible_restore_and_hidden_unverified(self):
        for rid in IDS:self.fake.items[rid]["dimming"]["brightness"]=0
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        self.assertEqual(self.run_signal(allow_off=True),"off_restored_hidden_level_unverified")
        self.assertEqual([x["dimming"]["brightness"] for _,x in self.fake.writes[:8]],[15,3]*4)
        self.assertTrue(all("dimming" not in x for _,x in self.fake.writes[8:]))
        self.assertTrue(all(sig.visible_off_matches(sig.snapshot(self.fake.get(i)),originals[i]) for i in IDS))
        self.assertEqual(sig.load_json(self.path,None),[])

    def test_last_known_level_used_only_if_recently_observed(self):
        cache={}
        self.fake.items[IDS[0]]["on"]["on"]=True
        self.fake.items[IDS[0]]["dimming"]["brightness"]=41
        sig.sample_levels(self.fake,IDS,cache,T)
        self.fake.items[IDS[0]]["on"]["on"]=False
        self.fake.items[IDS[0]]["dimming"]["brightness"]=0
        sig.sample_levels(self.fake,IDS,cache,T+dt.timedelta(seconds=10))
        self.assertEqual(sig.cached_off_level(cache,IDS[0],T+dt.timedelta(seconds=11)),41)
        self.assertIsNone(sig.cached_off_level(cache,IDS[0],T+dt.timedelta(hours=2)))
        self.assertEqual(sig.restore_command(sig.snapshot(self.fake.get(IDS[0])),41)["dimming"]["brightness"],41)

    def test_bright_cached_level_only_restored_after_confirmed_off(self):
        for rid in IDS:self.fake.items[rid]["dimming"]["brightness"]=0
        cache={IDS[0]:{"level":75,"at":T,"off_seen":T}}
        result=self.run_signal(allow_off=True,level_cache=cache)
        self.assertEqual(result,"off_restored_hidden_level_unverified")
        bright=[i for i,(_,payload) in enumerate(self.fake.writes)
                if payload.get("dimming",{}).get("brightness",0)>15]
        self.assertEqual(len(bright),1)
        self.assertFalse(self.fake.write_old_power[bright[0]])
        self.assertFalse(self.fake.writes[bright[0]][1]["on"]["on"])

    def test_quiet_and_late_suppressed(self):
        self.assertEqual(self.run_signal(allow=lambda *a,**kw:False),"suppressed")
        self.assertEqual(self.fake.writes,[])
        late=sig.Completion("hash",T-dt.timedelta(seconds=6),())
        self.assertEqual(sig.signal(self.fake,IDS,late,self.path,clock=lambda:T,
                                    allow=lambda *a,**kw:True,sleeper=lambda _:None),"suppressed")
        self.assertEqual(self.fake.writes,[])

    def test_concurrent_manual_change_is_preserved(self):
        count=0
        def manual(_):
            nonlocal count
            count+=1
            if self.fake.writes and count==1:
                self.fake.items[IDS[0]]["dimming"]["brightness"]=77
                self.fake.items[IDS[0]]["on"]["on"]=True
        self.run_signal(sleeper=manual)
        self.assertEqual(self.fake.items[IDS[0]]["dimming"]["brightness"],77)
        self.assertTrue(self.fake.items[IDS[0]]["on"]["on"])
        self.assertEqual(sum(rid==IDS[0] for rid,_ in self.fake.writes),1)

    def test_unknown_write_outcome_recovers(self):
        original=sig.snapshot(self.fake.get(IDS[0]))
        self.fake.fail_once=True
        with self.assertRaises(hue.HueError):
            self.run_signal()
        self.assertEqual(sig.snapshot(self.fake.get(IDS[0])),original)
        self.assertTrue(all(rid==IDS[0] for rid,_ in self.fake.writes))

    def test_failed_decay_put_restores_original(self):
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        calls=0
        def fail_second_write(_):
            nonlocal calls
            calls+=1
            if calls==1:self.fake.fail_once=True
        with self.assertRaises(hue.HueError):self.run_signal(sleeper=fail_second_write)
        self.assertEqual({i:sig.snapshot(self.fake.get(i)) for i in IDS},originals)
        self.assertEqual(sig.load_json(self.path,None),[])
        self.assertTrue(all(rid==IDS[0] for rid,_ in self.fake.writes))

    def test_dynamic_external_change_never_overwritten(self):
        self.fake.items[IDS[0]]["effects"]["status"]="candle"
        with self.assertRaises(hue.HueError):
            self.run_signal()
        self.assertEqual(self.fake.writes,[])

    def test_restart_recovery_condition(self):
        before=sig.snapshot(self.fake.get(IDS[0]))
        desired=sig.wave_payload(self.fake.get(IDS[0]),before,0,())
        self.fake.set(IDS[0],desired)
        observed=sig.snapshot(self.fake.get(IDS[0]))
        sig.atomic_json(self.path,[{"id":IDS[0],"before":before,"expected":desired,"expected_observed":observed}])
        self.assertEqual(sig.recover(self.fake,self.path,IDS,sleeper=lambda _:None),0)
        self.assertEqual(sig.snapshot(self.fake.get(IDS[0])),before)
        self.assertEqual(sig.load_json(self.path,None),[])

    def test_print_quantization_drift_is_not_manual_change(self):
        class Quantized(FakeLights):
            n=0
            def get(self,rid):
                r=super().get(rid)
                if r['on']['on'] and r['dimming']['brightness']<=15:
                    self.n+=1;d=.08 if self.n%2 else -.08
                    r['dimming']['brightness']+=d
                    if not r['color_temperature']['mirek_valid']:
                        r['color']['xy']['x']+=d/100
                return r
        self.fake=Quantized()
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        self.assertEqual(self.run_signal(),"signaled")
        self.assertEqual({i:sig.snapshot(self.fake.get(i)) for i in IDS},originals)
        self.assertEqual(len([v for _,v in self.fake.writes if v['on']['on']]),8)

    def test_print_dynamic_delay_settles_without_false_conflict(self):
        class Delayed(FakeLights):
            def __init__(self):super().__init__();self.delays={}
            def set(self,rid,payload):
                super().set(rid,payload);self.delays[rid]=2
            def get(self,rid):
                r=super().get(rid)
                if self.delays.get(rid,0):
                    self.delays[rid]-=1;r['dynamics']['status']='dynamic_palette'
                return r
        self.fake=Delayed()
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        self.assertEqual(self.run_signal(),"signaled")
        self.assertEqual({i:sig.snapshot(self.fake.get(i)) for i in IDS},originals)
        self.assertEqual(sig.load_json(self.path,None),[])

    def test_unsettled_print_fade_is_pending_not_external(self):
        class Delayed(FakeLights):
            stalled=True
            def set(self,rid,payload):super().set(rid,payload)
            def get(self,rid):
                r=super().get(rid)
                if self.stalled and r['on']['on']:r['dynamics']['status']='dynamic_palette'
                return r
        self.fake=Delayed()
        originals={i:sig.snapshot(self.fake.get(i)) for i in IDS}
        self.assertEqual(self.run_signal(),"restore_pending")
        self.assertTrue(sig.load_json(self.path,[]))
        self.fake.stalled=False
        outcome={}
        self.assertEqual(sig.recover(self.fake,self.path,IDS,sleeper=lambda _:None,outcome=outcome),0)
        self.assertEqual({i:sig.snapshot(self.fake.get(i)) for i in IDS},originals)
        self.assertEqual(outcome['external_change'],0)

    def test_eight_colors_fit_original_window_at_normal_lan_latency(self):
        class Clock:
            t=0.
            def __call__(self):return T+dt.timedelta(seconds=self.t)
            def sleep(self,s):self.t+=s
        clock=Clock()
        class Latency(FakeLights):
            def get(self,rid):clock.sleep(.07);return super().get(rid)
            def set(self,rid,payload):clock.sleep(.10);super().set(rid,payload)
        self.fake=Latency();self.c=sig.Completion('hash',T,('FF0000','00FF00','0000FF','FF00FF','FFFF00','00FFFF','AABBCC','FFAABB'))
        r=sig.signal(self.fake,IDS,self.c,self.path,clock=clock,sleeper=clock.sleep,allow=lambda *a,**kw:True)
        self.assertEqual(r,'signaled')
        wave=[(rid,v) for rid,v in self.fake.writes if v['on']['on'] and v['dimming']['brightness']==15]
        self.assertEqual([rid for rid,_ in wave],IDS*2)

    def test_marker_cleanup_retries_sharing_violation(self):
        base=self.path.parent; marker=base/"request.json"
        sig.atomic_json(marker,{"token":"old"})
        original=pathlib.Path.unlink
        calls=[]
        def unlink(path,**kwargs):
            calls.append(path)
            if len(calls)==1:
                exc=PermissionError("sharing violation");exc.winerror=32;raise exc
            return original(path,**kwargs)
        with patch.object(pathlib.Path,"unlink",unlink),patch.object(sig.time,"sleep"):
            self.assertTrue(sig.marker_remove(base,marker.name,"old"))
        self.assertFalse(marker.exists());self.assertEqual(len(calls),2)

    def test_marker_cleanup_bounded_sharing_failure(self):
        base=self.path.parent; marker=base/"request.json"
        sig.atomic_json(marker,{"token":"old"})
        calls=[]
        def unlink(path,**kwargs):
            calls.append(path)
            exc=PermissionError("sharing violation");exc.winerror=32;raise exc
        with patch.object(pathlib.Path,"unlink",unlink),patch.object(sig.time,"sleep"):
            self.assertFalse(sig.marker_remove(base,marker.name,"old"))
        self.assertEqual(len(calls),6)
        self.assertEqual(sig.marker(base,marker.name),{"token":"old"})

    def test_marker_cleanup_rechecks_replaced_token(self):
        base=self.path.parent; marker=base/"request.json"
        sig.atomic_json(marker,{"token":"old"})
        calls=[]
        def unlink(path,**kwargs):
            calls.append(path)
            sig.atomic_json(marker,{"token":"new"})
            exc=PermissionError("sharing violation");exc.winerror=32;raise exc
        with patch.object(pathlib.Path,"unlink",unlink),patch.object(sig.time,"sleep"):
            self.assertFalse(sig.marker_remove(base,marker.name,"old"))
        self.assertEqual(sig.marker(base,marker.name),{"token":"new"})
        self.assertEqual(len(calls),1)

    def test_recovery_rejects_unapproved_lamp(self):
        sig.atomic_json(self.path,[{"id":"not-selected","before":{},"expected":{}}])
        with self.assertRaises(hue.HueError):
            sig.recover(self.fake,self.path,IDS,sleeper=lambda _:None)
        self.assertEqual(self.fake.writes,[])


if __name__=="__main__":
    unittest.main()





