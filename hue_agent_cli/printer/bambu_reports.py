"""Read-only, vendor-authenticated Bambu MQTT report subscriber (MQTT 3.1.1).
No PUBLISH command is implemented. No print control. No external dependencies.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import socket
import ssl
import struct
import time
import uuid
from pathlib import Path
from dataclasses import dataclass

from .. import hue_agent as hue

STATES = {"IDLE", "RUNNING", "PREPARE", "PAUSE", "FINISH", "FAILED", "CANCELLED", "CANCELED"}
ACTIVE = {"RUNNING", "PREPARE", "PAUSE"}
NON_SUCCESS = {"IDLE", "FAILED", "CANCELLED", "CANCELED"}


@dataclass(frozen=True)
class Printer:
    host: str
    serial: str
    code: str
    ca_file: Path


def _enc(text: str) -> bytes:
    raw = text.encode("utf-8")
    if len(raw) > 65535 or b"\0" in raw:
        raise hue.HueError("Invalid MQTT text field.")
    return struct.pack("!H", len(raw)) + raw


def _packet(kind: int, payload: bytes) -> bytes:
    # Private helper only for CONNECT, SUBSCRIBE, PING and DISCONNECT/PUBACK.
    if kind not in {0x10, 0x82, 0xC0, 0xE0, 0x40}:
        raise hue.HueError("Only read subscription protocol packets are allowed.")
    count = len(payload)
    rem = bytearray()
    while True:
        digit, count = count % 128, count // 128
        rem.append(digit | (128 if count else 0))
        if not count:
            break
    return bytes([kind]) + rem + payload


class ReportSubscriber:
    def __init__(self, printer: Printer):
        self.printer = printer
        self.sock: ssl.SSLSocket | None = None
        self.buffer = b""
        self.last_sent = time.monotonic()
        self.pending_ping: float | None = None
        self.topic = "device/" + printer.serial + "/report"

    def __enter__(self):
        try:
            self.connect()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self.sock is not None:
            try:
                self.sock.sendall(b"\xe0\x00")
            except OSError:
                pass
            finally:
                self.sock.close()
                self.sock = None

    def connect(self):
        p = self.printer
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cafile=str(p.ca_file))
        raw = socket.create_connection((hue.private_ip(p.host), 8883), timeout=7)
        try:
            self.sock = ctx.wrap_socket(raw, server_hostname=p.serial + ".bambulab.com")
            # Verify device identity separately BEFORE any MQTT credentials are sent.
            cns = [v.casefold() for row in self.sock.getpeercert().get("subject", ())
                   for k, v in row if k == "commonName"]
            allowed = (p.serial.casefold(), (p.serial + ".bambulab.com").casefold())
            if len(cns) != 1 or not any(hmac.compare_digest(cns[0], e) for e in allowed):
                raise hue.HueError("Printer TLS identity mismatch.")
            self.sock.settimeout(2)
            payload = (_enc("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 30) +
                       _enc("hue-signal-" + uuid.uuid4().hex[:8]) + _enc("bblp") + _enc(p.code))
            self._send(_packet(0x10, payload))
            kind, body = self._expect(0x20)
            if body != b"\x00\x00":
                raise hue.HueError("Printer MQTT did not accept the configured credentials.")
            self._send(_packet(0x82, struct.pack("!H", 1) + _enc(self.topic) + b"\x00"))
            kind, body = self._expect(0x90)
            if body != b"\x00\x01\x00":
                raise hue.HueError("Printer did not accept the read-only status subscription.")
        except BaseException:
            if self.sock is not None:
                self.close()
            else:
                raw.close()
            raise

    def _send(self, data: bytes):
        self.sock.sendall(data)
        self.last_sent = time.monotonic()

    def _take(self):
        """Decode complete MQTT frames from buffer; preserve partial reads across timeouts."""
        if len(self.buffer) < 2:
            return None
        length = 0
        multiplier = 1
        for offset in range(1, 5):
            if len(self.buffer) <= offset:
                return None
            b = self.buffer[offset]
            length += (b & 127) * multiplier
            if not (b & 128):
                break
            multiplier *= 128
        else:
            raise hue.HueError("Invalid MQTT frame.")
        if length > 2 * 1024 * 1024:
            raise hue.HueError("Printer status exceeded the safety limit.")
        end = offset + 1 + length
        if len(self.buffer) < end:
            return None
        result = self.buffer[0], self.buffer[offset + 1:end]
        self.buffer = self.buffer[end:]
        return result

    def _read(self):
        while True:
            result = self._take()
            if result is not None:
                return result
            data = self.sock.recv(16384)
            if not data:
                raise EOFError("Printer disconnected.")
            self.buffer += data
            if len(self.buffer) > 3 * 1024 * 1024:
                raise hue.HueError("Printer status buffer limit.")

    def _expect(self, expected):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                kind, body = self._read()
            except TimeoutError:
                continue
            if kind == expected:
                return kind, body
            # Before SUBACK there must not be arbitrary publish data interpreted.
        raise hue.HueError("Timed out creating read-only printer subscription.")

    def reports(self, *, heartbeat=False, max_wait=None):
        """Yield only fresh (not retained) nonempty print reports from exact serial/topic."""
        deadline = time.monotonic()+max_wait if max_wait is not None else None
        while True:
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                return
            if self.pending_ping is not None and now - self.pending_ping > 10:
                raise TimeoutError("MQTT heartbeat timed out.")
            if now - self.last_sent >= 20 and self.pending_ping is None:
                self._send(b"\xc0\x00")
                self.pending_ping = now
            try:
                kind, body = self._read()
            except TimeoutError:
                if heartbeat:
                    yield None
                continue
            if kind == 0xD0:
                self.pending_ping = None
                continue
            if kind >> 4 != 3:
                continue
            if len(body) < 2:
                raise hue.HueError("Malformed MQTT report.")
            n = struct.unpack("!H", body[:2])[0]
            if len(body) < n + 2:
                raise hue.HueError("Malformed MQTT topic.")
            topic = body[2:2+n].decode("utf-8", errors="strict")
            offset = 2+n
            qos = (kind >> 1) & 3
            if qos == 1:
                if len(body) < offset+2:
                    raise hue.HueError("Invalid MQTT packet ID.")
                self._send(_packet(0x40, body[offset:offset+2]))
                offset += 2
            elif qos:
                raise hue.HueError("Unexpected MQTT QoS.")
            if topic != self.topic or kind & 1:
                continue
            try:
                data = json.loads(body[offset:])
            except (ValueError, UnicodeError):
                continue
            report = data.get("print") if isinstance(data, dict) else None
            if isinstance(report, dict) and report:
                yield report


def job_identity(report: dict) -> str | None:
    # Prefer actual identifiers, not filenames, names or progress.
    # Only hash identifiers and never log the raw values.
    for field in ("job_id", "subtask_id", "task_id", "project_id"):
        value = report.get(field)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            text = str(value).strip().lower()
            if text and text not in {"0", "-1", "null", "none", "unknown", "undefined"} and text.strip("0-"):
                return hashlib.sha256((field + ":" + text).encode()).hexdigest()
    return None


def current_filament_color(report: dict) -> str | None:
    """Conservative observed active AMS tray color, only during real printed layers."""
    if report.get("gcode_state") != "RUNNING":
        return None
    try:
        if int(report.get("layer_num", 0)) <= 0:
            return None
        ams = report.get("ams", {})
        slot = int(ams.get("tray_now", -1))
        if not 0 <= slot < 16:
            return None
        for unit in ams.get("ams", []):
            if int(unit.get("id", -1)) != slot // 4:
                continue
            for tray in unit.get("tray", []):
                if int(tray.get("id", -1)) not in {slot % 4, slot}:
                    continue
                color = tray.get("tray_color")
                if isinstance(color, str) and len(color) in {6, 8}:
                    color = color[:6].upper()
                    int(color, 16)
                    # Black/very dark or near-gray sources have no meaningful hue.
                    rgb = tuple(int(color[i:i+2],16) for i in (0,2,4))
                    if max(rgb) < 80 or max(rgb)-min(rgb) < 24:
                        return None
                    return color
    except (ValueError, TypeError, AttributeError):
        return None
    return None



def mapped_filament_colors(report: dict) -> tuple[str, ...]:
    """Task-level AMS mapping (BambuStudio DeviceManager.cpp): high byte unit, low byte slot."""
    mapping=report.get("mapping")
    if not isinstance(mapping,list) or not 1 <= len(mapping) <= 64:
        return ()
    try:
        slots={}
        for unit in report.get("ams",{}).get("ams",[]):
            for tray in unit.get("tray",[]):
                k=(int(unit["id"]),int(tray["id"]))
                c=tray.get("tray_color")
                if isinstance(c,str) and len(c) in (6,8):
                    c=c[:6].upper(); int(c,16); slots[k]=c
        colors=[]
        for v in mapping:
            if isinstance(v,bool) or not isinstance(v,int) or not 0 <= v <= 65535:
                return ()
            if v==65535: continue
            c=slots.get((v>>8,v&255))
            if c is None: return ()
            if c not in colors: colors.append(c)
        return tuple(colors[:8])
    except (ValueError,TypeError,KeyError,AttributeError):
        return ()
