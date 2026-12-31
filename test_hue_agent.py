import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

import hue_agent as hue

A = "12345678-0000-4000-8000-0123456789ab"
B = "12345678-0000-4000-8000-0123456789ac"
R = "12345678-0000-4000-8000-0123456789ad"
G = "12345678-0000-4000-8000-0123456789ae"
S = "12345678-0000-4000-8000-0123456789af"
DEVICE = "12345678-0000-4000-8000-0123456789aa"
IDENT = "0011223344556677"


class Fake:
    config = hue.Config("192.168.1.50", IDENT, "fake-key-not-a-real-credential")

    def __init__(self):
        self.items = {
            "bridge": [{"id": B}],
            "light": [{"id": A, "metadata": {"name": "Desk"}, "owner": {"rid": DEVICE},
                       "on": {"on": False}, "dimming": {"brightness": 70, "min_dim_level": 5},
                       "color_temperature": {"mirek": 300, "mirek_schema": {
                           "mirek_minimum": 153, "mirek_maximum": 500}}}],
            "room": [{"id": R, "metadata": {"name": "Study"},
                      "children": [{"rid": DEVICE, "rtype": "device"}],
                      "services": [{"rid": G, "rtype": "grouped_light"}]}],
            "grouped_light": [{"id": G, "on": {"on": False}, "dimming": {"brightness": 70}}],
            "scene": [{"id": S, "metadata": {"name": "Rest"}, "group": {"rid": R}}],
            "motion_area_candidate": [{"id": DEVICE}],
            "motion_area_configuration": [{"id": B, "name": "Lighting zone", "group": {"rid": R}, "enabled": True, "health": "healthy", "participants": [{"resource": {"rid": DEVICE}}], "motion": True}],
        }
        self.writes = []

    def resources(self, kind):
        return json.loads(json.dumps(self.items[kind]))

    def update(self, kind, rid, payload):
        self.writes.append((kind, rid, payload))
        next(r for r in self.items[kind] if r["id"] == rid).update(payload)
        return [{"rid": rid, "rtype": kind}]


class Tests(unittest.TestCase):
    def setUp(self):
        self.client = Fake()

    def cli(self, *args):
        return hue.run(hue.parser().parse_args(args), self.client)

    def test_lan_only(self):
        self.assertEqual(hue.private_ip("192.168.1.50"), "192.168.1.50")
        for host in ("example.org", "https://192.168.1.50", "8.8.8.8", "127.0.0.1",
                     "192.168.1.50/anything", "192.168.1.50:443"):
            with self.assertRaises(hue.HueError):
                hue.private_ip(host)

    def test_identity_matches_vendor_chain_context(self):
        ctx = hue.hue_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(len(ctx.get_ca_certs()), 2)
        hue.verify_identity({"subject": ((("commonName", IDENT.upper()),),)}, IDENT)
        with self.assertRaises(hue.HueError):
            hue.verify_identity({"subject": ((("commonName", "0011223344556688"),),)}, IDENT)

    def test_mismatch_connection_closed_before_http(self):
        conn = hue.BridgeConnection("192.168.1.50", IDENT)
        with patch("http.client.HTTPSConnection.connect") as original:
            conn.sock = Mock()
            conn.sock.getpeercert.return_value = {"subject": ((("commonName", "wrong"),),)}
            sock = conn.sock
            with self.assertRaises(hue.HueError):
                conn.connect()
            original.assert_called_once()
            sock.close.assert_called()

    def test_status(self):
        self.assertEqual(self.cli("status")["lights"], 1)
        self.assertEqual(self.client.writes, [])

    def test_list_lights(self):
        lights = self.cli("list", "lights")
        self.assertEqual(lights[0]["rooms"], ["Study"])
        self.assertEqual(lights[0]["name"], "Desk")
        self.assertNotIn("key", lights[0])

    def test_grouped_room(self):
        self.assertEqual(self.cli("list", "rooms")[0]["grouped_light_id"], G)

    def test_motion_metadata_only(self):
        result = self.cli("list", "motion-areas")
        self.assertEqual(result["candidate_count"], 1)
        self.assertEqual(result["configured_areas"][0]["room"], "Study")
        self.assertNotIn("motion", result["configured_areas"][0])
        self.assertEqual(self.client.writes, [])

    def test_dry_run_default(self):
        plan = self.cli("set", "--light", "desk", "--on", "--brightness", "25")
        self.assertEqual(plan["mode"], "dry-run")
        self.assertEqual(plan["requested"], {"on": {"on": True}, "dimming": {"brightness": 25.0}})
        self.assertEqual(self.client.writes, [])

    def test_apply_and_readback(self):
        plan = self.cli("set", "--light", A, "--on", "--kelvin", "4000", "--apply")
        self.assertEqual(plan["requested"]["color_temperature"]["mirek"], 250)
        self.assertEqual(self.client.writes[0][0:2], ("light", A))
        self.assertEqual(plan["observed_after"]["on"], {"on": True})

    def test_room_dry_run(self):
        plan = self.cli("set", "--room", "Study", "--off")
        self.assertEqual(plan["target"]["id"], G)
        self.assertEqual(self.client.writes, [])

    def test_scene_dry_run_and_explicit_apply(self):
        plan = self.cli("recall", "--scene", "Rest", "--room", "Study")
        self.assertEqual(plan["target"]["id"], S)
        self.assertEqual(self.client.writes, [])
        self.cli("recall", "--scene", S, "--apply")
        self.assertEqual(self.client.writes[0], ("scene", S, {"recall": {"action": "active"}}))

    def test_ambiguous_names_and_wildcard(self):
        self.client.items["light"].append({"id": B, "metadata": {"name": "desk"}, "on": {"on": False}})
        for selector in ("Desk", "*"):
            with self.assertRaises(hue.HueError):
                self.cli("set", "--light", selector, "--on", "--apply")
        self.assertEqual(self.client.writes, [])
        self.cli("set", "--light", B, "--on")

    def test_range_and_unsupported(self):
        for val in ("0", "101", "nan", "4"):
            with self.assertRaises(hue.HueError):
                self.cli("set", "--light", A, "--brightness", val, "--apply")
        with self.assertRaises(hue.HueError):
            self.cli("set", "--room", R, "--kelvin", "3000", "--apply")
        self.assertEqual(self.client.writes, [])

    def test_no_implicit_on(self):
        plan = self.cli("set", "--light", A, "--brightness", "20")
        self.assertNotIn("on", plan["requested"])

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI only")
    def test_dpapi_roundtrip_and_storage_not_plaintext(self):
        sample = "dummy-example-credential"
        self.assertEqual(hue.dpapi(hue.dpapi(sample.encode()), True).decode(), sample)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bridge.json"
            with patch.object(hue, "config_path", return_value=p), patch.dict(os.environ, {}, clear=False):
                os.environ.pop("HUE_APP_KEY", None)
                hue.save_config("192.168.1.50", IDENT, sample)
                self.assertNotIn(sample, p.read_text())
                self.assertEqual(hue.load_config().key, sample)
                with self.assertRaises(hue.HueError):
                    hue.save_config("192.168.1.50", IDENT, sample)

    def test_entrypoint_unpaired_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, LOCALAPPDATA=tmp, XDG_CONFIG_HOME=tmp)
            env.pop("HUE_APP_KEY", None)
            p = subprocess.run([sys.executable, str(Path(hue.__file__)), "status"],
                               capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 1)
            self.assertIn("No bridge configured", json.loads(p.stderr)["error"])
            self.assertEqual(p.stdout, "")


if __name__ == "__main__":
    unittest.main()


