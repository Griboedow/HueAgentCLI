"""A manually launched, seven-part Hue canon. No background service."""
from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
import json
import math
import re
import sys
import time
import uuid

import hue_agent as hue
import print_signal as sig
import ambient_design as ambient


COUNT = 7
PERIOD = ambient.PERIOD
WELCOME_SECONDS = 20.0
FRAME = ambient.FRAME
FADE_MS = ambient.FADE_MS
RESTORE_MS = 3000
SETTLE = FADE_MS / 1000 + 0.3
CAP = 20.0
STOP = "holiday-melody-stop"

# Generic rose/chrysanthemum palette: creamy ivory, peach-coral, pink, lilac, muted raspberry, ivory.
WELCOME_PALETTE = ((.3391,.3559),(.3953,.3531),(.3488,.3056),(.3192,.2949),(.3563,.2889),(.3391,.3559))


class MelodyError(hue.HueError):
    """Only fixed, non-identifying messages may be displayed."""


def palette(seconds, index=0):
    return ambient.palette(seconds,index)


def welcome_palette(seconds, index=0):
    """One floral welcome: a gentle peach/pink/lilac accent across seven voices."""
    # About 0.7s spacing. No abrupt wrap: the last note settles on warm ivory.
    transition = min(1.0, max(0.0, (seconds - index * .7) / 12.5))
    phase = transition * (len(WELCOME_PALETTE)-1)
    i = min(int(phase), len(WELCOME_PALETTE)-2)
    t = phase-i
    weight = t**3*(10-15*t+6*t*t)
    return tuple(x+(y-x)*weight for x,y in zip(WELCOME_PALETTE[i],WELCOME_PALETTE[i+1]))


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

    def command(self, seconds):
        point = welcome_palette(seconds,self.index) if self.preset == "welcome" else palette(seconds,self.index)
        x, y = sig.clip_xy(point, self.gamut)
        return {"on": {"on": True}, "dimming": {"brightness": self.level},
                "color": {"xy": {"x": round(x, 4), "y": round(y, 4)}}}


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
        voice = Voice(i, before, level, resource.get("color", {}).get("gamut"), preset)
        voice.command(0)  # Preflight every participating lamp before the first PUT.
        voices[resource["id"]] = voice
    return voices


def observed(lights, rid):
    resource = lights.get(rid)  # Transport failures must not discard the journal.
    try:
        return sig.snapshot(resource)
    except hue.HueError:
        return None  # An active scene/effect is not ours.


def settled_batch(lights, entries, sleep, *, external_ok=False):
    """Poll a whole frame together, accepting two consecutive identical
    bridge fingerprints, not merely an intermediate transition sample."""
    pending=dict(entries)
    results={}
    previous={}
    for attempt in range(8):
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
        if attempt<7: sleep(.30)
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


def play(lights, voices, journal, stop, seconds, clock, sleep, *, lease=None, session=None):
    entries = {}
    start = clock()
    deadline = start + seconds

    def done():
        return stop.exists() or clock() >= deadline

    def save():
        sig.atomic_json(journal, list(entries.values()))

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
        issued = []
        for rid, voice in list(voices.items()):
            if done():
                break
            previous = entries.get(rid)
            fingerprint = previous["expected_observed"] if previous else voice.before
            if observed(lights, rid) != fingerprint:
                relinquish(rid)
                continue
            if done():
                break
            entry = {"id": rid, "before": voice.before, "expected": voice.command(beat-start)}
            if previous:
                entry["previous_observed"] = fingerprint
            if sig.unknown_off_level(voice.before):
                entry.update(off_hidden_unverified=True, restore_payload=sig.restore_command(voice.before))
            entries[rid] = entry
            save()  # Persist both possible outcomes before each replacement PUT.
            lights.set(rid, entry["expected"])
            issued.append(rid)

        if not issued:
            break
        # Even a stop or deadline cannot shorten the last lamp's transition.
        sleep(SETTLE)
        settled=settled_batch(lights,{rid:entries[rid] for rid in issued},sleep,external_ok=True)
        for rid in issued:
            entry = entries[rid]
            actual = settled[rid]
            if actual is None or not sig.matches(actual, entry["expected"]):
                if actual is not None and actual == entry.get("previous_observed"):
                    raise MelodyError("A light did not advance; ending the melody.")
                relinquish(rid)
                continue
            entry.pop("previous_observed", None)
            entry["expected_observed"] = actual
            save()
        checkpoint()
        # Real elapsed time sets the phase; never burst through missed frames.
        pause = min(beat + FRAME, deadline) - clock()
        if voices and pause > 0 and not done():
            sleep(pause)
    return "stopped" if stop.exists() else "expired" if clock() >= deadline else "inactive"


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
    base = base or sig.private_dir()
    stop = base / STOP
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
            return {"status": "dry-run", "minutes": duration/60, "period_seconds": PERIOD if preset == "ambient" else None,
                    "preset": preset, "duration_seconds": duration,
                    "fade_ms": FADE_MS,
                    "levels": [voices[rid].level if rid in voices else None for rid in ids]}
        initial = len(voices)
        session=uuid.uuid4().hex if preset=="ambient" else None
        if session:
            sig.atomic_json(base/sig.AMBIENT_SESSION,{"token":session,"expiry":sig.utc_now().timestamp()+duration+60})
        try:
            status = play(sig.Lights(client, FADE_MS), voices, journal, stop,
                          duration, clock, sleep,lease=lease,session=session)
        except KeyboardInterrupt:
            status = "interrupted"
        finally:
            try:
                if not lease.acquired or sig.load_json(base/sig.PRINT_JOURNAL,[])!=[]:
                    raise MelodyError("Shared lighting restoration pending; no conflicting writes.")
                result = restore(client, journal, ids, sleep)
            finally:
                if session: sig.marker_remove(base,sig.AMBIENT_SESSION,session)
                stop.unlink(missing_ok=True)
        result["external_change"] += initial - len(voices)
        return {"status": status, "preset": preset, "skipped_off": COUNT-initial, **result}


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
