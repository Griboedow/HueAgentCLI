"""Hue Agent CLI: explicit local commands, structured results, no cloud."""
from __future__ import annotations

import argparse
import base64
import ctypes
from concurrent.futures import ThreadPoolExecutor
import time
import hmac
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import ssl
import sys
import tempfile
from dataclasses import dataclass
from typing import Any

VERSION = "0.1.0"
CA_FILE = Path(__file__).parent / "assets" / "hue-roots.pem"
MAX_RESPONSE = 4 * 1024 * 1024


class HueError(Exception):
    pass


class HueTransportError(HueError):
    """Interrupted transport. A write may already have reached the bridge."""


def private_ip(value: str) -> str:
    """Only LAN addresses; no external hostnames, URL paths or embedded credentials."""
    try:
        addr = ipaddress.ip_address(value)
    except ValueError:
        raise HueError("Host must be a private LAN IP address.") from None
    private_nets = (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
        "fc00::/7",
    )
    if not any(addr in ipaddress.ip_network(net) for net in private_nets):
        raise HueError("Host must be an RFC1918, link-local IPv4 or ULA IPv6 address.")
    return str(addr)


def bridge_id(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"[a-f0-9]{16}", value):
        raise HueError("Bridge ID must contain exactly 16 hexadecimal digits.")
    return value


def hue_context() -> ssl.SSLContext:
    # Only the vendor roots, not arbitrary system CAs. The bridge certificate's
    # subject CN is checked explicitly against its separately supplied bridge ID.
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_verify_locations(cafile=str(CA_FILE))
    return ctx


def verify_identity(cert: dict, expected_id: str) -> None:
    cns = [
        val.lower()
        for rdns in cert.get("subject", ())
        for name, val in rdns
        if name == "commonName"
    ]
    if len(cns) != 1 or not hmac.compare_digest(cns[0], expected_id):
        raise HueError("Bridge TLS certificate ID does not match the requested ID.")


class BridgeConnection(http.client.HTTPSConnection):
    """Perform chain and bridge-ID verification before sending ANY HTTP bytes."""
    def __init__(self, host: str, expected_id: str, timeout: float = 6):
        self.expected_id = bridge_id(expected_id)
        super().__init__(private_ip(host), 443, timeout=timeout, context=hue_context())

    def connect(self):
        super().connect()
        try:
            verify_identity(self.sock.getpeercert(), self.expected_id)
        except Exception:
            self.close()
            raise


@dataclass(frozen=True)
class Config:
    host: str
    bridge_id: str
    key: str


def config_path() -> Path:
    if os.name == "nt":
        home = Path(os.environ["LOCALAPPDATA"])
    else:
        home = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return home / "HueAgentCLI" / "bridge.json"


def dpapi(data: bytes, decrypt: bool = False) -> bytes:
    """Windows current-user DPAPI; no plaintext key at rest."""
    if os.name != "nt":
        raise HueError("DPAPI pairing/storage requires Windows. Use configure + HUE_APP_KEY on other platforms.")
    import ctypes.wintypes as wt

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    in_blob = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    out_blob = DATA_BLOB()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    # CRYPTPROTECT_UI_FORBIDDEN: no dialogs, current user scope.
    if decrypt:
        ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 1, ctypes.byref(out_blob))
    else:
        ok = crypt32.CryptProtectData(ctypes.byref(in_blob), "HueAgentCLI", None, None, None, 1, ctypes.byref(out_blob))
    if not ok:
        raise HueError("Windows could not protect/unprotect the bridge credential.")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def save_config(host: str, ident: str, key: str | None, *, replace: bool = False) -> None:
    p = config_path()
    if p.exists() and not replace:
        raise HueError("A local bridge is already configured. Use --replace explicitly to replace it.")
    p.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {"host": private_ip(host), "bridge_id": bridge_id(ident)}
    if key is not None:
        record["dpapi_key"] = base64.b64encode(dpapi(key.encode())).decode("ascii")
    fd, name = tempfile.mkstemp(prefix=".bridge-", dir=p.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f)
        os.replace(name, p)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def load_config() -> Config:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
        host, ident = private_ip(data["host"]), bridge_id(data["bridge_id"])
        key = os.environ.get("HUE_APP_KEY")
        if not key and data.get("dpapi_key"):
            key = dpapi(base64.b64decode(data["dpapi_key"], validate=True), decrypt=True).decode()
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", key):
            raise HueError("No valid bridge application key. Pair first or configure HUE_APP_KEY privately.")
        return Config(host, ident, key)
    except FileNotFoundError:
        raise HueError("No bridge configured. Run pair or configure first.") from None
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise HueError("Local bridge configuration is invalid.") from None


class Client:
    def __init__(self, config: Config):
        self.config = config

    def request(self, method: str, path: str, body: dict | None = None, *, auth: bool = True):
        # Paths are constructed by fixed methods, never arbitrary user-supplied URLs.
        conn = BridgeConnection(self.config.host, self.config.bridge_id)
        headers = {"Accept": "application/json"}
        if auth:
            headers["hue-application-key"] = self.config.key
        payload = None
        if body is not None:
            payload = json.dumps(body, separators=(",", ":"), allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=payload, headers=headers)
            response = conn.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise HueError("Bridge response exceeded the size limit.")
            if response.status not in range(200, 300):
                raise HueError(f"Bridge returned HTTP {response.status}.")
            try:
                return json.loads(raw)
            except (ValueError, UnicodeError):
                raise HueError("Bridge did not return valid JSON.") from None
        except (ConnectionError, TimeoutError, http.client.IncompleteRead):
            raise HueTransportError("Local bridge connection interrupted.") from None
        except (ssl.SSLError, OSError, http.client.HTTPException):
            # Do not echo raw exceptions/response bodies, which may contain secrets.
            raise HueError("Secure local connection failed. Check LAN address, bridge ID and firmware.") from None
        finally:
            conn.close()

    def resources(self, kind: str) -> list[dict]:
        if kind not in {"bridge", "light", "room", "zone", "grouped_light", "scene", "motion_area_candidate", "motion_area_configuration"}:
            raise HueError("Unsupported resource type.")
        return self._data(self.request("GET", f"/clip/v2/resource/{kind}"))

    @staticmethod
    def _data(response):
        if not isinstance(response, dict) or response.get("errors") or not isinstance(response.get("data"), list):
            raise HueError("Bridge rejected the resource operation.")
        return response["data"]

    def update(self, kind: str, rid: str, payload: dict):
        if kind not in {"light", "grouped_light", "scene"} or not re.fullmatch(r"[A-Fa-f0-9-]{36}", rid):
            raise HueError("Unsupported update target.")
        return self._data(self.request("PUT", f"/clip/v2/resource/{kind}/{rid}", payload))


def verify_bridge(host: str, ident: str):
    conn = BridgeConnection(host, ident)
    try:
        conn.connect()
        return {
            "host": host,
            "bridge_id": ident,
            "tls": conn.sock.version(),
            "leaf_sha256": hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest(),
            "verified": True,
        }
    except (ssl.SSLError, OSError):
        raise HueError("Bridge TLS verification failed. Check IP, bridge ID, and firmware.") from None
    finally:
        conn.close()


def pair(host: str, ident: str, replace: bool):
    if os.name != "nt":
        raise HueError("Secure automatic key storage is implemented on Windows only.")
    if config_path().exists() and not replace:
        raise HueError("Already configured; use --replace intentionally.")
    # Preflight secure storage before asking the bridge to create a credential.
    dpapi(b"storage preflight")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    host, ident = private_ip(host), bridge_id(ident)
    response = Client(Config(host, ident, "")).request(
        "POST", "/api", {"devicetype": "hue-agent-cli#desktop"}, auth=False
    )
    if not isinstance(response, list) or not response:
        raise HueError("Unexpected pairing response.")
    entry = response[0]
    if not isinstance(entry, dict):
        raise HueError("Unexpected pairing response.")
    if "error" in entry:
        if entry["error"].get("type") == 101:
            raise HueError("Press the physical link button on your Hue Bridge and rerun pair within 30 seconds.")
        raise HueError("Bridge rejected pairing.")
    key = entry.get("success", {}).get("username")
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{10,128}", key):
        raise HueError("Bridge did not issue an application key.")
    # Save immediately; if a readback fails, key isn't lost and can be retried.
    save_config(host, ident, key, replace=replace)
    bridge = Client(Config(host, ident, key)).resources("bridge")
    return {"paired": True, "bridge_id": ident, "verified_resource": bool(bridge)}


def name_of(resource: dict) -> str:
    return str(resource.get("metadata", {}).get("name", ""))


def pick(resources: list[dict], selector: str, label: str):
    exact_id = [r for r in resources if r.get("id", "").casefold() == selector.casefold()]
    if len(exact_id) == 1:
        return exact_id[0]
    matches = [r for r in resources if name_of(r).casefold() == selector.casefold()]
    if not matches:
        raise HueError(f"No {label} matched the exact name or ID.")
    if len(matches) != 1:
        raise HueError(f"Ambiguous {label} name; select its exact ID instead.")
    return matches[0]


def catalog(client: Client, kind: str):
    if kind == "lights":
        lights = client.resources("light")
        rooms = client.resources("room")
        memberships: dict[str, list[str]] = {}
        for room in rooms:
            for child in room.get("children", []):
                memberships.setdefault(child.get("rid", ""), []).append(name_of(room))
        return [
            {
                "id": r["id"], "name": name_of(r),
                "rooms": memberships.get(r.get("owner", {}).get("rid"), []),
                "on": r.get("on", {}).get("on"),
                "brightness": r.get("dimming", {}).get("brightness"),
                "mirek": r.get("color_temperature", {}).get("mirek"),
                "supports_brightness": "dimming" in r,
                "supports_color_temperature": "color_temperature" in r,
                "supports_color": "color" in r,
            } for r in sorted(lights, key=lambda x: (name_of(x).casefold(), x["id"]))
        ]
    if kind in {"rooms","zones"}:
        groups = {r["id"]: r for r in client.resources("grouped_light")}
        result = []
        for r in client.resources("room" if kind=="rooms" else "zone"):
            group = next((groups.get(s["rid"]) for s in r.get("services", []) if s["rtype"] == "grouped_light"), None)
            result.append({
                "id": r["id"], "name": name_of(r),
                "grouped_light_id": group["id"] if group else None,
                "on": group.get("on", {}).get("on") if group else None,
                "brightness": group.get("dimming", {}).get("brightness") if group else None,
            })
        return sorted(result, key=lambda x: (x["name"].casefold(), x["id"]))
    if kind == "scenes":
        rooms = {r["id"]: name_of(r) for r in client.resources("room")}
        return [
            {"id": r["id"], "name": name_of(r), "room": rooms.get(r.get("group", {}).get("rid"))}
            for r in sorted(client.resources("scene"), key=lambda x: (name_of(x).casefold(), x["id"]))
        ]
    if kind == "motion-areas":
        # Configuration/capability ONLY, never presence states or event logs.
        # MotionAware is for automation of Hue lighting; no security/surveillance use.
        try:
            candidates = client.resources("motion_area_candidate")
            areas = client.resources("motion_area_configuration")
        except HueError as exc:
            if str(exc) == "Bridge returned HTTP 404.":
                return {"supported": False, "reason": "Motion area resources unavailable."}
            raise
        rooms = {r["id"]: name_of(r) for r in client.resources("room")}
        return {
            "supported": True, "candidate_count": len(candidates),
            "configured_areas": [
                {"id": a["id"], "name": a.get("name") or name_of(a),
                 "room": rooms.get(a.get("group", {}).get("rid")),
                 "enabled": a.get("enabled"), "health": a.get("health"),
                 "participant_count": len(a.get("participants", []))}
                for a in areas
            ],
            "purpose": "Hue lighting automations only; no motion/presence history.",
        }
    raise HueError("Unknown catalog type.")


def target(client: Client, light: str | None, room: str | None):
    if light is not None:
        r = pick(client.resources("light"), light, "light")
        return "light", r, name_of(r)
    if room is None:
        raise HueError("Select exactly one light or room.")
    r = pick(client.resources("room"), room, "room")
    ids = [s.get("rid") for s in r.get("services", []) if s.get("rtype") == "grouped_light"]
    if len(ids) != 1:
        raise HueError("Room has no unique grouped-light resource.")
    group = pick(client.resources("grouped_light"), ids[0], "grouped light")
    return "grouped_light", group, name_of(r)


def rgb_xy(value: str):
    """Convert explicit sRGB hex to chromaticity; black is not a color command."""
    if not isinstance(value,str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}",value):
        raise HueError("Color must be a six-digit RGB hex value.")
    value=value.lstrip("#")
    channels=[int(value[i:i+2],16)/255 for i in (0,2,4)]
    red,green,blue=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in channels]
    X=.4124564*red+.3575761*green+.1804375*blue
    Y=.2126729*red+.7151522*green+.0721750*blue
    Z=.0193339*red+.1191920*green+.9503041*blue
    total=X+Y+Z
    if total<=0:raise HueError("Black is not light chromaticity; use --off.")
    return {"x":round(X/total,6),"y":round(Y/total,6)}


def build_payload(r: dict, on: bool | None, brightness: float | None, kelvin: int | None, color=None):
    payload = {}
    if on is not None:
        if "on" not in r:
            raise HueError("Target does not support on/off.")
        payload["on"] = {"on": on}
    if brightness is not None:
        if not 1 <= brightness <= 100 or "dimming" not in r:
            raise HueError("Brightness must be 1..100 and supported by the target.")
        min_level = r.get("dimming", {}).get("min_dim_level")
        if min_level is not None and brightness < min_level:
            raise HueError("Requested brightness is below the target's minimum.")
        payload["dimming"] = {"brightness": brightness}
    if kelvin is not None:
        if not 2000 <= kelvin <= 6500 or "color_temperature" not in r:
            raise HueError("Temperature must be 2000..6500 K and supported by the target.")
        mirek = round(1_000_000 / kelvin)
        schema = r.get("color_temperature", {}).get("mirek_schema", {})
        if not schema.get("mirek_minimum", 153) <= mirek <= schema.get("mirek_maximum", 500):
            raise HueError("Requested temperature is outside the target's advertised range.")
        payload["color_temperature"] = {"mirek": mirek}
    if color is not None:
        if kelvin is not None:raise HueError("Choose color or color temperature, not both.")
        if "color" not in r:raise HueError("Target does not advertise color support.")
        payload["color"]={"xy":rgb_xy(color)}
    if not payload:
        raise HueError("Specify at least one of --on, --off, --brightness, --kelvin or --color.")
    return payload


def state_for(r: dict, payload: dict):
    return {key: r.get(key) for key in payload}


def zone_resources(client):
    try:return client.resources("zone")
    except HueError as exc:
        if str(exc)=="Bridge returned HTTP 404.":return []
        raise


def members(group,lights):
    """Resolve every child or refuse to use a potentially overbroad group."""
    found=set()
    for ref in group.get("children",[]):
        rid=ref.get("rid")
        if ref.get("rtype")=="light":
            match=[l for l in lights if l.get("id")==rid]
        elif ref.get("rtype")=="device":
            match=[l for l in lights if l.get("owner",{}).get("rid")==rid]
        else:return None
        if not match:return None
        found.update(l["id"] for l in match)
    return found


def select_many(lights,selectors):
    if not selectors or len(selectors)>64:
        raise HueError("Select between one and 64 explicit lights.")
    selected=[pick(lights,x,"light") for x in selectors]
    if len({l["id"] for l in selected})!=len(selected):
        raise HueError("Duplicate light selectors; no command sent.")
    return selected


def group_resource(group,groups):
    ids=[s.get("rid") for s in group.get("services",[]) if s.get("rtype")=="grouped_light"]
    if len(ids)!=1:raise HueError("Group has no unique grouped-light resource.")
    resource=pick(groups,ids[0],"grouped light")
    if resource.get("owner") and resource["owner"].get("rid")!=group["id"]:
        raise HueError("Grouped-light owner does not match the requested group.")
    return resource


def native_group(client,selected,lights):
    wanted={r["id"] for r in selected}
    for owner in client.resources("room")+zone_resources(client):
        if members(owner,lights)==wanted:
            try:return owner,group_resource(owner,client.resources("grouped_light"))
            except HueError:continue # no exact controllable native group; safe batch fallback
    return None


def plan_set(client: Client, args):
    selectors=args.light
    if isinstance(selectors,str):selectors=[selectors] # existing GUI
    color=getattr(args,"color",None)
    zone=getattr(args,"zone",None)
    power,brightness,kelvin=args.power,args.brightness,args.kelvin
    selected=None
    if selectors:
        lights=client.resources("light")
        selected=select_many(lights,selectors)
        for l in selected:build_payload(l,power,brightness,kelvin,color)
        if len(selected)==1:
            kind,resource,name="light",selected[0],name_of(selected[0])
        else:
            native=native_group(client,selected,lights)
            if native:
                kind,resource,name="grouped_light",native[1],name_of(native[0])
                try:build_payload(resource,power,brightness,kelvin,color)
                except HueError:return plan_batch(client,selected,args,color)
            else:return plan_batch(client,selected,args,color)
    elif zone or args.room:
        group=pick(zone_resources(client) if zone else client.resources("room"),zone or args.room,"zone" if zone else "room")
        kind,resource,name="grouped_light",group_resource(group,client.resources("grouped_light")),name_of(group)
        if color is not None or zone:
            lights=client.resources("light")
            ids=members(group,lights)
            if not ids:raise HueError("Cannot verify exact group membership.")
            selected=[l for l in lights if l["id"] in ids]
            for l in selected:build_payload(l,power,brightness,kelvin,color)
    else:raise HueError("Select explicit lights, room or zone.")
    payload=build_payload(resource,power,brightness,kelvin,color)
    plan={"mode":"apply" if args.apply else "dry-run","target":{"type":kind,"id":resource["id"],"name":name},
          "strategy":"native_group" if kind=="grouped_light" else "single_light","write_count":1,
          "before":state_for(resource,payload),"requested":payload}
    if selected and kind=="grouped_light":
        plan["members"]=[{"id":l["id"],"name":name_of(l)} for l in selected]
    if args.apply:
        plan["acknowledged"]=client.update(kind,resource["id"],payload)
        after=pick(client.resources(kind),resource["id"],kind)
        plan["observed_after"]=state_for(after,payload)
        if selected and kind=="grouped_light":
            after_lights={r["id"]:r for r in client.resources("light")}
            plan["members_after"]=[{"id":l["id"],"state":state_for(after_lights[l["id"]],payload) if l["id"] in after_lights else None} for l in selected]
    return plan


def plan_batch(client,selected,args,color):
    entries=[{"id":l["id"],"name":name_of(l),"requested":build_payload(l,args.power,args.brightness,args.kelvin,color)} for l in selected]
    for e,l in zip(entries,selected):e["before"]=state_for(l,e["requested"])
    plan={"mode":"apply" if args.apply else "dry-run","strategy":"parallel_lights","write_count":len(entries),
          "targets":entries,"atomic":False}
    if not args.apply:return plan
    # Up to four simultaneous requests; bounded batches to respect bridge limits.
    # All selectors and payloads have been validated before the first write.
    def send(entry):
        try:return {"acknowledged":client.update("light",entry["id"],entry["requested"])}
        except (HueError,OSError,ValueError,TypeError,KeyError):
            return {"error":"Update failed or outcome uncertain; inspect readback before retry."}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i in range(0,len(entries),8):
            if i:time.sleep(1)
            part=entries[i:i+8]
            for e,outcome in zip(part,pool.map(send,part)):e.update(outcome)
    try:after={r["id"]:r for r in client.resources("light")}
    except HueError:after={}
    for e in entries:e["observed_after"]=state_for(after[e["id"]],e["requested"]) if e["id"] in after else None
    plan["partial_failure"]=any("error" in e or e["observed_after"] is None for e in entries)
    return plan


def plan_zone(client,args):
    """Explicitly create a persistent native Hue zone; never alter light state."""
    name=args.name.strip()
    if not 1<=len(name)<=32 or any(ord(x)<32 for x in name):
        raise HueError("Zone name must contain 1..32 printable characters.")
    lights=client.resources("light")
    selected=select_many(lights,args.light)
    existing=zone_resources(client)
    exact=[z for z in existing if name_of(z).casefold()==name.casefold()]
    if exact:
        if len(exact)!=1 or members(exact[0],lights)!={l["id"] for l in selected}:
            raise HueError("Zone name already exists with different membership; no changes made.")
        return {"mode":"unchanged","zone":{"id":exact[0]["id"],"name":name_of(exact[0])},"member_count":len(selected)}
    body={"metadata":{"name":name,"archetype":"other"},"children":[{"rid":l["id"],"rtype":"light"} for l in selected]}
    plan={"mode":"apply" if args.apply else "dry-run","requested":body,"member_count":len(selected)}
    if args.apply:
        plan["acknowledged"]=client._data(client.request("POST","/clip/v2/resource/zone",body))
        zone=pick(zone_resources(client),name,"zone")
        if members(zone,lights)!={l["id"] for l in selected}:
            raise HueError("Zone created but membership unverified. Inspect zones before retry.")
        plan["zone"]={"id":zone["id"],"name":name_of(zone)}
        plan["grouped_light"]=group_resource(zone,client.resources("grouped_light"))["id"]
    return plan


def plan_scene(client: Client, args):
    scenes = client.resources("scene")
    if args.room:
        room = pick(client.resources("room"), args.room, "room")
        scenes = [r for r in scenes if r.get("group", {}).get("rid") == room["id"]]
    scene = pick(scenes, args.scene, "scene")
    body = {"recall": {"action": "active"}}
    plan = {"mode": "apply" if args.apply else "dry-run", "target": {"type": "scene", "id": scene["id"], "name": name_of(scene)}, "requested": body}
    if args.apply:
        plan["acknowledged"] = client.update("scene", scene["id"], body)
    return plan


def parser():
    p = argparse.ArgumentParser(description="Local, agent-friendly Philips Hue CLI. All output is JSON.")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="command", required=True)
    for command in ("certificate", "pair", "configure"):
        s = sub.add_parser(command)
        s.add_argument("--host", required=True, help="Local Bridge IP")
        s.add_argument("--bridge-id", required=True, help="16-digit Hue Bridge ID")
        if command in {"pair", "configure"}:
            s.add_argument("--replace", action="store_true", help="Replace existing configuration")
    sub.add_parser("status", help="Read-only bridge status & counts")
    s = sub.add_parser("list", help="Read-only named resources")
    s.add_argument("kind", choices=("lights", "rooms", "zones", "scenes", "motion-areas"))
    s = sub.add_parser("set", help="Plan or apply one group or explicit collection of lights")
    dest = s.add_mutually_exclusive_group(required=True)
    dest.add_argument("--light",action="append",help="Repeat for an arbitrary set of lights")
    dest.add_argument("--room")
    dest.add_argument("--zone", "--group", dest="zone")
    state = s.add_mutually_exclusive_group()
    state.add_argument("--on", dest="power", action="store_const", const=True)
    state.add_argument("--off", dest="power", action="store_const", const=False)
    s.add_argument("--brightness", type=float)
    colors=s.add_mutually_exclusive_group()
    colors.add_argument("--kelvin", type=int)
    colors.add_argument("--color", help="Six-digit RGB hex color, e.g. #CC4466")
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    s=sub.add_parser("create-zone",help="Create a named native group, explicit apply only")
    s.add_argument("--name",required=True)
    s.add_argument("--light",action="append",required=True)
    mode=s.add_mutually_exclusive_group()
    mode.add_argument("--apply",action="store_true")
    mode.add_argument("--dry-run",action="store_true")
    s = sub.add_parser("recall", help="Plan or recall one existing scene")
    s.add_argument("--scene", required=True)
    s.add_argument("--room")
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    return p


def run(args, client: Client | None = None):
    if args.command == "certificate":
        return verify_bridge(private_ip(args.host), bridge_id(args.bridge_id))
    if args.command == "pair":
        return pair(args.host, args.bridge_id, args.replace)
    if args.command == "configure":
        host, ident = private_ip(args.host), bridge_id(args.bridge_id)
        verify_bridge(host, ident)
        save_config(host, ident, None, replace=args.replace)
        return {"configured": True, "credential": "Set HUE_APP_KEY in a private environment."}
    client = client or Client(load_config())
    if args.command == "status":
        client.resources("bridge")
        return {
            "connected": True, "bridge_id": client.config.bridge_id,
            "lights": len(client.resources("light")), "rooms": len(client.resources("room")),
            "scenes": len(client.resources("scene")),
        }
    if args.command == "list":
        return catalog(client, args.kind)
    if args.command == "set":
        return plan_set(client, args)
    if args.command == "create-zone":
        return plan_zone(client,args)
    if args.command == "recall":
        return plan_scene(client, args)
    raise HueError("Unknown command.")


def main(argv=None):
    try:
        result = run(parser().parse_args(argv))
        print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))
        return int(isinstance(result,dict) and bool(result.get("partial_failure")))
    except HueError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError):
        print(json.dumps({"error": "Operation failed. Check configuration and bridge response."}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
