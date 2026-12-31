"""A manually launched, seven-part Hue canon. No background service."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
import json
import http.client
import ssl
import math
import re
import sys
import time
import uuid

from .. import hue_agent as hue
from ..printer import print_signal as sig
from . import ambient_design as ambient
from . import bouquet_design as bouquet
from . import motion_score as score
from . import live_controls as controls


COUNT = 7
PERIOD = ambient.PERIOD
WELCOME_SECONDS = bouquet.WELCOME_SECONDS
FRAME = ambient.FRAME
FADE_MS = ambient.FADE_MS
RESTORE_MS = 3000
SETTLE = FADE_MS / 1000 + 0.3
CAP = 15.0
STOP = "holiday-melody-stop"
STATUS = "holiday-melody-status.json"

# Four sequential foreground shades, then their three companion voices.
WELCOME_ORDER=(0,2,4,6,1,3,5)


class MelodyError(hue.HueError):
    """Only fixed, non-identifying messages may be displayed."""


class FastLocalClient(hue.Client):
    """One verified vendor-TLS connection for the active melody only.

    GET is safe to retry once when the connection dies; PUT is never retried
    automatically, since the write-ahead journal handles an ambiguous outcome.
    """
    def __init__(self,config):
        super().__init__(config)
        self.conn=None
    def close(self):
        if self.conn is not None:self.conn.close()
        self.conn=None
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
    def request(self,method,path,body=None,*,auth=True):
        headers={"Accept":"application/json"}
        if auth:headers["hue-application-key"]=self.config.key
        payload=None
        if body is not None:
            payload=json.dumps(body,separators=(",",":"),allow_nan=False).encode("utf-8")
            headers["Content-Type"]="application/json"
        attempts=2 if method=="GET" else 1
        for i in range(attempts):
            if self.conn is None:self.conn=hue.BridgeConnection(self.config.host,self.config.bridge_id)
            try:
                self.conn.request(method,path,body=payload,headers=headers)
                response=self.conn.getresponse()
                raw=response.read(hue.MAX_RESPONSE+1)
                if len(raw)>hue.MAX_RESPONSE:raise MelodyError("Bridge response exceeded the size limit.")
                if response.status not in range(200,300):raise MelodyError(f"Bridge returned HTTP {response.status}.")
                try:return json.loads(raw)
                except (ValueError,UnicodeError):raise MelodyError("Bridge did not return valid JSON.") from None
            except (ssl.SSLError,OSError,http.client.HTTPException):
                self.close()
                if i+1==attempts:raise MelodyError("Secure local connection failed.") from None
            except MelodyError:
                self.close()
                raise


def palette(seconds, index=0):
    return ambient.palette(seconds,index)


def welcome_palette(seconds,index=0):
    """The travelling raspberry rose visits the four foreground shades."""
    return bouquet.palette(seconds,WELCOME_ORDER[index])


def select(client, selectors):
    resources = client.resources("light")
    selected = [hue.pick(resources, s, "light") for s in selectors]
    ids = [r["id"] for r in selected]
    if (len(ids) != COUNT or len({rid.casefold() for rid in ids}) != COUNT
            or not all(re.fullmatch(r"[a-fA-F0-9-]{36}", rid) for rid in ids)):
        raise MelodyError("Select seven distinct light resources, without aliases.")
    return selected


@dataclass(frozen=True)
class Voice:
    index: int
    before: dict
    level: float
    gamut: dict
    preset: str = "ambient"
    minimum: float = 1.0

    def command(self, seconds):
        point = welcome_palette(min(3,max(0,int((seconds+.5)/FRAME)))*FRAME,self.index) if self.preset == "welcome" else palette(seconds,self.index)
        x, y = sig.clip_xy(point, self.gamut)
        return {"on": {"on": True}, "dimming": {"brightness": self.level},
                "color": {"xy": {"x": round(x, 4), "y": round(y, 4)}}}


    def score_command(self, note, explicit_brightness=None):
        point, accent = note
        x,y=sig.clip_xy(point,self.gamut)
        # An already dimmer lamp never gets a brighter note; keep every
        # participating voice on, including backgrounds, while owned.
        level=self.level if explicit_brightness is None else max(self.minimum,explicit_brightness)
        brightness=min(level,max(self.minimum,level*accent))
        return {"on":{"on":True},"dimming":{"brightness":brightness},
                "color":{"xy":{"x":round(x,4),"y":round(y,4)}}}


def prepare(selected, allow_off, preset="ambient"):
    voices = {}
    for i, resource in enumerate(selected):
        if resource.get("on", {}).get("on") is False and not allow_off:
            continue
        before = sig.snapshot(resource)
        original = before["dimming"]["brightness"]
        minimum = resource["dimming"].get("min_dim_level") or 1
        level = max(15.0, minimum)
        if before["on"]["on"]:
            level = min(level, original)
        if not (0 <= original <= 100 and 0 < minimum <= level <= CAP):
            raise MelodyError("A light cannot play at a safe, restorable level.")
        voice = Voice(i, before, level, resource.get("color", {}).get("gamut"), preset, minimum)
        voice.score_command(score.frame(0,preset)[i])  # Preflight all initial notes.
        voices[resource["id"]] = voice
    return voices


def observed(lights, rid):
    resource = lights.get(rid)  # Transport failures must not discard the journal.
    try:
        return sig.snapshot(resource)
    except hue.HueError:
        return None  # An active scene/effect is not ours.


def settled_batch(lights, entries, sleep, *, external_ok=False, interval=.30, attempts=8):
    """Poll a whole frame together, accepting two consecutive identical
    bridge fingerprints, not merely an intermediate transition sample."""
    pending=dict(entries)
    results={}
    previous={}
    for attempt in range(attempts):
        for rid,entry in list(pending.items()):
            expected=entry["expected"]
            prior=entry.get("previous_observed",entry.get("before"))
            resource=lights.get(rid)
            if external_ok and resource.get("effects",{}).get("status") not in (None,"no_effect"):
                results[rid]=None; pending.pop(rid); continue
            try: actual=sig.snapshot(resource)
            except hue.HueError: actual=None
            if (external_ok and actual is not None and prior and prior["on"]["on"]
                    and expected["on"]["on"] and not actual["on"]["on"]):
                results[rid]=actual; pending.pop(rid); continue
            match=actual is not None and (sig.matches(actual,expected) or
                (not expected["on"]["on"] and expected["dimming"]["brightness"]==0
                 and sig.visible_off_matches(actual,expected)))
            if match and actual==previous.get(rid):
                results[rid]=actual; pending.pop(rid)
            else:
                previous[rid]=actual
        if not pending: break
        if attempt<attempts-1: sleep(interval)
    # Unsettled/mismatching values are never promoted to ownership. They can
    # be released, or conditionally revisited by write-ahead recovery.
    for rid in pending:
        actual=previous.get(rid)
        if actual is None and not external_ok:
            raise MelodyError("State did not settle to a verifiable static light.")
        if actual is not None and sig.matches(actual,pending[rid]["expected"]):
            raise MelodyError("State has not stabilized; keep restoration journal.")
        results[rid]=actual
    return results


def settled_read(lights,rid,expected,sleep):
    return settled_batch(lights,{rid:{"expected":expected}},sleep)[rid]


class EffectLease:
    def __init__(self, base):
        self.base=base
        self.ctx=None
        self.acquired=False
    def acquire(self):
        self.ctx=sig.effect_lock(self.base)
        self.acquired=self.ctx.__enter__()
        if not self.acquired:
            self.release()
        return self.acquired
    def release(self):
        if self.ctx is not None:
            self.ctx.__exit__(None,None,None)
        self.ctx=None
        self.acquired=False
    def __enter__(self): return self.acquire()
    def __exit__(self,*_): self.release()


def priority_checkpoint(lease,session,sleep):
    if not session:
        return
    base=lease.base
    request=sig.marker(base,sig.PRIORITY_REQUEST)
    token=request.get("token")
    if (request.get("session")!=session or not isinstance(token,str) or
            not isinstance(request.get("deadline"),(int,float)) or sig.utc_now().timestamp()>request["deadline"]):
        return
    # We own a settled frame and its original holiday journal. Hold no light
    # writer lease while the printer performs its independently journaled cue.
    sig.atomic_json(base/sig.PRIORITY_YIELD,request)
    lease.release()
    try:
        for _ in range(180):
            if sig.marker(base,sig.PRIORITY_REQUEST)!=request and lease.acquire():
                if sig.load_json(base/sig.PRINT_JOURNAL,[])!=[]:
                    raise MelodyError("Printer restoration pending; melody paused safely.")
                receipt=sig.marker(base,sig.PRIORITY_RESULT)
                if receipt.get("token")==token:
                    sig.marker_remove(base,sig.PRIORITY_RESULT,token)
                    return receipt.get("states",{})
                return
            sleep(.2)
        raise MelodyError("Printer priority handoff timed out; melody not resumed.")
    finally:
        sig.marker_remove(base,sig.PRIORITY_YIELD,token)


def owns_for_write(lights,rid,fingerprint,sleep):
    """A transient API report does not relinquish an owned lamp. A stable
    difference is never overridden, even if it is only a small manual edit."""
    actual=None
    for attempt in range(4):
        actual=observed(lights,rid)
        if actual==fingerprint:return True,actual
        if attempt<3:sleep(.15)
    return False,actual


def play(lights, voices, journal, stop, seconds, clock, sleep, *, lease=None, session=None, diagnostics=None, preset="ambient"):

    entries = {}
    start = clock()
    deadline = start + seconds
    beat_index=0
    default_controls=controls.defaults(score.BEAT,score.FADE_MS)
    settings=default_controls
    diagnostics=diagnostics if diagnostics is not None else {}
    diagnostics.update(beats=0,commands=0,external_before=0,external_after=0,unexpected_off=0)

    def done():
        return stop.exists() or clock() >= deadline or (preset=="welcome" and beat_index>=score.WELCOME_BEATS)

    def save():
        sig.atomic_json(journal, list(entries.values()))

    def status():
        sig.atomic_json(journal.with_name(STATUS),{"state":"playing","preset":preset,"token":session,"owned":len(entries),"diagnostics":diagnostics,"applied_controls":settings.public(score.BEAT)})

    def relinquish(rid):
        del voices[rid]  # Never rejoin, even if a later state looks familiar.
        if entries.pop(rid, None) is not None:
            save()

    def checkpoint():
        if lease is None: return
        receipt=priority_checkpoint(lease,session,sleep)
        if not isinstance(receipt,dict): return
        # Accept a changed quantized fingerprint only with the print cue's
        # exact before+verified after receipt and fresh exact current readback.
        for rid,value in receipt.items():
            entry=entries.get(rid)
            if (entry and isinstance(value,dict) and entry.get("expected_observed")==value.get("before")
                    and observed(lights,rid)==value.get("after")):
                entry["expected_observed"]=value["after"]
                save()

    while voices and not done():
        checkpoint()
        if done(): break
        beat = clock()
        settings=controls.load(journal.parent,session,default_controls) if session else default_controls
        lights.transition_ms=settings.fade(score.BEAT)
        notes=score.frame(beat_index,preset)
        issued = []
        for rid, voice in list(voices.items()):
            if done(): break
            previous = entries.get(rid)
            desired=voice.score_command(notes[voice.index],settings.brightness)
            if previous and previous["expected"]==desired:
                continue  # no unnecessary PUT, including unchanged baseline voices
            fingerprint = previous["expected_observed"] if previous else voice.before
            owned,actual=owns_for_write(lights,rid,fingerprint,sleep)
            if not owned:
                diagnostics["external_before"]+=1
                if actual is not None and not actual["on"]["on"] and fingerprint["on"]["on"]:
                    diagnostics["unexpected_off"]+=1
                relinquish(rid)
                continue
            if done(): break
            entry = {"id": rid, "before": voice.before, "expected": desired}
            if previous:
                entry["previous_observed"] = fingerprint
            if sig.unknown_off_level(voice.before):
                entry.update(off_hidden_unverified=True, restore_payload=sig.restore_command(voice.before))
            entries[rid] = entry
            save()  # Persist both possible outcomes before each replacement PUT.
            lights.set(rid, entry["expected"])
            issued.append(rid)
            diagnostics["commands"]+=1

        if not issued:
            if not voices or done(): break
            beat_index+=1
            diagnostics["beats"]+=1
            status()
            sleep(min(settings.beat(score.BEAT),max(0,deadline-clock())))
            continue
        # Even a stop or deadline cannot shorten the last lamp's transition.
        sleep(settings.fade(score.BEAT)/1000+.12)
        settled=settled_batch(lights,{rid:entries[rid] for rid in issued},sleep,external_ok=True,interval=.15,attempts=14)
        for rid in issued:
            entry = entries[rid]
            actual = settled[rid]
            if actual is None or not sig.matches(actual, entry["expected"]):
                if actual is not None and actual == entry.get("previous_observed"):
                    raise MelodyError("A light did not advance; ending the melody.")
                diagnostics["external_after"]+=1
                if actual is not None and not actual["on"]["on"]: diagnostics["unexpected_off"]+=1
                relinquish(rid)
                continue
            entry.pop("previous_observed", None)
            entry["expected_observed"] = actual
            save()
        checkpoint()
        beat_index+=1
        diagnostics["beats"]+=1
        status()
        # Device/network overhead may stretch the score, but never burst
        # through missed beats. The wall-clock deadline is still bounded.
        pause = min(beat + settings.beat(score.BEAT), deadline) - clock()
        if voices and pause > 0 and not done():
            sleep(pause)
    return "stopped" if stop.exists() else "expired" if clock() >= deadline or preset=="welcome" and beat_index>=score.WELCOME_BEATS else "inactive"


def restore(client, journal, allowed, sleep, *, restart=False):
    entries = sig.load_json(journal, [])
    if not isinstance(entries, list) or len(entries) > COUNT:
        raise MelodyError("Invalid melody journal; no restoration attempted.")
    seen = set()
    for entry in entries:
        rid, before = entry["id"], entry["before"]
        if (rid not in allowed or rid in seen or sig.snapshot(before) != before
                or entry.get("restore_payload", before) != sig.restore_command(before)
                or entry.get("off_hidden_unverified", False) != sig.unknown_off_level(before)):
            raise MelodyError("Unsafe journal or different light selection; refusing recovery.")
        seen.add(rid)
    # Includes Ctrl-C mid-sleep, a lost PUT response and a crash mid-restore.
    if entries and (restart or any("expected_observed" not in e for e in entries)):
        sleep(SETTLE)
    outcome = {}
    pending = sig.recover_locked(sig.Lights(client, RESTORE_MS), journal, allowed,
                                 sleeper=sleep, settle_sec=RESTORE_MS/1000 + .3, outcome=outcome, settle_read=settled_read)
    return {"pending": pending, **outcome}


def run(args, *, client=None, base=None, clock=time.monotonic, sleep=time.sleep):
    if client is not None or args.stop or not (args.apply or args.recover):
        return _run(args,client=client,base=base,clock=clock,sleep=sleep)
    with FastLocalClient(hue.load_config()) as client:
        return _run(args,client=client,base=base,clock=clock,sleep=sleep)


def _run(args, *, client=None, base=None, clock=time.monotonic, sleep=time.sleep):
    base = base or sig.private_dir()
    stop = base / STOP
    tweaks=any(x is not None for x in (args.brightness,args.tempo,args.smoothness,args.fade_ms)) or args.reset
    if args.adjust or args.status:
        if args.light or args.allow_off or args.minutes is not None or args.preset is not None or (args.status and tweaks):
            raise MelodyError("Use --adjust with control parameters, or --status alone.")
        try:
            if args.status:return controls.status(base,STATUS)
            return controls.adjust(base,brightness=args.brightness,tempo=args.tempo,smoothness=args.smoothness,fade_ms=args.fade_ms,reset=args.reset)
        except controls.ControlError as exc:raise MelodyError(str(exc)) from None
    initial_controls=None
    if tweaks:
        if not args.apply or args.reset:raise MelodyError("Control parameters require --adjust or an explicit --apply; reset is live only.")
        default=controls.defaults(score.BEAT,score.FADE_MS)
        try:initial_controls=controls.update_settings(default,default,brightness=args.brightness,tempo=args.tempo,
                                      smoothness=args.smoothness,fade_ms=args.fade_ms)
        except controls.ControlError as exc:raise MelodyError(str(exc)) from None
    if args.stop:
        if args.light or args.allow_off or args.minutes is not None or args.preset is not None:
            raise MelodyError("Use --stop alone.")
        stop.touch()
        return {"status": "stop_requested"}

    selectors = args.light or []
    if (len(selectors) != COUNT or any(not s.strip() for s in selectors)
            or len({s.casefold() for s in selectors}) != COUNT):
        raise MelodyError("Repeat --light exactly seven times with distinct names or IDs.")
    preset = args.preset or "ambient"
    if preset == "welcome" and args.minutes is not None:
        raise MelodyError("Welcome has a fixed 20-second melody; omit --minutes.")
    minutes = 20 if args.minutes is None else args.minutes
    duration = WELCOME_SECONDS if preset == "welcome" else minutes*60
    if not 0 < minutes <= 60:
        raise MelodyError("Duration must be positive and at most 60 minutes.")
    if args.recover and (args.allow_off or args.minutes is not None or args.preset is not None):
        raise MelodyError("Recovery needs only --recover and the seven selectors.")

    journal = base / sig.HOLIDAY_JOURNAL
    lease = EffectLease(base) if args.apply or args.recover else None
    lock = lease if lease is not None else nullcontext(True)
    with lock as acquired:
        if not acquired:
            raise MelodyError("Another effect owns the lights; nothing queued.")
        if args.recover and sig.load_json(base/sig.PRINT_JOURNAL,[])!=[]:
            raise MelodyError("Printer restoration pending; melody recovery not started.")
        if args.apply:
            if sig.holiday_pending(base):
                raise MelodyError("Pending melody journal; use --recover first.")
            if sig.load_json(base / sig.PRINT_JOURNAL, []) != []:
                raise MelodyError("Printer restoration pending; melody not started.")
            if stop.exists():
                stop.unlink()
                return {"status": "stopped"}

        client = client or hue.Client(hue.load_config())
        selected = select(client, selectors)
        ids = [r["id"] for r in selected]
        if args.recover:
            return {"status": "recovery", **restore(client, journal, ids, sleep, restart=True)}

        voices = prepare(selected, args.allow_off, preset)
        if not args.apply:
            return {"status": "dry-run", "minutes": duration/60, "period_seconds": score.PERIOD_BEATS*score.BEAT if preset == "ambient" else None,
                    "preset": preset, "duration_seconds": duration,
                    "fade_ms": score.FADE_MS, "beat_seconds":score.BEAT,
                    "levels": [voices[rid].level if rid in voices else None for rid in ids]}
        initial = len(voices)
        diagnostics={}
        session=uuid.uuid4().hex
        if session:
            # Publish startup settings before exposing the new active token,
            # under the same controller write lock used by live adjustments.
            with controls.edit_lock(base):
                if initial_controls is not None:controls.save_settings(base,session,initial_controls)
                sig.atomic_json(base/sig.AMBIENT_SESSION,{"token":session,"expiry":sig.utc_now().timestamp()+duration+60,"preset":preset,"control_version":controls.VERSION,
                    "nominal_beat":score.BEAT,"nominal_fade_ms":score.FADE_MS})
        try:
            status = play(sig.Lights(client, score.FADE_MS), voices, journal, stop,
                          duration, clock, sleep,lease=lease,session=session,diagnostics=diagnostics,preset=preset)
        except KeyboardInterrupt:
            status = "interrupted"
        finally:
            try:
                if not lease.acquired or sig.load_json(base/sig.PRINT_JOURNAL,[])!=[]:
                    raise MelodyError("Shared lighting restoration pending; no conflicting writes.")
                result = restore(client, journal, ids, sleep)
            finally:
                if session:
                    sig.marker_remove(base,sig.AMBIENT_SESSION,session)
                    controls.cleanup(base,session)
                stop.unlink(missing_ok=True)
        result["external_change"] += initial - len(voices)
        report={"status": status, "preset": preset, "skipped_off": COUNT-initial, **result, "diagnostics":diagnostics}
        sig.atomic_json(base/STATUS,report)
        return report


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default error can echo unrecognized selector values.
        super().error("Invalid arguments; see --help.")


def parser():
    p = Parser(description=__doc__, allow_abbrev=False)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Read-only preview (default)")
    mode.add_argument("--apply", action="store_true", help="Play once until stopped or time expires")
    mode.add_argument("--stop", action="store_true", help="Request a graceful stop; no bridge access")
    mode.add_argument("--recover", action="store_true", help="Conditionally restore a stranded run only")
    mode.add_argument("--adjust",action="store_true",help="Change a current supported melody at the next settled beat")
    mode.add_argument("--status",action="store_true",help="Read current requested and applied settings; no bridge access")
    p.add_argument("--brightness",type=float,help="Explicit live brightness ceiling, 1..30 percent")
    p.add_argument("--tempo",type=float,help="Live tempo multiplier, 0.5..1.5")
    p.add_argument("--smoothness",type=float,help="Live fraction of a beat for fading, 0.55..0.90")
    p.add_argument("--fade-ms",type=float,help="Absolute fade duration, 400..2500 ms; stretches beat if needed")
    p.add_argument("--reset",action="store_true",help="Restore live defaults (use with --adjust)")
    p.add_argument("--light", action="append", help="Exact light name or ID; repeat seven times in order")
    p.add_argument("--preset", choices=("ambient", "welcome"), help="Ambient loop (default) or short 20-second welcome")
    p.add_argument("--minutes", type=float, help="Maximum ambient play time, default 20, up to 60")
    p.add_argument("--allow-off", action="store_true", help="Permit waking initially off lamps")
    return p


def main(argv=None):
    try:
        result = run(parser().parse_args(argv))
        print(json.dumps(result, allow_nan=False))
        return int(bool(result.get("pending") or result.get("unverified")))
    except MelodyError as exc:
        message = str(exc)
    except (Exception, KeyboardInterrupt):
        message = "Operation interrupted or unavailable. Check selection; use --recover if pending."
    print(json.dumps({"error": message}), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
