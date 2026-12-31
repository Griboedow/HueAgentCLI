import datetime as dt, json, pathlib, tempfile, unittest
from hue_agent_cli.effects import island_bell as bell
from hue_agent_cli.printer import print_signal as sig
from .test_print_signal import FakeLights, IDS

class Clock:
    def __init__(self):self.t=0
    def tick(self,s):self.t+=s
    def __call__(self):return self.t

class BellTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=pathlib.Path(self.tmp.name)
        self.journal=self.base/sig.PRINT_JOURNAL
        self.fake=FakeLights();self.clock=Clock()
        self.original={rid:sig.snapshot(self.fake.get(rid)) for rid in IDS}
    def play(self,clear=lambda:True,sleep=None):
        return bell.play(self.fake,IDS,self.original,self.journal,sleep=sleep or self.clock.tick,clock=self.clock,clear=clear)
    def test_phrase_and_restore(self):
        self.assertEqual(self.play()["notes"],8)
        cue=[(r,p) for r,p in self.fake.writes if p['on']['on'] and p['dimming']['brightness']>=15]
        self.assertEqual([r for r,p in cue],[IDS[i] for i,*_ in bell.NOTES])
        self.assertTrue(all(p['dimming']['brightness']<=15 for r,p in cue))
        self.assertEqual({r for r,p in self.fake.writes},set(IDS))
        self.assertEqual({rid:sig.snapshot(self.fake.get(rid)) for rid in IDS},self.original)
        self.assertEqual(sig.load_json(self.journal,None),[])
        self.assertGreater(self.clock(),5)
    def test_interrupt_if_print_arms(self):
        n=0
        def clear():
            nonlocal n;n+=1;return n<3
        result=self.play(clear=clear)
        self.assertEqual((result['status'],result['notes']),('interrupted',2))
        self.assertEqual({rid:sig.snapshot(self.fake.get(rid)) for rid in IDS},self.original)
    def test_unknown_off_brightness(self):
        for rid in IDS:self.fake.items[rid]['dimming']['brightness']=0
        self.original={rid:sig.snapshot(self.fake.get(rid)) for rid in IDS}
        r=self.play();self.assertEqual((r['notes'],r['hidden_level_unverified']),(8,4))
        self.assertFalse(any(sig.snapshot(self.fake.get(rid))['on']['on'] for rid in IDS))
    def test_manual_edit_preserved(self):
        changed=False
        def sleep(s):
            nonlocal changed
            self.clock.tick(s)
            if self.fake.writes and not changed:
                self.fake.items[IDS[0]]['dimming']['brightness']=42
                changed=True
        result=self.play(sleep=sleep)
        self.assertEqual(result['status'],'interrupted')
        self.assertEqual(self.fake.items[IDS[0]]['dimming']['brightness'],42)
        self.assertEqual(result['external_change'],1)
    def test_loop_deadline_and_one_original_baseline(self):
        result=bell.play(self.fake,IDS,self.original,self.journal,clock=self.clock,sleep=self.clock.tick,loop_seconds=15)
        self.assertEqual(result['status'],'played')
        self.assertGreater(result['notes'],8)
        cue=[r for r,p in self.fake.writes if p['on']['on'] and p['dimming']['brightness']>=15]
        expected=[IDS[i] for i,*_ in bell.NOTES]
        self.assertEqual(cue,(expected*((len(cue)+7)//8))[:len(cue)])
        self.assertEqual(result['notes'],len(cue))
        self.assertEqual({rid:sig.snapshot(self.fake.get(rid)) for rid in IDS},self.original)
        self.assertEqual(sig.load_json(self.journal,None),[])

    def test_stop_marker_targets_current_session(self):
        now=sig.utc_now()
        sig.atomic_json(self.base/'print-signal-private.json',{'light_ids':IDS,'allow_off_cue':True})
        sig.atomic_json(self.base/'print-signal-status.json',{'mode':'active','state':'FINISH','armed':False,'checked_at':now.isoformat()})
        self.assertEqual(bell.run(base=self.base,stop=True,now=lambda:now)['status'],'not_playing')
        requested=False
        def sleep(s):
            nonlocal requested
            self.clock.tick(s)
            if self.clock()>8 and not requested:
                self.assertEqual(bell.run(base=self.base,stop=True,now=lambda:now)['status'],'stop_requested')
                requested=True
        result=bell.run(True,base=self.base,lights=self.fake,now=lambda:now,loop_minutes=3,clock=self.clock,sleep=sleep)
        self.assertEqual(result['status'],'stopped')
        self.assertTrue(requested)
        self.assertGreater(result['notes'],8)
        self.assertEqual({rid:sig.snapshot(self.fake.get(rid)) for rid in IDS},self.original)
        self.assertEqual(sig.load_json(self.base/sig.HOLIDAY_JOURNAL,None),[])
        self.assertFalse((self.base/bell.BELL_SESSION).exists())
        self.assertFalse((self.base/bell.BELL_STOP).exists())
        self.assertFalse((self.base/sig.AMBIENT_SESSION).exists())

    def test_live_brightness_change_no_white_restore_between_notes(self):
        now=sig.utc_now()
        sig.atomic_json(self.base/'print-signal-private.json',{'light_ids':IDS,'allow_off_cue':True})
        sig.atomic_json(self.base/'print-signal-status.json',{'mode':'active','state':'FINISH','armed':False,'checked_at':now.isoformat()})
        # Kitchen lights were already on, warm white before the animation.
        for rid in IDS:
            self.fake.items[rid]['on']['on']=True
            self.fake.items[rid]['dimming']['brightness']=60
        original={rid:sig.snapshot(self.fake.get(rid)) for rid in self.fake.items}
        marks={}
        def sleep(s):
            self.clock.tick(s)
            status=bell.run(base=self.base,status=True)
            applied=status.get('applied') or {}
            if not marks and applied.get('revision')==1:
                self.assertEqual(applied['brightness'],22.5)
                marks['token']=sig.marker(self.base,bell.BELL_SESSION)['token']
                marks['index']=len(self.fake.writes)
                req=bell.run(base=self.base,adjust=True,brightness=40)
                self.assertEqual(req['requested']['brightness'],40)
                self.assertEqual(req['requested']['revision'],2)
                self.assertEqual(len(self.fake.writes),marks['index']) # no direct Hue writes
            if marks and 'stop_at' not in marks and applied.get('revision')==2:
                self.assertEqual(applied['brightness'],40)
                self.assertEqual(sig.marker(self.base,bell.BELL_SESSION)['token'],marks['token'])
                self.assertGreater(len(self.fake.writes),marks['index'])
                self.assertTrue(any(p['dimming']['brightness']==40 for _,p in self.fake.writes[marks['index']:]))
                marks['stop_at']=len(self.fake.writes)
                bell.run(base=self.base,stop=True,now=lambda:now)
        r=bell.run(True,base=self.base,lights=self.fake,now=lambda:now,loop_minutes=2,clock=self.clock,sleep=sleep,brightness=22.5)
        self.assertEqual(r['status'],'stopped')
        self.assertIn('stop_at',marks)
        self.assertTrue(all('color' in p and 'color_temperature' not in p and p['on']['on'] for _,p in self.fake.writes[:marks['stop_at']]))
        self.assertEqual({rid:sig.snapshot(self.fake.get(rid)) for rid in self.fake.items},original)
        self.assertEqual(sig.load_json(self.base/sig.HOLIDAY_JOURNAL,None),[])
        self.assertFalse((self.base/bell.controls.FILE).exists())

    def test_adjustment_scope_and_brightness_limits(self):
        now=sig.utc_now().timestamp()
        marker={'token':'current','expiry':now+60,'preset':'bell','control_version':1,
                'nominal_beat':bell.NOMINAL_BEAT,'nominal_fade_ms':bell.FADE_MS}
        sig.atomic_json(self.base/sig.AMBIENT_SESSION,marker)
        with self.assertRaises(bell.controls.ControlError):bell.run(base=self.base,adjust=True,brightness=41)
        self.assertEqual(bell.run(base=self.base,adjust=True,brightness=40)['requested']['brightness'],40)
        # Shared control interface sees same token and revision, but must not
        # carry an explicit Bell brightness into the next ambient session.
        self.assertEqual(bell.ambient.run(bell.ambient.parser().parse_args(['--status']),base=self.base)['requested']['brightness'],40)
        sig.atomic_json(self.base/sig.AMBIENT_SESSION,{**marker,'token':'next','preset':'ambient','nominal_beat':1.10,'nominal_fade_ms':780})
        with self.assertRaises(bell.controls.ControlError):bell.run(base=self.base,adjust=True,brightness=20)
        with self.assertRaises(bell.controls.ControlError):bell.controls.adjust(self.base,brightness=40)
        self.assertEqual(bell.controls.status(self.base,bell.ambient.STATUS)['requested']['brightness'],15)
        self.assertEqual(self.fake.writes,[])

    def test_pending_holiday_and_invalid_duration_refuse(self):
        sig.atomic_json(self.base/'print-signal-private.json',{'light_ids':IDS,'allow_off_cue':True})
        sig.atomic_json(self.base/sig.HOLIDAY_JOURNAL,[{'unrelated':True}])
        self.assertEqual(bell.run(True,base=self.base,lights=self.fake)['status'],'busy')
        self.assertEqual(len(self.fake.writes),0)
        with self.assertRaises(bell.BellError):bell.run(True,base=self.base,lights=self.fake,loop_minutes=21)

    def test_printer_status_fresh_and_idle_only(self):
        now=dt.datetime(2027,1,1,13,tzinfo=dt.timezone.utc)
        status={'mode':'active','state':'FINISH','armed':False,'checked_at':now.isoformat()}
        p=self.base/'print-signal-status.json';sig.atomic_json(p,status)
        self.assertTrue(bell.printer_clear(self.base,now))
        self.assertFalse(bell.printer_clear(self.base,now+dt.timedelta(seconds=91)))
        sig.atomic_json(p,{**status,'armed':True,'state':'RUNNING'})
        self.assertFalse(bell.printer_clear(self.base,now))

if __name__=='__main__':unittest.main()
