import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from helpers import REPO

NORMAL = {"repo": "/home/u/IdeaProjects/voice-to-claude", "py": "/usr/bin/python3",
          "claude": "/home/u/.local/bin/claude", "logs": "/home/u/.local/state/voice-to-claude"}
AWKWARD = {"repo": "/home/u/My Projects & <Co>/voice 100% \"q\" \\ x", "py": "/opt/py 3/bin/python3",
           "claude": "/home/u/my bin/claude", "logs": "/home/u/Logs & co/voice-to-claude"}


def render(function: str, paths: dict, **extra) -> str:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/home/u",
        "VTC_REPO": paths["repo"], "PY": paths["py"], "VTC_CLAUDE_BIN": paths["claude"],
        "VTC_LOG_DIR": paths["logs"], "VTC_PORT": "8787", "VTC_MODEL": "haiku", "VTC_TIMEOUT": "30.0",
        "VTC_LOG_LEVEL": "debug", "VTC_SERVICE_PATH": "/home/u/my bin:/usr/bin:/bin",
    }
    env.update(extra)
    script = f". {shlex.quote(str(REPO / 'lib' / 'common.sh'))} && {function}"
    return subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, check=True).stdout


def parse_unit(text: str) -> dict:
    """Return {'ExecStart': [args], 'Environment': {k: v}, other keys: value} with systemd unquoting."""
    unit = {"Environment": {}}
    for line in text.splitlines():
        if "=" not in line or line.startswith(("[", "#")):
            continue
        key, value = line.split("=", 1)
        words = [w.replace("%%", "%") for w in shlex.split(value)] if key in ("ExecStart", "Environment") else None
        if key == "ExecStart":
            unit["ExecStart"] = words
        elif key == "Environment":
            name, env_value = words[0].split("=", 1)
            unit["Environment"][name] = env_value
        else:
            unit[key] = value
    return unit


class ServiceFilesTest(unittest.TestCase):
    def check_unit(self, paths):
        unit = parse_unit(render("vtc_render_systemd_unit", paths))
        self.assertEqual(unit["ExecStart"], [paths["py"], paths["repo"] + "/server.py"])
        self.assertEqual(unit["Environment"], {
            "PATH": "/home/u/my bin:/usr/bin:/bin", "VTC_CLAUDE_BIN": paths["claude"], "VTC_PORT": "8787",
            "VTC_MODEL": "haiku", "VTC_TIMEOUT": "30.0", "VTC_LOG_LEVEL": "debug"})
        self.assertEqual(unit["Restart"], "on-failure")
        self.assertEqual(unit["WantedBy"], "default.target")

    def check_plist(self, paths):
        plist = plistlib.loads(render("vtc_render_launchd_plist", paths).encode("utf-8"))
        self.assertEqual(plist["Label"], "dev.voice-to-claude")
        self.assertEqual(plist["ProgramArguments"], [paths["py"], paths["repo"] + "/server.py"])
        self.assertEqual(plist["EnvironmentVariables"], {
            "PATH": "/home/u/my bin:/usr/bin:/bin", "VTC_CLAUDE_BIN": paths["claude"], "VTC_PORT": "8787",
            "VTC_MODEL": "haiku", "VTC_TIMEOUT": "30.0", "VTC_LOG_LEVEL": "debug"})
        self.assertIs(plist["RunAtLoad"], True)
        self.assertIs(plist["KeepAlive"], True)
        self.assertEqual(plist["StandardErrorPath"], paths["logs"] + "/launchd.err.log")
        self.assertEqual(plist["StandardOutPath"], paths["logs"] + "/launchd.out.log")

    def test_unit_and_plist_for_normal_paths(self):
        self.check_unit(NORMAL)
        self.check_plist(NORMAL)

    def test_unit_and_plist_survive_awkward_paths(self):
        self.check_unit(AWKWARD)
        self.check_plist(AWKWARD)

    def test_service_path_starts_with_claude_and_python_dirs(self):
        out = render("vtc_service_path", NORMAL).strip()
        self.assertTrue(out.startswith("/home/u/.local/bin:/usr/bin:"), out)
        self.assertIn(":/usr/local/bin:", out)

    def test_install_env_round_trip_and_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            render("vtc_write_install_env", NORMAL, VTC_STATE_DIR=tmp, VTC_MODEL="it's haiku")
            env_file = shlex.quote(str(Path(tmp) / "install.env"))
            read = 'printf "%s|%s" "$VTC_MODEL" "$VTC_PORT"'
            clean = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            sourced = subprocess.run(["bash", "-c", f". {env_file}; {read}"], env=clean,
                                     capture_output=True, text=True, check=True).stdout
            self.assertEqual(sourced, "it's haiku|8787")
            preset = subprocess.run(["bash", "-c", f". {env_file}; {read}"], env={**clean, "VTC_PORT": "9000"},
                                    capture_output=True, text=True, check=True).stdout
            self.assertEqual(preset, "it's haiku|9000")

    def test_safe_rm_dir_refuses_unexpected_paths(self):
        with tempfile.TemporaryDirectory() as home:
            victim = Path(home) / "precious"
            victim.mkdir()
            target = Path(home) / ".local" / "state" / "voice-to-claude"
            target.mkdir(parents=True)
            render(f"vtc_safe_rm_dir {shlex.quote(str(victim))}; vtc_safe_rm_dir {shlex.quote(str(target))}",
                   NORMAL, HOME=home)
            self.assertTrue(victim.exists())
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
