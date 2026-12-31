"""Compatibility and layout checks; no device access or GUI window."""
import importlib
import json
import os
from pathlib import Path
import re
import runpy
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
ALIASES={
    "hue_agent":"hue_agent_cli.hue_agent",
    "holiday_melody":"hue_agent_cli.effects.holiday_melody",
    "island_bell":"hue_agent_cli.effects.island_bell",
    "print_signal":"hue_agent_cli.printer.print_signal",
    "bambu_reports":"hue_agent_cli.printer.bambu_reports",
}

class Entrypoints(unittest.TestCase):
    def test_legacy_modules_share_identity_with_packaged_code(self):
        for old,new in ALIASES.items():
            with self.subTest(old=old):
                self.assertIs(importlib.import_module(old),importlib.import_module(new))

    def test_root_cli_wrappers_from_other_directory_and_module_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            env=dict(os.environ,LOCALAPPDATA=temp,XDG_CONFIG_HOME=temp)
            env.pop("HUE_APP_KEY",None)
            for name in ("hue_agent","holiday_melody","island_bell","print_signal"):
                with self.subTest(name=name):
                    p=subprocess.run([sys.executable,str(ROOT/(name+".py")),"--help"],cwd=temp,env=env,capture_output=True,text=True)
                    self.assertEqual(p.returncode,0,p.stderr);self.assertIn("--help",p.stdout)
            for module in ("hue_agent_cli",ALIASES["holiday_melody"],ALIASES["island_bell"],ALIASES["print_signal"]):
                with self.subTest(module=module):
                    p=subprocess.run([sys.executable,"-m",module,"--help"],cwd=ROOT,env=env,capture_output=True,text=True)
                    self.assertEqual(p.returncode,0,p.stderr);self.assertIn("--help",p.stdout)
            for command,cwd in (([str(ROOT/"hue_agent.py"),"status"],temp),(["-m","hue_agent_cli","status"],ROOT)):
                p=subprocess.run([sys.executable,*command],cwd=cwd,env=env,capture_output=True,text=True)
                self.assertEqual(p.returncode,1);self.assertIn("No bridge configured",json.loads(p.stderr)["error"])

    def test_gui_shortcut_wrapper_only_calls_packaged_main(self):
        try:gui=importlib.import_module("hue_agent_cli.hue_gui")
        except ImportError:self.skipTest("Optional tkinter unavailable")
        self.assertIs(importlib.import_module("hue_gui"),gui)
        with patch.object(gui,"main") as main:
            with self.assertRaises(SystemExit):runpy.run_path(str(ROOT/"hue_gui.py"),run_name="__main__")
            main.assert_called_once_with()

    def test_asset_and_document_relative_links(self):
        from hue_agent_cli import hue_agent as hue
        self.assertEqual(hue.CA_FILE,ROOT/"hue_agent_cli"/"assets"/"hue-roots.pem")
        ctx=ssl.create_default_context(cafile=str(hue.CA_FILE))
        self.assertGreaterEqual(len(ctx.get_ca_certs()),2)
        for doc in (ROOT/"README.md",*sorted((ROOT/"docs").glob("*.md"))):
            for link in re.findall(r"\]\(([^)]+)\)",doc.read_text(encoding="utf-8")):
                if "://" in link or link.startswith("#"):continue
                with self.subTest(doc=doc.name,link=link):self.assertTrue((doc.parent/link.split("#",1)[0]).exists())

if __name__=="__main__":unittest.main()
