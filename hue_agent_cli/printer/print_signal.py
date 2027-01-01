"""Optional, passive Bambu print-completion â†’ quiet Hue island wave.

Requires explicit private configuration. Default is observe-only. No printer
publish/control, no cloud, no logging raw reports, credentials, or job names.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import errno
import uuid
import colorsys
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .. import hue_agent as hue
from .bambu_reports import Printer, ReportSubscriber, job_identity, current_filament_color, mapped_filament_colors, ACTIVE, NON_SUCCESS

UTC = dt.timezone.utc
MAX_HISTORY = 64
MAX_BRIGHTNESS = 15.0
OFF_CUE_LEVEL = 15.0
TRAIL_LEVEL = 3.0
PRINT_FADE_MS = 350
PRINT_RESTORE_MS = 600
PRINT_SETTLE_SEC = .45
PRINT_BEAT_HOLDS = (1.0, .62, .62, .68)
TRANSITION_MS = 500
STEP_SEC = 0.6
QUIET_GUARD_SEC = 30
PRINT_JOURNAL = "print-signal-restore.json"
HOLIDAY_JOURNAL = "holiday-melody-restore.json"
AMBIENT_SESSION = "holiday-ambient-session.json"
PRIORITY_REQUEST = "holiday-priority-request.json"
PRIORITY_YIELD = "holiday-priority-yield.json"
PRIORITY_RECOVERY = "holiday-priority-recovery.json"
PRIORITY_RESULT = "holiday-priority-result.json"
PRIORITY_WAIT = 10.0


def private_dir():
    return hue.config_path().parent


def atomic_json(path: Path, data):
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


@contextmanager
def effect_lock(directory: Path):
    """Nonblocking, process-scoped ownership, separate from the watcher lock.

    Keep the file in place. Closing the handle (including on process exit)
    releases the OS lock; the file's existence never implies ownership.
    """
    with (directory / "hue-effect.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)  # A byte-range lock may extend beyond EOF.
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            yield False
            return
        yield True


def holiday_pending(directory):
    # A crashed effect loses its OS lock but not its restoration claim.
    try:
        return load_json(directory / HOLIDAY_JOURNAL, []) != []
    except (ValueError, OSError):
        return True


def marker(directory, filename):
    try:
        value=load_json(directory/filename,{})
        return value if isinstance(value,dict) else {}
    except (ValueError,OSError):
        return {}


def marker_remove(directory, filename, token):
    """Owner-only cleanup, tolerate a short Windows reader sharing race."""
    path=directory/filename
    for attempt in range(6):
        # Ownership is rechecked after every failed unlink. A replacement token
        # must never be treated as ours, even if it appeared during retry.
        try:
            current=load_json(path,{})
            if not isinstance(current,dict) or current.get("token")!=token:
                return False
            path.unlink(missing_ok=True)
            return True
        except ValueError:
            return False
        except PermissionError as exc:
            if getattr(exc,"winerror",None)!=32:
                raise
            if attempt==5:
                return False
            time.sleep(.025*(attempt+1))
    return False


def active_ambient(directory, now):
    state=marker(directory,AMBIENT_SESSION)
    token=state.get("token")
    expiry=state.get("expiry",0)
    return token if isinstance(token,str) and isinstance(expiry,(int,float)) and now.timestamp()<expiry else None


def utc_now():
    return dt.datetime.now(UTC)


def local_prague(now: dt.datetime):
    """IANA zone when available; Windows fallback only on the exact Prague TZ."""
    try:
        return now.astimezone(ZoneInfo("Europe/Prague"))
    except ZoneInfoNotFoundError:
        if os.name == "nt":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation") as k:
                name, _ = winreg.QueryValueEx(k, "TimeZoneKeyName")
                try:
                    disabled, _ = winreg.QueryValueEx(k, "DynamicDaylightTimeDisabled")
                except FileNotFoundError:
                    disabled = 0
            if name.strip("\0") == "Central Europe Standard Time" and not disabled:
                return now.astimezone()
        raise hue.HueError("Cannot verify Europe/Prague timezone; signal suppressed.")


def open_hours(local: dt.datetime, *, start=9, end=23, guard=0):
    seconds = (local.hour * 60 + local.minute) * 60 + local.second + local.microsecond / 1e6
    return start * 3600 <= seconds < end * 3600 - guard


def permitted(now=None, *, guard=0):
    return open_hours(local_prague(now or utc_now()), guard=guard)


@dataclass
class Completion:
    job_hash: str
    observed_at: dt.datetime
    colors: tuple[str, ...]


@dataclass
class Detector:
    seen: set[str] = field(default_factory=set)
    armed: str | None = None
    color_buffer: list[str] = field(default_factory=list)
    mapped_palette: tuple[str, ...] = ()
    last_active: dt.datetime | None = None

    def reset_connection(self):
        self.armed, self.last_active = None, None
        self.color_buffer = []
        self.mapped_palette = ()

    def observe(self, report: dict, now: dt.datetime) -> Completion | None:
        state = report.get("gcode_state")
        identity = job_identity(report)
        if state in ACTIVE:
            # Partial status updates may omit identifiers. Never arm on those.
            if identity is not None:
                if identity != self.armed:
                    self.armed = identity
                    self.color_buffer = []
                    self.mapped_palette = ()
                self.last_active = now
            if self.armed and identity in {None, self.armed}:
                if identity == self.armed:
                    mapped=mapped_filament_colors(report)
                    if mapped: self.mapped_palette=mapped
                color = current_filament_color(report)
                if color and color not in self.color_buffer and len(self.color_buffer) < 8:
                    self.color_buffer.append(color)
            return None
        if state in NON_SUCCESS:
            self.armed, self.last_active = None, None
            self.color_buffer = []
            self.mapped_palette = ()
            return None
        if state != "FINISH":
            # An unrelated job identity between explicit lifecycle updates
            # invalidates the previously armed transition.
            if identity and self.armed and identity != self.armed:
                self.armed, self.last_active = None, None
                self.color_buffer = []
                self.mapped_palette = ()
            return None
        target, last, colors = self.armed, self.last_active, self.mapped_palette or (mapped_filament_colors(report) if identity == self.armed else ()) or tuple(self.color_buffer)
        self.armed, self.last_active = None, None
        self.color_buffer = []
        self.mapped_palette = ()
        # Explicit terminal report AND same real job identity AND fresh observed
        # active state. A stale FINISH at startup or a failed/cancelled job cannot
        # arm the watcher. Fail closed if identity or error semantics are unknown.
        if (not target or identity != target or not last or target in self.seen
                or (now - last).total_seconds() > 900):
            return None
        if report.get("print_error", 0) not in (0, "0", "0x0", None):
            return None
        self.seen.add(target)
        return Completion(target, now, colors)


def config():
    try:
        p = private_dir() / "print-signal-private.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        serial = d["printer_serial"]
        if not isinstance(serial, str) or not re.fullmatch(r"[A-Za-z0-9]{10,30}", serial):
            raise hue.HueError("Invalid configured printer.")
        code = hue.dpapi(base64.b64decode(d["printer_code_dpapi"], validate=True), True).decode()
        if not code:
            raise hue.HueError("Printer credential unavailable.")
        ca = Path(d["printer_ca"])
        if not ca.is_file():
            raise hue.HueError("Vendor printer trust bundle unavailable.")
        ids = d["light_ids"]
        if not isinstance(ids, list) or len(ids) != 4 or len(set(ids)) != 4 or not all(
            isinstance(i, str) and re.fullmatch(r"[a-fA-F0-9-]{36}", i) for i in ids
        ):
            raise hue.HueError("Exactly four distinct explicit light IDs are required.")
        if (d.get("timezone"), d.get("hours_start"), d.get("hours_end")) != ("Europe/Prague", 9, 23):
            raise hue.HueError("Required Prague quiet hours are not configured.")
        return Printer(hue.private_ip(d["printer_host"]), serial, code, ca), ids
    except (OSError, KeyError, ValueError, TypeError, UnicodeError):
        raise hue.HueError("Private print-signal configuration missing or invalid.") from None


def snapshot(resource: dict) -> dict:
    if resource.get("effects", {}).get("status") not in (None, "no_effect"):
        raise hue.HueError("Active effects are not overwritten.")
    if resource.get("dynamics", {}).get("status") not in (None, "none"):
        raise hue.HueError("Dynamic lighting is not overwritten.")
    on = resource.get("on", {}).get("on")
    level = resource.get("dimming", {}).get("brightness")
    if not isinstance(on, bool) or not isinstance(level, (int, float)) or not math.isfinite(level):
        raise hue.HueError("Required light controls unavailable.")
    data = {"on": {"on": on}, "dimming": {"brightness": float(level)}}
    ct = resource.get("color_temperature", {})
    xy = resource.get("color", {}).get("xy")
    if ct.get("mirek_valid") is True and isinstance(ct.get("mirek"), int):
        data["color_temperature"] = {"mirek": ct["mirek"]}
    elif isinstance(xy, dict) and all(isinstance(xy.get(k), (int, float)) for k in ("x", "y")):
        data["color"] = {"xy": {"x": xy["x"], "y": xy["y"]}}
    elif isinstance(ct.get("mirek"), int):
        data["color_temperature"] = {"mirek": ct["mirek"]}
    else:
        raise hue.HueError("Cannot safely restore the active light color.")
    return data


def matches(actual: dict, expected: dict):
    """Tight tolerance for bridge quantization only; compare active color mode."""
    if actual.keys() != expected.keys():
        return False
    if actual["on"] != expected["on"]:
        return False
    if abs(actual["dimming"]["brightness"] - expected["dimming"]["brightness"]) > 0.7:
        return False
    if "color" in expected:
        return all(abs(actual["color"]["xy"][k] - expected["color"]["xy"][k]) <= 0.004
                   for k in ("x", "y"))
    return abs(actual["color_temperature"]["mirek"] - expected["color_temperature"]["mirek"]) <= 2


def color_xy(hex_color):
    """Pastel sRGB â†’ CIE xy. White mix deliberately reduces saturation."""
    source = [int(hex_color[i:i+2],16)/255 for i in (0,2,4)]
    h,s,v = colorsys.rgb_to_hsv(*source)
    # Match the hue of pastel filaments but give the light a visible tint.
    # Neutral white/gray (or black) stay neutral, never acquire invented hues.
    if s >= .10 and v >= .10:
        source = colorsys.hsv_to_rgb(h,s + (1-s)*.45,v)
    rgb = [v * .95 + .05 for v in source]
    linear = [v/12.92 if v <= .04045 else ((v+.055)/1.055)**2.4 for v in rgb]
    r,g,b = linear
    X = .4124564*r + .3575761*g + .1804375*b
    Y = .2126729*r + .7151522*g + .0721750*b
    Z = .0193339*r + .1191920*g + .9503041*b
    return X/(X+Y+Z), Y/(X+Y+Z)


def clip_xy(point, gamut):
    """Nearest point of advertised Hue triangle if outside it."""
    try:
        a,b,c = [(float(gamut[k]["x"]),float(gamut[k]["y"])) for k in ("red","green","blue")]
    except (KeyError, ValueError, TypeError):
        raise hue.HueError("Color gamut unknown; refuse unbounded color update.") from None
    def cross(a,b,p):
        return (b[0]-a[0])*(p[1]-a[1])-(b[1]-a[1])*(p[0]-a[0])
    signs = [cross(a,b,point),cross(b,c,point),cross(c,a,point)]
    if not (min(signs)<0<max(signs)):
        return point
    def segment(a,b):
        dx,dy=b[0]-a[0],b[1]-a[1]
        q=((point[0]-a[0])*dx+(point[1]-a[1])*dy)/(dx*dx+dy*dy)
        q=max(0,min(1,q))
        return a[0]+q*dx,a[1]+q*dy
    options=[segment(a,b),segment(b,c),segment(c,a)]
    return min(options,key=lambda p:(p[0]-point[0])**2+(p[1]-point[1])**2)


def unknown_off_level(before):
    return not before["on"]["on"] and before["dimming"]["brightness"] <= 0


def wave_payload(resource: dict, before: dict, index: int, colors: tuple[str, ...], *, allow_off=False, accent=True):
    if unknown_off_level(before):
        if not allow_off:
            raise hue.HueError("Off light has no restorable remembered brightness.")
        level = OFF_CUE_LEVEL
    else:
        level = min(MAX_BRIGHTNESS, before["dimming"]["brightness"])
    minimum = resource.get("dimming", {}).get("min_dim_level") or 1
    if level < minimum:
        raise hue.HueError("Target's minimum level exceeds the soft signal limit.")
    if not accent:
        # A low colored trail, never brighter than the accent or prior level.
        level = min(level, max(minimum, min(TRAIL_LEVEL, level * .2)))
    result = {"on": {"on": True}, "dimming": {"brightness": level}}
    if "color" in resource and resource["color"].get("gamut"):
        palette = colors if colors else ("6BCB83", "FFD6A0")
        point = color_xy(palette[index % len(palette)])
        x,y = clip_xy(point, resource["color"]["gamut"])
        result["color"] = {"xy": {"x":round(x,4),"y":round(y,4)}}
    elif "color_temperature" in resource:
        desired = (330, 400)[index % 2]
        bounds = resource["color_temperature"].get("mirek_schema",{})
        lo, hi = bounds.get("mirek_minimum",153), bounds.get("mirek_maximum",500)
        result["color_temperature"] = {"mirek": max(lo,min(hi,desired))}
    else:
        raise hue.HueError("No compatible subtle color effect.")
    return result


class Lights:
    def __init__(self, client, transition_ms=TRANSITION_MS):
        self.client=client
        self.transition_ms=transition_ms

    def get(self, rid):
        if not re.fullmatch(r"[a-fA-F0-9-]{36}", rid):
            raise hue.HueError("Invalid configured light ID.")
        data=self.client._data(self.client.request("GET",f"/clip/v2/resource/light/{rid}"))
        if len(data)!=1 or data[0].get("id") != rid:
            raise hue.HueError("Configured light unavailable.")
        return data[0]

    def set(self,rid,payload):
        self.client.update("light",rid,{**payload,"dynamics":{"duration":self.transition_ms}})


def visible_off_matches(actual,before):
    """Off hides the remembered level; check true off and exact visible color mode."""
    if actual["on"]["on"] or before["on"]["on"]:
        return False
    comparison={**actual,"dimming":before["dimming"]}
    return matches(comparison,before)


def restore_command(before,cached_level=None):
    if not unknown_off_level(before):
        return before
    # Brightness zero is not a valid reversible dimming target. For an
    # explicitly allowed off cue, restore power/color and only a previously
    # observed valid level if available, never claim the hidden value proven.
    payload={k:v for k,v in before.items() if k!="dimming"}
    if isinstance(cached_level,(int,float)) and 1<=cached_level<=100:
        payload["dimming"]={"brightness":cached_level}
    return payload


def sample_levels_guarded(lights,ids,cache,now,base):
    with effect_lock(base) as acquired:
        if not acquired or holiday_pending(base):
            cache.clear()
            return
        sample_levels(lights,ids,cache,now)


def sample_levels(lights,ids,cache,now):
    """Latest actual on level only, no timeline/history and no occupancy inference."""
    for rid in ids:
        try:
            r=lights.get(rid)
            s=snapshot(r)
        except (hue.HueError,OSError):
            continue
        if s["on"]["on"] and 1<=s["dimming"]["brightness"]<=100:
            cache[rid]={"level":s["dimming"]["brightness"],"at":now,"off_seen":None}
        elif rid in cache and cache[rid]["off_seen"] is None:
            # Only trust an observed onâ†’off transition in consecutive recent
            # samples. Keep one level, never store the underlying events.
            if (now-cache[rid]["at"]).total_seconds()<=65:
                cache[rid]["off_seen"]=now
            else:
                del cache[rid]


def cached_off_level(cache,rid,now):
    item=cache.get(rid)
    if item and item.get("off_seen") is not None and (now-item["off_seen"]).total_seconds()<=1800:
        return item.get("level")
    return None


def recover(lights, journal: Path, allowed_ids, *, sleeper=time.sleep, outcome=None):
    """Watcher startup, heartbeat, disconnect and shutdown all use this gate."""
    with effect_lock(journal.parent) as acquired:
        if not acquired or (holiday_pending(journal.parent) and not marker(journal.parent,PRIORITY_RECOVERY)):
            return len(load_json(journal, []))
        remaining=recover_locked(lights, journal, allowed_ids, sleeper=sleeper, outcome=outcome)
        if not remaining:
            (journal.parent/PRIORITY_RECOVERY).unlink(missing_ok=True)
        return remaining


class PrintTransitionPending(hue.HueError):
    """The bridge did not settle to a static read; not proof of manual change."""


def print_static_read(lights, rid, expected, sleeper):
    """Bounded two-read agreement, with ordinary Hue quantization tolerance.

    Return a stable matching state early. A stable *different* state is only
    returned after the full settle window, and is never adopted as our state.
    A persistent dynamic/unstable reading remains pending instead of guessing.
    Explicit externally chosen effects are never overwritten.
    """
    previous=None
    stable=False
    for attempt in range(8):
        resource=lights.get(rid)
        if resource.get("effects",{}).get("status") not in (None,"no_effect"):
            raise hue.HueError("External light effect is active.")
        try:actual=snapshot(resource)
        except hue.HueError:actual=None
        stable=actual is not None and previous is not None and matches(actual,previous)
        if stable and (matches(actual,expected) or
                (not expected["on"]["on"] and expected["dimming"]["brightness"]==0 and visible_off_matches(actual,expected))):
            return actual
        previous=actual
        if attempt<7:sleeper(.12)
    if stable:return previous
    raise PrintTransitionPending("Light readback did not settle; keep conditional restoration pending.")


def _owned(actual, entry):
    if "expected_observed" in entry:
        observed=entry["expected_observed"]
        if actual==observed:return True
        # Only a settled print read may use the existing quantization tolerance;
        # require agreement with BOTH the command and its observed fingerprint.
        # Holiday/other callers keep their independent exact ownership policy.
        return entry.get("print_cue") is True and matches(actual,observed) and matches(actual,entry["expected"])
    # An interrupted replacement PUT might never have reached the bridge.
    return (actual == entry.get("previous_observed") or actual == entry.get("previous_expected")
            or matches(actual, entry["expected"]))


def recover_locked(lights, journal: Path, allowed_ids, *, sleeper=time.sleep, outcome=None,
                   settle_sec=STEP_SEC, settle_read=None, verified_states=None):
    """Conditional restore. Caller must hold effect_lock through verification."""
    entries=load_json(journal,[])
    if not isinstance(entries,list):
        raise hue.HueError("Restoration journal invalid.")
    pending=[]
    result = {"verified":0,"external_change":0,"unverified":0,"hidden_level_unverified":0}
    for entry in list(entries):
        if (not isinstance(entry,dict) or entry.get("id") not in allowed_ids
                or "before" not in entry or "expected" not in entry):
            raise hue.HueError("Invalid restoration target.")
    for i,entry in enumerate(entries):
        rid=entry["id"]
        try:
            readback=settle_read or (print_static_read if entry.get("print_cue") is True else None)
            # Print may still be fading or returning quantized values from a
            # prior PUT; the journal remains pending on an unstable read.
            if entry.get("print_cue") is True:
                try:
                    actual=print_static_read(lights,rid,entry["expected"],sleeper)
                except PrintTransitionPending:
                    pending.append(entry)
                    atomic_json(journal,pending+entries[i+1:])
                    continue
                except hue.HueError as exc:
                    # Confirm an explicit active effect before classifying a
                    # conflict; network/unavailable states remain retryable.
                    resource=lights.get(rid)
                    if resource.get("effects",{}).get("status") in (None,"no_effect"):
                        raise exc
                    result["external_change"]+=1
                    atomic_json(journal,pending+entries[i+1:])
                    continue
            else:
                resource=lights.get(rid)
                try:
                    actual=snapshot(resource)
                except hue.HueError:
                    result["external_change"]+=1
                    atomic_json(journal,pending+entries[i+1:])
                    continue
            owned=_owned(actual,entry)
            off_unknown=entry.get("off_hidden_unverified") is True
            intermediate=entry.get("off_intermediate")
            if intermediate and visible_off_matches(actual,intermediate):
                owned=True
            if (actual==entry["before"] or (entry.get("print_cue") is True and matches(actual,entry["before"]))
                    or (off_unknown and visible_off_matches(actual,entry["before"]))):
                result["hidden_level_unverified" if off_unknown else "verified"]+=1
                if verified_states is not None and not off_unknown:
                    verified_states[rid]={"before":entry["before"],"after":actual}
            elif owned:
                restore=entry.get("restore_payload",entry["before"])
                # If an off-light cache contains a brighter remembered level,
                # first confirm the lamp is OFF before restoring that level;
                # never briefly raise it above the notification cap.
                restore_level=restore.get("dimming",{}).get("brightness",0)
                if not entry["before"]["on"]["on"] and restore_level>MAX_BRIGHTNESS and actual["on"]["on"]:
                    entry["off_intermediate"]={**actual,"on":{"on":False}}
                    atomic_json(journal,pending+entries[i:])
                    lights.set(rid,{"on":{"on":False}})
                    sleeper(settle_sec)
                    actual=readback(lights,rid,entry["off_intermediate"],sleeper) if readback else snapshot(lights.get(rid))
                    if not visible_off_matches(actual,entry["off_intermediate"]):
                        if _owned(actual,entry):
                            pending.append(entry)
                        else:
                            result["external_change"]+=1
                        atomic_json(journal,pending+entries[i+1:])
                        continue
                lights.set(rid,restore)
                sleeper(settle_sec)
                restored=readback(lights,rid,entry["before"],sleeper) if readback else snapshot(lights.get(rid))
                # Readback must confirm on/off, dimming and active color mode.
                hidden_after_off=(entry.get("print_cue") is True and not entry["before"]["on"]["on"]
                                  and restored["dimming"]["brightness"]<=0
                                  and visible_off_matches(restored,entry["before"]))
                if matches(restored,entry["before"]) or ((off_unknown or hidden_after_off) and visible_off_matches(restored,entry["before"])):
                    result["hidden_level_unverified" if off_unknown or hidden_after_off else "verified"]+=1
                    if verified_states is not None and not off_unknown and not hidden_after_off:
                        verified_states[rid]={"before":entry["before"],"after":restored}
                elif (_owned(restored,entry)
                      or (entry.get("off_intermediate") and visible_off_matches(restored,entry["off_intermediate"]))):
                    pending.append(entry)
                else:
                    # Do not claim exact restoration and do not fight a state
                    # we no longer own (manual edit or unconfirmed device state).
                    result["unverified"]+=1
            else:
                result["external_change"]+=1
        except (hue.HueError,OSError,EOFError):
            pending.append(entry)
        atomic_json(journal,pending+entries[i+1:])
    if outcome is not None:
        outcome.update(result)
    return len(pending)

def signal(lights, ids, completion: Completion, journal: Path,
           *, clock=utc_now, sleeper=time.sleep, allow=permitted, allow_off=False, level_cache=None):
    # The watcher has already committed the job hash. No durable replay.
    base=journal.parent
    now=clock()
    if (now-completion.observed_at).total_seconds()>5 or not allow(now,guard=QUIET_GUARD_SEC):
        return "suppressed"
    with effect_lock(base) as acquired:
        if acquired and not holiday_pending(base):
            return _signal_locked(lights,ids,completion,journal,clock,sleeper,allow,allow_off,level_cache)
    session=active_ambient(base,now)
    if not session:
        return "suppressed_busy"
    # A live request only. Ambient must acknowledge from an actual settled
    # frame and release its OS lock. A crashed/stale session cannot grant access.
    token=uuid.uuid4().hex
    request={"token":token,"session":session,"deadline":now.timestamp()+PRIORITY_WAIT}
    atomic_json(base/PRIORITY_REQUEST,request)
    try:
        for _ in range(50):
            if clock().timestamp()>request["deadline"] or not allow(clock(),guard=QUIET_GUARD_SEC):
                break
            if marker(base,PRIORITY_YIELD)==request and active_ambient(base,clock())==session:
                with effect_lock(base) as acquired:
                    if acquired and marker(base,PRIORITY_YIELD)==request and marker(base,PRIORITY_REQUEST)==request:
                        # A pending printer journal may recover only while the
                        # holiday is suspended; retained if transfer fails.
                        atomic_json(base/PRIORITY_RECOVERY,{"token":token})
                        receipt={}
                        try:
                            return _signal_locked(lights,ids,completion,journal,clock,sleeper,allow,allow_off,
                                                  level_cache,start_age=PRIORITY_WAIT+2,total_age=PRIORITY_WAIT+12,
                                                  handoff_receipt=receipt)
                        finally:
                            if load_json(journal,[])==[]:
                                atomic_json(base/PRIORITY_RESULT,{"token":token,"states":receipt})
                                marker_remove(base,PRIORITY_RECOVERY,token)
            sleeper(.2)
        return "suppressed_busy"
    finally:
        marker_remove(base,PRIORITY_REQUEST,token)


class PreflightError(hue.HueError):
    """Only fixed codes may enter completion history."""

    def __init__(self, code):
        self.code=code if code in ("preflight_transport","preflight_read","preflight_state") else "signal_other"
        super().__init__(self.code)


def _signal_locked(lights, ids, completion, journal, clock, sleeper, allow, allow_off, level_cache,
                   *, start_age=5,total_age=12,handoff_receipt=None):
    # No late replay: actual FINISH must have been observed moments ago.
    now=clock()
    if (now-completion.observed_at).total_seconds()>start_age or not allow(now,guard=QUIET_GUARD_SEC):
        return "suppressed"
    if recover_locked(lights,journal,ids,sleeper=sleeper):
        return "unrestored_previous"
    # Preflight every payload and restorable state before ANY write. A lamp
    # reporting zero/below-minimum remembered level cannot be restored exactly.
    originals=[]
    retried=False
    for i,rid in enumerate(ids):
        while True:
            try:
                r=lights.get(rid)
                break
            except hue.HueTransportError:
                # One interrupted GET per cue, before any journal entry or PUT.
                if retried:
                    raise PreflightError("preflight_transport") from None
                retried=True
                sleeper(.2)
                now=clock()
                if (now-completion.observed_at).total_seconds()>start_age or not allow(now,guard=QUIET_GUARD_SEC):
                    return "suppressed"
            except (hue.HueError,OSError,EOFError):
                raise PreflightError("preflight_read") from None
        try:
            before=snapshot(r)
        except hue.HueError:
            raise PreflightError("preflight_state") from None
        try:
            wave_payload(r,before,i,completion.colors,allow_off=allow_off)
        except hue.HueError:
            return "suppressed_unrestorable"
        originals.append((rid,before))
    entries=[]
    by_id={}
    active=None

    def in_window():
        elapsed=(clock()-completion.observed_at).total_seconds()
        return (entries or elapsed<=start_age) and elapsed<=total_age and allow(clock(),guard=QUIET_GUARD_SEC-8)

    def write_note(index, accent):
        rid,before=originals[index%len(originals)]
        if not in_window():return None
        resource=lights.get(rid)
        entry=by_id.get(rid)
        target=entry["expected"] if entry is not None else before
        fingerprint=entry.get("expected_observed") if entry is not None else before
        try:actual=snapshot(resource)
        except hue.HueError:actual=None
        # An exact static fingerprint was already settled; no redundant polling.
        # Only a drift or dynamic report needs fresh bounded settlement.
        if actual is None or actual!=fingerprint:
            try:
                actual=print_static_read(lights,rid,target,sleeper)
            except PrintTransitionPending:
                return None
        if entry is None:
            if not accent or index>=len(originals) or not matches(actual,before): return None
            before=actual # retain actual compatible state immediately before first write
            if not entries and (clock()-completion.observed_at).total_seconds()>start_age:return None
            desired=wave_payload(resource,before,index,completion.colors,allow_off=allow_off)
            if not in_window():return None
            entry={"id":rid,"before":before,"expected":desired,"print_cue":True}
            if unknown_off_level(before):
                cached=cached_off_level(level_cache or {},rid,clock())
                entry.update(off_hidden_unverified=True,restore_payload=restore_command(before,cached))
            entries.append(entry); by_id[rid]=entry
        else:
            prior=entry.get("expected_observed")
            if prior is None or not _owned(actual,entry):return None
            before=entry["before"]
            desired=wave_payload(resource,before,index,completion.colors,allow_off=allow_off,accent=accent)
            if not in_window():return None
            # Both previous and new fingerprints survive a lost replacement PUT.
            # Never claim ownership of a mismatching/manual state.
            entry["previous_expected"]=actual
            entry["expected"]=desired
            entry.pop("expected_observed",None)
        atomic_json(journal,entries)
        lights.set(rid,desired)
        return entry

    def confirm(issued):
        if not issued:return
        # Decay and accent overlap; a normal beat has just one transition delay.
        # Readback then requires two compatible static reads, not an in-flight
        # value which happens to sit within the requested quantization range.
        sleeper(PRINT_SETTLE_SEC)
        unsettled=list(issued)
        previous={}
        for attempt in range(8):
            for entry in list(unsettled):
                rid=entry["id"]
                try:
                    settled=snapshot(lights.get(rid))
                except hue.HueError:
                    settled=None
                prior=previous.get(rid)
                if settled is not None and prior is not None and matches(settled,prior) and matches(settled,entry["expected"]):
                    entry["expected_observed"]=settled
                    entry.pop("previous_expected",None)
                    atomic_json(journal,entries)
                    unsettled.remove(entry)
                else:
                    previous[rid]=settled
            if not unsettled or attempt==7:break
            sleeper(.12)

    old_transition=getattr(lights,"transition_ms",None)
    try:
        if old_transition is not None:lights.transition_ms=PRINT_FADE_MS
        count=max(len(originals),min(8,len(completion.colors)))
        for index in range(count):
            if not in_window():break
            beat=clock()
            issued=[]
            if active is not None:
                trail=write_note(active,False)
                if trail is not None:issued.append(trail)
                active=None
            note=write_note(index,True)
            if note is not None:
                active=index
                issued.append(note)
            confirm(issued)
            remain=PRINT_BEAT_HOLDS[index%4]-(clock()-beat).total_seconds()
            if remain>0:sleeper(remain)
        # Like the original bell: last note holds briefly, then softens. No new
        # write beyond the existing completion/quiet-time window.
        sleeper(.22)
        if active is not None and in_window():
            trail=write_note(active,False)
            confirm([trail] if trail is not None else [])
    finally:
        outcome={}
        # A transport error between the paired writes can leave a fade in flight.
        # Wait its normal duration before conditional recovery; never assume it
        # reached either requested state if the readback disagrees.
        if entries:sleeper(.60)
        if old_transition is not None:lights.transition_ms=PRINT_RESTORE_MS
        try:
            remaining=recover_locked(lights,journal,ids,sleeper=sleeper,outcome=outcome,
                                     settle_sec=.9,verified_states=handoff_receipt)
        finally:
            if old_transition is not None:lights.transition_ms=old_transition
    if remaining:
        return "restore_pending"
    if outcome["unverified"]:
        return "restore_unverified"
    if outcome["external_change"]:
        return "external_change_preserved"
    if outcome["hidden_level_unverified"]:
        return "off_restored_hidden_level_unverified"
    return "signaled" if entries else "unchanged"


def mark_history(path, records, completion, result):
    records.append({"job_hash":completion.job_hash,"finished_at":completion.observed_at.isoformat(),
                    "result":result,"known_color_count":len(completion.colors)})
    del records[:-MAX_HISTORY]
    atomic_json(path,records)


def watcher(apply=False):
    printer,ids=config()
    base=private_dir()
    allow_off=load_json(base/"print-signal-private.json",{}).get("allow_off_cue") is True
    level_cache={}
    history=base/("print-signal-history.json" if apply else "print-signal-observe-history.json")
    status=base/("print-signal-status.json" if apply else "print-signal-observe-status.json")
    journal=base/PRINT_JOURNAL
    stop=base/("print-signal-stop" if apply else "print-signal-stop-observe")
    records=load_json(history,[])
    if not isinstance(records,list):
        raise hue.HueError("Completion history invalid; refuse to signal.")
    detector=Detector(seen={x["job_hash"] for x in records})
    lights=Lights(hue.Client(hue.load_config())) if apply else None
    last_status=0.0
    last_state=None
    delay=2
    mode="active" if apply else "observe"

    def update_status(state, extra=None):
        data={"mode":mode,"state":state,"checked_at":utc_now().isoformat(),
              "armed":bool(detector.armed),"known_color_count":len(detector.mapped_palette or detector.color_buffer)}
        if extra:
            data.update(extra)
        atomic_json(status,data)

    # A previous interrupted signal can only be conditionally restored.
    if apply:
        recover(lights,journal,ids)
        if allow_off:
            sample_levels_guarded(lights,ids,level_cache,utc_now(),base)

    while not stop.exists():
        try:
            update_status("connecting")
            detector.reset_connection()
            with ReportSubscriber(printer) as reports:
                delay=2
                last_state=None
                for report in reports.reports(heartbeat=True):
                    if stop.exists():
                        break
                    now=utc_now()
                    completion=detector.observe(report,now) if report else None
                    state=(report or {}).get("gcode_state") or last_state or "connected"
                    if completion:
                        # Commit dedup before any light changes; never replay a
                        # signal after restart or on failures.
                        mark_history(history,records,completion,"committed" if apply else "observed")
                        result="observed"
                        if apply:
                            try:
                                result=signal(lights,ids,completion,journal,clock=utc_now,sleeper=time.sleep,
                                              allow_off=allow_off,level_cache=level_cache)
                            except PreflightError as exc:
                                result="signal_error"
                                records[-1]["error_code"]=exc.code
                            except (hue.HueError,OSError,EOFError):
                                result="signal_error"
                                records[-1]["error_code"]="signal_other"
                            records[-1]["result"]=result
                            atomic_json(history,records)
                        update_status(state,{"last_completion":records[-1]})
                        last_status=time.monotonic()
                    elif state!=last_state or time.monotonic()-last_status>=30:
                        if apply and load_json(journal,[]):
                            recover(lights,journal,ids)
                        if apply and allow_off:
                            sample_levels_guarded(lights,ids,level_cache,now,base)
                        update_status(state,{"last_completion":records[-1] if records else None})
                        last_status=time.monotonic()
                    last_state=state
        except (hue.HueError,OSError,EOFError,UnicodeError) as exc:
            # Bounded compact status only, no raw error or data. Retry slowly.
            detector.reset_connection()
            update_status("disconnected",{"error_type":type(exc).__name__})
            if apply and load_json(journal,[]):
                try:
                    recover(lights,journal,ids)
                except (hue.HueError,OSError,EOFError):
                    pass
            # Bounded backoff, checking the stop marker without busy polling.
            for _ in range(delay):
                if stop.exists():
                    break
                time.sleep(1)
            delay=min(delay*2,60)
    remaining=0
    if apply:
        try:
            remaining=recover(lights,journal,ids)
        except (hue.HueError,OSError):
            remaining=len(load_json(journal,[]))
    update_status("stopped",{"restore_pending":remaining})


class WatchLock:
    """One local Windows process per mode; no stale PID lock after crash."""
    def __init__(self, path):
        self.path=path
        self.f=None

    def __enter__(self):
        if os.name!="nt":
            raise hue.HueError("Private DPAPI watcher runs on Windows.")
        import msvcrt
        self.f=self.path.open("a+b")
        if self.f.tell()==0:
            self.f.write(b"0");self.f.flush()
        self.f.seek(0)
        try:
            msvcrt.locking(self.f.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            self.f.close()
            raise hue.HueError("A watcher is already running.") from None
        return self

    def __exit__(self,*_):
        import msvcrt
        self.f.seek(0)
        try:msvcrt.locking(self.f.fileno(),msvcrt.LK_UNLCK,1)
        finally:self.f.close()


def configure_interactive(args):
    """Manual setup for other users, never extract or print a stored access code."""
    import getpass
    if not all((args.printer_host,args.printer_serial,args.printer_ca)) or len(args.light or [])!=4:
        raise hue.HueError("Setup requires host, serial, installed vendor CA and exactly four light selectors.")
    if not re.fullmatch(r"[A-Za-z0-9]{10,30}",args.printer_serial):
        raise hue.HueError("Invalid printer serial.")
    host=hue.private_ip(args.printer_host)
    ca=Path(args.printer_ca).resolve()
    if not ca.is_file():
        raise hue.HueError("Installed vendor printer CA not found.")
    path=private_dir()/"print-signal-private.json"
    if path.exists() and not args.replace:
        raise hue.HueError("Private configuration already exists. Use --replace explicitly.")
    # Resolve exact names/IDs using the already-authorized Hue configuration;
    # reject duplicate targets before requesting a printer credential.
    client=hue.Client(hue.load_config())
    resources=client.resources("light")
    ids=[]
    for selector in args.light:
        r=hue.pick(resources,selector,"light")
        # Owner may explicitly allow the best-effort off cue. Otherwise the
        # source can still be configured while the lamps are currently off.
        snapshot(r)
        ids.append(r["id"])
    if len(set(ids))!=4:
        raise hue.HueError("Four unique lights required.")
    code=getpass.getpass("Authorized Bambu LAN access code (hidden): ")
    if not code:
        raise hue.HueError("No access code supplied.")
    printer=Printer(host,args.printer_serial,code,ca)
    with ReportSubscriber(printer) as sub:
        sample=next(sub.reports(max_wait=15),None)
        if sample is None:
            raise hue.HueError("No real printer report received.")
    local_prague(utc_now())
    data={"printer_host":host,"printer_serial":args.printer_serial,
          "printer_code_dpapi":base64.b64encode(hue.dpapi(code.encode())).decode(),
          "printer_ca":str(ca),"light_ids":ids,"timezone":"Europe/Prague","hours_start":9,"hours_end":23,
          "allow_off_cue":bool(args.allow_off_cue)}
    path.parent.mkdir(parents=True,exist_ok=True)
    atomic_json(path,data)
    return {"configured":True,"lights":4,"report_received":True}


def main():
    parser=argparse.ArgumentParser(description="Passive print completion watcher; no printer commands.")
    parser.add_argument("--apply",action="store_true",help="Enable actual authorized four-light signal; default observe-only")
    parser.add_argument("--check-config",action="store_true")
    parser.add_argument("--configure",action="store_true",help="Interactive private setup")
    parser.add_argument("--printer-host")
    parser.add_argument("--printer-serial")
    parser.add_argument("--printer-ca")
    parser.add_argument("--light",action="append",help="Exact light name or ID; repeat four times")
    parser.add_argument("--replace",action="store_true")
    parser.add_argument("--allow-off-cue",action="store_true",help="Setup only: owner permits 15 percent temporary cue from off despite unverified hidden brightness")
    args=parser.parse_args()
    try:
        if args.configure:
            if args.apply or args.check_config:
                raise hue.HueError("Setup cannot apply lighting changes.")
            print(json.dumps(configure_interactive(args)))
        elif args.check_config:
            printer,ids=config()
            # Verify only read-only TLS/subscribe; no physical changes.
            with ReportSubscriber(printer) as sub:
                sample=next(sub.reports(max_wait=15),None)
                if sample is None:
                    raise hue.HueError("No current printer status received.")
            local_prague(utc_now())
            lights=Lights(hue.Client(hue.load_config()))
            allow_off=load_json(private_dir()/"print-signal-private.json",{}).get("allow_off_cue") is True
            ready=0
            for index,rid in enumerate(ids):
                resource=lights.get(rid)
                try:
                    wave_payload(resource,snapshot(resource),index,(),allow_off=allow_off)
                    ready+=1
                except hue.HueError:
                    pass
            print(json.dumps({"configured":True,"lights":len(ids),"report_received":bool(sample),
                              "known_job_identity":bool(job_identity(sample)),"hour_window_verified":True,
                              "cue_capable_lights_now":ready,"cue_ready_now":ready==len(ids),
                              "allow_off_cue":allow_off}))
        else:
            if args.allow_off_cue:
                raise hue.HueError("Off-cue authorization can only be saved during explicit setup.")
            with WatchLock(private_dir()/("print-signal-active.lock" if args.apply else "print-signal-observe.lock")):
                try:
                    watcher(args.apply)
                except (hue.HueError,OSError,EOFError,ValueError,TypeError):
                    mode="active" if args.apply else "observe"
                    path=private_dir()/("print-signal-status.json" if args.apply else "print-signal-observe-status.json")
                    atomic_json(path,{"mode":mode,"state":"setup_failed","checked_at":utc_now().isoformat()})
                    raise
        return 0
    except (hue.HueError,OSError,EOFError,ValueError,TypeError):
        print(json.dumps({"error":"Watcher setup or source unavailable."}),file=sys.stderr)
        return 1


if __name__=="__main__":
    sys.exit(main())
