"""One original, gentle two-phrase light-only island bell. Default is dry-run."""
from __future__ import annotations
import argparse, datetime as dt, json, math, re, sys, time, uuid
from pathlib import Path
from .. import hue_agent as hue
from ..printer import print_signal as sig
from . import holiday_melody as ambient
from . import live_controls as controls

CAP=15.0
FADE_MS=350
RESTORE_MS=600
REST=3.0
NOMINAL_BEAT=.63
PRESET='bell'
BELL_STOP="island-bell-stop.json"
BELL_SESSION="island-bell-session.json"
DEFAULT_MINUTES=3.0
MAX_MINUTES=20.0
# Original two four-note phrases: long attack, three short responses;
# reverse the spatial contour on the answer. Individual notes travel while
# their predecessors gently decay rather than flash off.
NOTES=((0,"FFB42D",1.0),(3,"E94D62",.62),(1,"2DAABE",.62),(2,"D35BDA",.68),
       (3,"FFD052",1.05),(0,"EF7270",.62),(2,"4FC79D",.62),(1,"6B95E9",.78))

class BellError(hue.HueError): pass

def selected_ids(base):
    data=sig.load_json(base/"print-signal-private.json",{})
    ids=data.get("light_ids")
    if not isinstance(ids,list) or len(ids)!=4 or len(set(ids))!=4 or not all(isinstance(x,str) and re.fullmatch(r"[a-fA-F0-9-]{36}",x) for x in ids):
        raise BellError("Exactly four approved island lamps required.")
    if data.get("allow_off_cue") is not True:
        raise BellError("Off-state cue not authorized.")
    return ids

def printer_clear(base, now):
    s=sig.load_json(base/"print-signal-status.json",{})
    try:
        age=(now-dt.datetime.fromisoformat(s["checked_at"])).total_seconds()
        return s.get("mode")=="active" and s.get("armed") is False and s.get("state") in ("FINISH","IDLE") and 0<=age<=90
    except (ValueError,TypeError,KeyError):
        return False

def payload(resource, before, color, high, settings=None):
    override=settings.brightness if settings is not None else None
    cap=CAP if override is None else override
    level=cap if override is not None or not before["on"]["on"] else min(cap,before["dimming"]["brightness"])
    minimum=resource.get("dimming",{}).get("min_dim_level") or 1
    rest=REST if override is None else cap*.20
    level=level if high else min(level,max(rest,minimum))
    if not math.isfinite(level) or not minimum<=level<=cap:
        raise BellError("Island lamp cannot play within safe brightness range.")
    xy=sig.clip_xy(sig.color_xy(color),resource.get("color",{}).get("gamut"))
    return {"on":{"on":True},"dimming":{"brightness":level},"color":{"xy":{"x":round(xy[0],4),"y":round(xy[1],4)}}}

def same(a,b):
    return a==b or sig.matches(a,b)

def read(lights,rid):
    return sig.snapshot(lights.get(rid))

def settle(lights,rid,expected,sleep):
    # Bridge readings can still show the previous value while a fade completes.
    # A bounded polling window never adopts an unrelated/manual color.
    for i in range(6):
        try:
            actual=read(lights,rid)
            if sig.matches(actual,expected): return actual
        except hue.HueError:
            pass
        if i!=5:sleep(.15)
    return None

def play(lights, ids, before, journal, *, sleep=time.sleep, clock=time.monotonic, clear=lambda:True,
         loop_seconds=None, stop_requested=lambda:False, checkpoint=lambda entries:None, restore_ok=lambda:True, session=None):
    entries={}
    active=None
    note_count=0
    status="played"
    default=controls.defaults(NOMINAL_BEAT,FADE_MS)
    settings=default
    deadline=None if loop_seconds is None else clock()+loop_seconds
    def save(): sig.atomic_json(journal,list(entries.values()))
    def issue(rid,color,high):
        res=lights.get(rid)
        actual=sig.snapshot(res)
        previous=entries.get(rid)
        expected_prev=previous.get("expected_observed") if previous else before[rid]
        if expected_prev is None or actual!=expected_prev:
            # Never override a diverged manual state; stop rather than continuing
            # an incomplete phrase across lights we no longer own.
            raise BellError("Island light changed externally; ending bell.")
        desired=payload(res,before[rid],color,high,settings)
        entry={"id":rid,"before":before[rid],"expected":desired,"bell":True}
        if previous:entry["previous_observed"]=actual
        if sig.unknown_off_level(before[rid]):
            entry.update(off_hidden_unverified=True,restore_payload=sig.restore_command(before[rid]))
        entries[rid]=entry
        save()
        lights.set(rid,desired)
        return rid
    outcome={}
    pending=0
    try:
        finished=False
        while not finished:
            for index,color,hold in NOTES:
                checkpoint(entries)
                if stop_requested():
                    status="stopped";finished=True;break
                if deadline is not None and clock()>=deadline:
                    finished=True;break
                if not clear():
                    status="interrupted";finished=True;break
                start=clock()
                if session:
                    settings=controls.load(journal.parent,session,default,max_brightness=controls.BELL_MAX_BRIGHTNESS)
                fade=settings.fade(NOMINAL_BEAT)
                lights.transition_ms=fade
                rid=ids[index]
                issued=[]
                if active is not None and active[0]!=rid:
                    issued.append(issue(active[0],active[1],False))
                issued.append(issue(rid,color,True))
                sleep(fade/1000+.10)
                for i in issued:
                    observed=settle(lights,i,entries[i]["expected"],sleep)
                    if observed is None:
                        raise BellError("Island light did not confirm the requested note.")
                    entries[i]["expected_observed"]=observed
                    entries[i].pop("previous_observed",None)
                    save()
                note_count+=1
                active=(rid,color)
                if session:
                    sig.atomic_json(journal.with_name(ambient.STATUS),{"state":"playing","preset":PRESET,"token":session,"owned":len(entries),"applied_controls":settings.public(NOMINAL_BEAT)})
                remain=max(hold/settings.tempo,fade/1000+.12)-(clock()-start)
                if remain>0:sleep(remain)
            if loop_seconds is None:
                finished=True
        if status=="played" and note_count==len(NOTES):sleep(.22)
    except (BellError,ambient.MelodyError,KeyboardInterrupt):
        status="interrupted"
    finally:
        # All original values stay journaled for the whole loop. Let a final
        # in-flight fade settle before restoration; never race a printer cue.
        if entries:
            sleep(.60)
            if restore_ok():
                lights.transition_ms=RESTORE_MS
                pending=sig.recover_locked(lights,journal,ids,sleeper=sleep,settle_sec=.9,outcome=outcome)
            else:
                pending=len(sig.load_json(journal,[]))
    return {"status":status,"notes":note_count,"pending":pending,**outcome}


def run(apply=False, *, base=None, lights=None, now=sig.utc_now, loop_minutes=None, stop=False, recover=False,
        clock=time.monotonic,sleep=time.sleep,brightness=None,adjust=False,status=False):
    base=base or sig.private_dir()
    if status or adjust:
        if apply or recover or stop or loop_minutes is not None or (status and brightness is not None):
            raise BellError('Use --status alone or --adjust --brightness VALUE.')
        if status:return controls.status(base,ambient.STATUS)
        return controls.adjust(base,required_preset=PRESET,brightness=brightness)
    initial=None
    if brightness is not None:
        if not apply or recover or stop:raise BellError('Brightness requires --apply or --adjust.')
        default=controls.defaults(NOMINAL_BEAT,FADE_MS)
        initial=controls.update_settings(default,default,brightness=brightness,max_brightness=controls.BELL_MAX_BRIGHTNESS)
    if stop:
        if apply or recover or loop_minutes is not None: raise BellError("Use --stop alone.")
        state=sig.marker(base,BELL_SESSION)
        token=state.get("token")
        if isinstance(token,str) and sig.active_ambient(base,now())==token:
            sig.atomic_json(base/BELL_STOP,{"token":token})
            return {"status":"stop_requested"}
        return {"status":"not_playing"}
    if loop_minutes is not None and (not math.isfinite(loop_minutes) or not 0<loop_minutes<=MAX_MINUTES):
        raise BellError("Loop duration must be positive and at most twenty minutes.")
    ids=selected_ids(base)
    journal=base/sig.HOLIDAY_JOURNAL
    lease=ambient.EffectLease(base)
    with lease as acquired:
        entries=sig.load_json(journal,[])
        if not acquired or sig.load_json(base/sig.PRINT_JOURNAL,[])!=[] or sig.active_ambient(base,now()):
            return {"status":"busy","notes":0}
        if recover:
            if not isinstance(entries,list) or any(not isinstance(e,dict) or not e.get("bell") or e.get("id") not in ids for e in entries):
                raise BellError("Not an island bell journal.")
            lights=lights or sig.Lights(hue.Client(hue.load_config()),RESTORE_MS)
            sleep(.6)
            outcome={}
            pending=sig.recover_locked(lights,journal,ids,sleeper=sleep,settle_sec=.9,outcome=outcome)
            return {"status":"recovered","pending":pending,**outcome}
        if entries!=[]:
            return {"status":"busy","notes":0}
        if not printer_clear(base,now()):
            return {"status":"printer_busy_or_unconfirmed","notes":0}
        lights=lights or sig.Lights(hue.Client(hue.load_config()),FADE_MS)
        before={}
        for rid in ids:
            res=lights.get(rid)
            before[rid]=sig.snapshot(res)
            payload(res,before[rid],NOTES[0][1],True,initial)
            payload(res,before[rid],NOTES[0][1],False,initial)
        if not apply:
            return {"status":"dry-run","lights":4,"notes_per_phrase_pair":8,"phrases":2,"max_brightness":CAP,"fade_ms":FADE_MS,"loop_minutes":loop_minutes}
        session=uuid.uuid4().hex
        duration=loop_minutes*60 if loop_minutes is not None else 20
        state={"token":session,"expiry":now().timestamp()+duration+60,"preset":PRESET,"control_version":controls.VERSION,
               "nominal_beat":NOMINAL_BEAT,"nominal_fade_ms":FADE_MS}
        with controls.edit_lock(base):
            if initial is not None:controls.save_settings(base,session,initial)
            sig.atomic_json(base/BELL_SESSION,state)
            sig.atomic_json(base/sig.AMBIENT_SESSION,state)
        def checkpoint(owned):
            receipt=ambient.priority_checkpoint(lease,session,sleep)
            if not isinstance(receipt,dict):return
            for rid,value in receipt.items():
                entry=owned.get(rid)
                if entry and isinstance(value,dict) and entry.get("expected_observed")==value.get("before") and read(lights,rid)==value.get("after"):
                    entry["expected_observed"]=value["after"]
                    sig.atomic_json(journal,list(owned.values()))
        try:
            return play(lights,ids,before,journal,clock=clock,sleep=sleep,
                        loop_seconds=None if loop_minutes is None else duration,
                        clear=lambda:printer_clear(base,now()),
                        stop_requested=lambda:sig.marker(base,BELL_STOP).get("token")==session,
                        checkpoint=checkpoint,session=session,
                        restore_ok=lambda:lease.acquired and sig.load_json(base/sig.PRINT_JOURNAL,[])==[])
        finally:
            with controls.edit_lock(base):
                sig.marker_remove(base,sig.AMBIENT_SESSION,session)
                sig.marker_remove(base,BELL_SESSION,session)
                sig.marker_remove(base,BELL_STOP,session)
                controls.cleanup(base,session)


def main():
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    g=p.add_mutually_exclusive_group()
    g.add_argument("--apply",action="store_true",help="Play once unless --loop, then restore")
    g.add_argument("--stop",action="store_true",help="Request graceful stop of the current bell")
    g.add_argument("--recover",action="store_true",help="Restore an interrupted bell only; no replay")
    g.add_argument("--adjust",action="store_true",help="Adjust active bell brightness without restart")
    g.add_argument("--status",action="store_true",help="Read active melody controls without bridge access")
    p.add_argument("--brightness",type=float,help="Explicit brightness 1-40 percent, apply or adjust")
    p.add_argument("--loop",action="store_true",help="Repeat the two phrases until a time limit or stop")
    p.add_argument("--minutes",type=float,help="Loop limit, default 3, at most 20")
    args=p.parse_args()
    try:
        if args.minutes is not None and not args.loop:raise BellError("--minutes requires --loop.")
        if (args.stop or args.recover or args.adjust or args.status) and args.loop:raise BellError("Stop/recover cannot use --loop.")
        result=run(args.apply,loop_minutes=(DEFAULT_MINUTES if args.minutes is None else args.minutes) if args.loop else None,stop=args.stop,recover=args.recover,brightness=args.brightness,adjust=args.adjust,status=args.status)
        print(json.dumps(result,allow_nan=False))
        return int(result.get("status") not in ("played","stopped","dry-run","stop_requested","not_playing","recovered","adjustment_requested","playing","inactive") or bool(result.get("pending") or result.get("unverified") or result.get("external_change")))
    except controls.ControlError as exc:
        print(json.dumps({"status":"adjustment_unavailable","message":str(exc)}))
        return 1
    except (Exception,KeyboardInterrupt):
        print(json.dumps({"status":"unavailable_or_interrupted","message":"If restoration is pending use --recover; no replay."}))
        return 1

if __name__=="__main__":sys.exit(main())
