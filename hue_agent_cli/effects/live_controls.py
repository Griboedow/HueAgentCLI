"""Token-scoped local controls for an already active lighting effect.

This module never connects to Hue. The active effect reads one revision at a
settled beat boundary; a stale, stopped, or legacy effect cannot be adjusted.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import errno
import math
import os
import time

from .. import hue_agent as hue
from ..printer import print_signal as sig

FILE="hue-live-control.json"
LOCK="hue-live-control.lock"
VERSION=1
MAX_BRIGHTNESS=30.0
BELL_MAX_BRIGHTNESS=40.0

def brightness_limit(marker):
    return BELL_MAX_BRIGHTNESS if marker.get('preset') == 'bell' else MAX_BRIGHTNESS


class ControlError(hue.HueError): pass


def number(value,low,high,label):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low<=value<=high:
        raise ControlError(f"{label} must be between {low:g} and {high:g}.")
    return float(value)


@dataclass(frozen=True)
class Settings:
    brightness: float | None = None  # None preserves initially dimmer lamps at the normal 15% ceiling.
    tempo: float = 1.0
    smoothness: float = 780/1100
    revision: int = 0
    fade_ms_override: float | None = None

    def beat(self,nominal):
        return max(nominal/self.tempo,self.fade_ms_override/1000+.12 if self.fade_ms_override is not None else 0)
    def fade(self,nominal):
        beat=self.beat(nominal)
        if self.fade_ms_override is not None:return round(self.fade_ms_override)
        # Smooth fade never occupies the entire beat; no very short strobing.
        return round(min(beat*self.smoothness,beat-.10)*1000)

    def public(self,nominal):
        return {"revision":self.revision,"brightness":15.0 if self.brightness is None else self.brightness,
                "brightness_override":self.brightness is not None,"tempo":self.tempo,
                "smoothness":round(self.smoothness,4),"fade_ms_override":self.fade_ms_override,
                "beat_seconds":round(self.beat(nominal),4),
                "fade_ms":self.fade(nominal)}


def defaults(nominal,fade):
    return Settings(smoothness=fade/(nominal*1000))


def load(base,token,default,*,max_brightness=MAX_BRIGHTNESS):
    item=sig.marker(base,FILE)
    if item.get("token")!=token:return default
    try:
        b=item.get("brightness")
        if b is not None:b=number(b,1,max_brightness,"Brightness")
        tempo=number(item.get("tempo"),.5,1.5,"Tempo")
        smoothness=number(item.get("smoothness"),.55,.90,"Smoothness")
        revision=item.get("revision")
        if not isinstance(revision,int) or isinstance(revision,bool) or revision<1:return default
        fade=item.get("fade_ms_override")
        if fade is not None:fade=number(fade,400,2500,"Fade milliseconds")
        return Settings(b,tempo,smoothness,revision,fade)
    except ControlError:return default


@contextmanager
def edit_lock(base):
    with (base/LOCK).open("a+b") as f:
        for _ in range(20):
            try:
                if os.name=="nt":
                    import msvcrt
                    f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    import fcntl
                    fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EACCES,errno.EAGAIN,errno.EDEADLK):raise
                time.sleep(.025)
        else:raise ControlError("Another live adjustment is being saved; try again.")
        yield


def live_session(base):
    marker=sig.marker(base,sig.AMBIENT_SESSION)
    token=marker.get("token")
    expiry=marker.get("expiry",0)
    if not isinstance(token,str) or not isinstance(expiry,(int,float)) or sig.utc_now().timestamp()>=expiry:
        return None
    if marker.get("control_version")!=VERSION:return marker,None,None
    try:
        nominal=number(marker.get("nominal_beat"),.6 if marker.get("preset")=="bell" else .7,4,"Nominal beat")
        fade=number(marker.get("nominal_fade_ms"),350,3000,"Nominal fade")
    except ControlError:return marker,None,None
    return marker,nominal,defaults(nominal,fade)


def update_settings(current,default,*,brightness=None,tempo=None,smoothness=None,fade_ms=None,reset=False,max_brightness=MAX_BRIGHTNESS):
    if not reset and brightness is None and tempo is None and smoothness is None and fade_ms is None:
        raise ControlError("Provide brightness, tempo, smoothness, fade or reset.")
    if reset and any(x is not None for x in (brightness,tempo,smoothness,fade_ms)):
        raise ControlError("Use reset alone.")
    if smoothness is not None and fade_ms is not None:
        raise ControlError("Choose smoothness ratio or absolute fade, not both.")
    if brightness is not None:brightness=number(brightness,1,max_brightness,"Brightness")
    if tempo is not None:tempo=number(tempo,.5,1.5,"Tempo")
    if smoothness is not None:smoothness=number(smoothness,.55,.90,"Smoothness")
    if fade_ms is not None:fade_ms=number(fade_ms,400,2500,"Fade milliseconds")
    if reset:return Settings(default.brightness,default.tempo,default.smoothness,current.revision+1)
    return Settings(current.brightness if brightness is None else brightness,
                    current.tempo if tempo is None else tempo,
                    current.smoothness if smoothness is None else smoothness,current.revision+1,
                    fade_ms if fade_ms is not None else None if smoothness is not None else current.fade_ms_override)


def save_settings(base,token,new):
    sig.atomic_json(base/FILE,{"token":token,"brightness":new.brightness,"tempo":new.tempo,
                               "smoothness":new.smoothness,"revision":new.revision,
                               "fade_ms_override":new.fade_ms_override})


def adjust(base,*,required_preset=None,**changes):
    with edit_lock(base):
        live=live_session(base)
        if not live:raise ControlError("No active melody to adjust.")
        marker,nominal,default=live
        if required_preset is not None and marker.get("preset")!=required_preset:
            raise ControlError("The requested effect is not the active melody.")
        if default is None:raise ControlError("This running melody predates live adjustment support; restart once to upgrade.")
        token=marker["token"]
        limit=brightness_limit(marker)
        current=load(base,token,default,max_brightness=limit)
        new=update_settings(current,default,max_brightness=limit,**changes)
        if sig.marker(base,sig.AMBIENT_SESSION).get("token")!=token:
            raise ControlError("The melody ended or changed; no new adjustment applied.")
        save_settings(base,token,new)
        return {"status":"adjustment_requested","preset":marker.get("preset"),"requested":new.public(nominal)}


def status(base,status_file):
    live=live_session(base)
    if not live:return {"status":"inactive","supports_live_adjustment":False}
    marker,nominal,default=live
    if default is None:return {"status":"playing","preset":marker.get("preset"),"supports_live_adjustment":False}
    requested=load(base,marker["token"],default,max_brightness=brightness_limit(marker))
    last=sig.marker(base,status_file)
    applied=last.get("applied_controls") if last.get("token")==marker["token"] else None
    return {"status":"playing","preset":marker.get("preset"),"supports_live_adjustment":True,
            "requested":requested.public(nominal),"applied":applied,
            "owned":last.get("owned") if last.get("token")==marker["token"] else None}


def cleanup(base,token):
    sig.marker_remove(base,FILE,token)
