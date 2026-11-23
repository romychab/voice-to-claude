import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from helpers import REPO

NORMAL = {"repo": "/home/u/IdeaProjects/voice-to-claude", "py": "/usr/bin/python3",
          "key": "/home/u/.local/state/voice-to-claude/api-key", "logs": "/home/u/.local/state/voice-to-claude"}
AWKWARD = {"repo": "/home/u/My Projects & <Co>/voice 100% \"q\" \\ x", "py": "/opt/py 3/bin/python3",
           "key": "/home/u/Logs & co/api key", "logs": "/home/u/Logs & co/voice-to-claude"}


def run_bash(function: str, paths: dict, input: str = "", **extra) -> subprocess.CompletedProcess:
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/home/u",
        "VTC_REPO": paths["repo"], "PY": paths["py"], "VTC_API_KEY_FILE": paths["key"],
        "VTC_API_BASE_URL": "https://api.example.com", "VTC_LOG_DIR": paths["logs"], "VTC_PORT": "8787", "VTC_MODEL": "haiku", "VTC_TIMEOUT": "30.0",
        "VTC_LOG_LEVEL": "debug", "VTC_SERVICE_PATH": "/home/u/my bin:/usr/bin:/bin",
    }
    env.update(extra)
    script = f". {shlex.quote(str(REPO / 'lib' / 'common.sh'))} && {function}"
    return subprocess.run(["/bin/bash", "-c", script], env=env, input=input, capture_output=True, text=True)


def render(function: str, paths: dict, input: str = "", **extra) -> str:
    result = run_bash(function, paths, input, **extra)
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, function, result.stdout, result.stderr)
    return result.stdout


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
            "PATH": "/home/u/my bin:/usr/bin:/bin", "VTC_PORT": "8787", "VTC_MODEL": "haiku",
            "VTC_TIMEOUT": "30.0", "VTC_LOG_LEVEL": "debug", "VTC_API_KEY_FILE": paths["key"],
            "VTC_API_BASE_URL": "https://api.example.com"})
        self.assertEqual(unit["Restart"], "on-failure")
        self.assertEqual(unit["WantedBy"], "default.target")

    def check_plist(self, paths):
        plist = plistlib.loads(render("vtc_render_launchd_plist", paths).encode("utf-8"))
        self.assertEqual(plist["Label"], "dev.voice-to-claude")
        self.assertEqual(plist["ProgramArguments"], [paths["py"], paths["repo"] + "/server.py"])
        self.assertEqual(plist["EnvironmentVariables"], {
            "PATH": "/home/u/my bin:/usr/bin:/bin", "VTC_PORT": "8787", "VTC_MODEL": "haiku",
            "VTC_TIMEOUT": "30.0", "VTC_LOG_LEVEL": "debug", "VTC_API_KEY_FILE": paths["key"],
            "VTC_API_BASE_URL": "https://api.example.com"})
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

    def test_service_path_starts_with_python_dir(self):
        out = render("vtc_service_path", NORMAL).strip()
        self.assertTrue(out.startswith("/usr/bin:/usr/local/bin:"), out)
        self.assertIn(":/opt/homebrew/bin:", out)

    def test_write_key_creates_private_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "api-key"
            render('vtc_write_key "$F"', NORMAL, F=str(key_file), input="  sk-abc \n")
            self.assertEqual(key_file.read_text(), "sk-abc\n")
            self.assertEqual(os.stat(key_file).st_mode & 0o777, 0o600)
            self.assertFalse(Path(str(key_file) + ".tmp").exists())

    def test_write_key_rejects_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "api-key"
            result = run_bash('vtc_write_key "$F"', NORMAL, F=str(key_file), input="\n")
            self.assertEqual(result.returncode, 1)
            self.assertFalse(key_file.exists())
            self.assertFalse(Path(str(key_file) + ".tmp").exists())

    def test_build_venv_never_deletes_custom_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            decoy = Path(tmp) / "proj" / "venv"
            (decoy / "bin").mkdir(parents=True)
            (decoy / "bin" / "python").write_text("#!/bin/sh\nexit 1\n")
            (decoy / "bin" / "python").chmod(0o755)
            result = run_bash("vtc_build_venv", NORMAL, HOME=tmp, VTC_STATE_DIR=str(Path(tmp) / "state"),
                              VTC_VENV=str(decoy), VTC_PYTHON=sys.executable)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("VTC_VENV=", result.stderr)
            self.assertTrue((decoy / "bin" / "python").exists())

    def test_venv_removable_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = str(Path(tmp) / "state")
            def removable(path, **extra):
                env = {"HOME": tmp, "VTC_STATE_DIR": state, **extra}
                return run_bash(f"vtc_venv_removable {shlex.quote(path)}", NORMAL, **env).returncode == 0
            self.assertTrue(removable(state + "/venv"))
            self.assertFalse(removable(tmp + "/proj/venv"))
            self.assertFalse(removable(state + "/../x/venv"))
            self.assertFalse(removable(state + "/venv/.."))
            self.assertFalse(removable(state + "/venv", VTC_STATE_DIR=""))
            self.assertFalse(removable("/venv", HOME="", VTC_STATE_DIR=""))

    def test_build_venv_removes_broken_default_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            broken = state / "venv"
            (broken / "bin").mkdir(parents=True)
            (broken / "bin" / "python").write_text("#!/bin/sh\nexit 1\n")
            (broken / "bin" / "python").chmod(0o755)
            # A fake Python 3.10+ whose `-m venv` fails, so the run stops after the removal.
            fake = Path(tmp) / "fakepy"
            fake.write_text('#!/bin/sh\n[ "$1" = "-m" ] && exit 1\nexit 0\n')
            fake.chmod(0o755)
            result = run_bash("vtc_build_venv", NORMAL, HOME=tmp, VTC_STATE_DIR=str(state),
                              VTC_VENV=str(broken), VTC_PYTHON=str(fake))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("python3-venv is missing", result.stderr)
            self.assertFalse(broken.exists())

    def test_python310_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_bash("vtc_python310", NORMAL, PATH=tmp)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Python 3.10+ is needed. macOS: brew install python. Ubuntu: sudo apt install "
                          "python3 python3-venv", result.stderr)

    def test_write_key_replaces_loose_leftover_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "api-key"
            leftover = Path(str(key_file) + ".tmp")
            leftover.write_text("old")
            leftover.chmod(0o644)
            render('vtc_write_key "$F"', NORMAL, F=str(key_file), input="sk-abc\n")
            self.assertEqual(os.stat(key_file).st_mode & 0o777, 0o600)
            self.assertEqual(key_file.read_text(), "sk-abc\n")
            self.assertFalse(leftover.exists())

    def test_migrate_model(self):
        out = render("vtc_migrate_model; echo $VTC_MODEL", NORMAL, VTC_MODEL="haiku")
        self.assertEqual(out, "Model setting 'haiku' was a Claude Code alias; now using claude-haiku-5-5\n"
                              "claude-haiku-5-5\n")
        out = render("vtc_migrate_model; echo $VTC_MODEL", NORMAL, VTC_MODEL="claude-haiku-5-5")
        self.assertEqual(out, "claude-haiku-5-5\n")
        for alias in ("sonnet", "opus"):
            out = render("vtc_migrate_model; echo $VTC_MODEL", NORMAL, VTC_MODEL=alias)
            self.assertEqual(out, f"Model setting '{alias}' was a Claude Code alias; now using claude-haiku-5-5\n"
                                  "claude-haiku-5-5\n")

    def test_install_env_has_no_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            render("vtc_write_install_env", NORMAL, VTC_STATE_DIR=tmp, ANTHROPIC_API_KEY="sk-secret")
            text = (Path(tmp) / "install.env").read_text()
            self.assertNotIn("sk-secret", text)
            self.assertIn("VTC_API_KEY_FILE", text)
            self.assertIn("VTC_API_BASE_URL", text)
            self.assertIn("VTC_VENV", text)

    def test_load_config_falls_back_when_venv_broken(self):
        with tempfile.TemporaryDirectory() as tmp:
            venv_python = Path(tmp) / "venv" / "bin" / "python"
            venv_python.parent.mkdir(parents=True)
            venv_python.write_text("#!/bin/sh\nexit 1\n")
            venv_python.chmod(0o755)
            env_path = os.environ.get("PATH", "/usr/bin:/bin")
            out = render('vtc_load_config; echo "$PY $VTC_VENV_OK"', NORMAL, HOME=tmp, VTC_REPO=str(REPO),
                         VTC_VENV=str(Path(tmp) / "venv"), PATH=env_path).strip()
            expected = shutil.which("python3", path=env_path)
            self.assertEqual(out, f"{expected} 0")

    def test_install_env_round_trip_and_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            render("vtc_write_install_env", NORMAL, VTC_STATE_DIR=tmp, VTC_MODEL="it's haiku")
            env_file = shlex.quote(str(Path(tmp) / "install.env"))
            read = 'printf "%s|%s" "$VTC_MODEL" "$VTC_PORT"'
            clean = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            sourced = subprocess.run(["/bin/bash", "-c", f". {env_file}; {read}"], env=clean,
                                     capture_output=True, text=True, check=True).stdout
            self.assertEqual(sourced, "it's haiku|8787")
            preset = subprocess.run(["/bin/bash", "-c", f". {env_file}; {read}"], env={**clean, "VTC_PORT": "9000"},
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
