"""Install staging must fail closed without invoking a real plugin installer."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "bin" / "agy-cua"

GIT = r'''
import io, os, sys, tarfile
mode = os.environ.get("FAKE_GIT_MODE", "ok")
args = sys.argv[1:]
if "rev-parse" in args:
    raise SystemExit(0)
if "archive" in args:
    if mode == "fail":
        raise SystemExit(1)
    payload = b"plugin\n"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo("plugin.json")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    sys.stdout.buffer.write(buffer.getvalue())
    sys.stdout.buffer.flush()
    raise SystemExit(0)
raise SystemExit("unexpected git args: " + repr(args))
'''

AGY = r'''
import json, os, sys
path = os.environ["FIXTURE_AGY_LOG"]
with open(path, "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
if "validate" in sys.argv[1:]:
    raise SystemExit(int(os.environ.get("FAKE_AGY_VALIDATE_EXIT", "0")))
raise SystemExit(0)
'''

MKTEMP = r'''#!/bin/sh
dir=$(/usr/bin/mktemp -d "${TMPDIR%/}/agy-stage.XXXXXX")
printf '%s\n' "$dir" >> "$FIXTURE_STAGE_LOG"
printf '%s\n' "$dir"
'''


class InstallTest(unittest.TestCase):
    def run_install(self, *, archive="ok", validate_exit="0"):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            commands = root / "commands"
            commands.mkdir()
            (root / "home").mkdir()
            (root / "tmp").mkdir()
            stage_log = root / "stages"
            agy_log = root / "agy.jsonl"
            git = commands / "git"
            git.write_text("#!" + sys.executable + "\n" + GIT)
            git.chmod(0o755)
            agy = commands / "agy"
            agy.write_text("#!" + sys.executable + "\n" + AGY)
            agy.chmod(0o755)
            mktemp = commands / "mktemp"
            mktemp.write_text(MKTEMP)
            mktemp.chmod(0o755)
            result = subprocess.run(
                ["/bin/bash", str(CLI), "install"],
                capture_output=True,
                text=True,
                timeout=15,
                env={
                    "PATH": str(commands) + ":/usr/bin:/bin",
                    "HOME": str(root / "home"),
                    "LANG": "C.UTF-8",
                    "TMPDIR": str(root / "tmp"),
                    "FIXTURE_STAGE_LOG": str(stage_log),
                    "FIXTURE_AGY_LOG": str(agy_log),
                    "FAKE_GIT_MODE": archive,
                    "FAKE_AGY_VALIDATE_EXIT": str(validate_exit),
                },
            )
            stages = []
            if stage_log.exists():
                stages = [Path(line.strip()) for line in stage_log.read_text().splitlines() if line.strip()]
            calls = []
            if agy_log.exists():
                calls = [json.loads(line) for line in agy_log.read_text().splitlines() if line.strip()]
            return result, stages, calls

    def assert_stage_removed(self, stages):
        self.assertTrue(stages, "install did not stage a temporary tree")
        for path in stages:
            self.assertFalse(path.exists(), "staged tree leaked: " + str(path))

    def test_failed_archive_does_not_validate_or_leak_the_stage(self):
        result, stages, calls = self.run_install(archive="fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])
        self.assertNotIn("Installed.", result.stdout)
        self.assert_stage_removed(stages)

    def test_failed_validate_does_not_install_or_leak_the_stage(self):
        result, stages, calls = self.run_install(validate_exit="2")
        self.assertEqual(result.returncode, 2)
        self.assertEqual([call[:2] for call in calls], [["plugin", "validate"]])
        self.assertNotIn("Installed.", result.stdout)
        self.assert_stage_removed(stages)

    def test_successful_install_removes_the_stage(self):
        result, stages, calls = self.run_install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "Installed. Restart Antigravity (app and any running agy sessions) to load it.",
            result.stdout,
        )
        self.assertEqual(
            [call[:2] for call in calls],
            [["plugin", "validate"], ["plugin", "install"]],
        )
        self.assert_stage_removed(stages)


if __name__ == "__main__":
    unittest.main()
