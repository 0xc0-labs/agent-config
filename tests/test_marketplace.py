"""Offline catalog checks and an opt-in, credential-free Codex installation test."""

import json
import os
import select
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "codex-plugins/scheduler"
SELECTOR = "scheduler@0xc0-labs"


def discover(cwd, env):
    with subprocess.Popen(["codex", "app-server"], cwd=cwd, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as server:
        try:
            for request in [
                {"id": 1, "method": "initialize",
                 "params": {"clientInfo": {"name": "scheduler-test", "version": "1"}}},
                {"method": "initialized"},
                {"id": 2, "method": "skills/list", "params": {}},
            ]:
                server.stdin.write(json.dumps(request).encode() + b"\n")
            deadline = time.monotonic() + 15
            while select.select([server.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                line = server.stdout.readline()
                if not line:
                    break
                response = json.loads(line)
                if response.get("id") == 2:
                    return response["result"]["data"][0]["skills"]
            raise AssertionError("skills/list did not return")
        finally:
            server.kill()


class Marketplace(unittest.TestCase):
    def test_catalog(self):
        catalog = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
        manifest = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text())
        entry = next(item for item in catalog["plugins"] if item["name"] == manifest["name"])
        self.assertEqual(f"{entry['name']}@{catalog['name']}", SELECTOR)
        self.assertEqual(ROOT / entry["source"]["path"], PLUGIN)
        self.assertEqual(entry["policy"]["installation"], "AVAILABLE")
        self.assertEqual(manifest["version"], "0.2.0")
        for name in ("schedule", "loop"):
            skill = PLUGIN / manifest["skills"] / name
            self.assertIn(f"name: {name}\n", (skill / "SKILL.md").read_text())
            self.assertIn("allow_implicit_invocation: false", (skill / "agents/openai.yaml").read_text())

    @unittest.skipUnless(os.getenv("TEST_CODEX_INSTALL") == "1", "opt in to local Codex CLI")
    def test_install(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="scheduler test ")))
        profile = home / "profile"
        profile.mkdir()
        repo = home / "unrelated"
        env = dict(PATH=os.environ["PATH"], HOME=str(home), CODEX_HOME=str(profile))

        def run(*args, cwd=repo):
            return subprocess.run(args, cwd=cwd, env=env, check=True, timeout=30,
                                  stdout=subprocess.PIPE, text=True).stdout

        run("git", "init", "-q", repo, cwd=home)
        run("codex", "plugin", "marketplace", "add", ROOT)
        installed = json.loads(run("codex", "plugin", "add", SELECTOR, "--json"))
        base = Path(installed["installedPath"])
        self.assertTrue(base.resolve().is_relative_to(profile.resolve()))
        skills = {s["name"]: Path(s["path"]) for s in discover(repo, env)
                  if s.get("pluginId") == SELECTOR and s["enabled"]}
        self.assertEqual(skills, {f"scheduler:{name}": base / "skills" / name / "SKILL.md"
                                  for name in ("schedule", "loop")})
        script = skills["scheduler:schedule"].parent / "scripts/schedule.py"
        preview = run(sys.executable, "-I", script, "preview", "--every", "15m", "--zone", "UTC")
        self.assertEqual(len(preview.splitlines()), 1)
        run("codex", "plugin", "remove", SELECTOR)
        run("codex", "plugin", "marketplace", "remove", "0xc0-labs")


if __name__ == "__main__":
    unittest.main()
