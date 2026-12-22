"""Checkpoint, resume, and fixture-lifecycle guards. No GUI and no network."""

import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
BENCH_PATH = ROOT / "scripts" / "benchmark_cua.py"
RUNNER_PATH = ROOT / "scripts" / "run_codex_native_benchmark.py"


def load_bench():
    os.environ["AGY_CUA_BENCH_ENV_FILE"] = str(ROOT / "runs" / "__no_env_file__")
    with mock.patch.dict(sys.modules, {"dotenv": None, "google": None, "google.genai": None, "PIL": None}):
        loader = importlib.machinery.SourceFileLoader("benchmark_cua_guard_test", str(BENCH_PATH))
        spec = importlib.util.spec_from_loader("benchmark_cua_guard_test", loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules["benchmark_cua_guard_test"] = module
        loader.exec_module(module)
    return module


def load_runner():
    spec = importlib.util.spec_from_file_location("run_codex_native_benchmark_guard", RUNNER_PATH)
    module = importlib.util.module_from_spec(spec)
    scripts = str(ROOT / "scripts")
    sys.path.insert(0, scripts)
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(scripts)
    return module


def process_gone(pid):
    if not isinstance(pid, int) or pid <= 1:
        return True
    result = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    if result.returncode != 0:
        return True
    stat = result.stdout.strip()
    return stat == "" or stat.startswith("Z")


def kill_pid(pid):
    if not isinstance(pid, int) or pid <= 1:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    for _ in range(30):
        try:
            waited, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if waited == pid:
            return
        time.sleep(0.01)


def write_executable(path, body):
    path.write_text("#!" + sys.executable + "\n" + body)
    path.chmod(0o755)


class CheckpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bench = load_bench()
        cls.runner = load_runner()

    def test_failed_replace_keeps_the_prior_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            target = out / "summary.json"
            prior = '{"kept": true}'
            target.write_text(prior, encoding="utf-8")
            with mock.patch.object(self.bench.os, "replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    self.bench.write_benchmark_summary(out, {"replaced": True})
            self.assertEqual(target.read_text(encoding="utf-8"), prior)
            self.assertEqual(list(out.glob(".summary-*.json.tmp")), [])
            self.bench.write_benchmark_summary(out, {"replaced": True})
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"replaced": True})
            self.assertEqual(list(out.glob(".summary-*.json.tmp")), [])

    def test_corrupt_resume_ancestor_is_not_skipped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            mid = root / "mid.json"
            leaf = root / "leaf.json"
            base = root / "base.json"
            mid.write_text("{", encoding="utf-8")
            base.write_text(json.dumps({
                "resumed_from": None,
                "total_spend_usd": 1.25,
                "results": [],
            }), encoding="utf-8")
            leaf.write_text(json.dumps({
                "resumed_from": str(mid),
                "total_spend_usd": 2.0,
                "results": [],
            }), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "^corrupt_resume_ancestor$"):
                self.bench.restore_resume_state([leaf, base], self.bench.SpendTracker())

    def launch(self, publish_state, driver):
        pidfile = Path(self.launch_root) / "child.pid"
        sleeper = Path(self.launch_root) / "pause_helper"
        if publish_state:
            body = (
                "import os, sys, time\n"
                "args = sys.argv\n"
                "if '--state-file' in args:\n"
                "    open(args[args.index('--state-file') + 1], 'w').write('{}\\n')\n"
                "open(" + repr(str(pidfile)) + ", 'w').write(str(os.getpid()))\n"
                "time.sleep(60)\n"
            )
        else:
            body = (
                "import os, time\n"
                "open(" + repr(str(pidfile)) + ", 'w').write(str(os.getpid()))\n"
                "time.sleep(60)\n"
            )
        write_executable(sleeper, body)
        original_sleep = time.sleep
        task = self.bench.TaskSpec(
            task_id="T_state",
            tier="fixture",
            title="state",
            target_kind="fixture",
            fixture_mode="form",
            prompt="",
            setup_fn=None,
            verify_fn=lambda *args, **kwargs: (True, "", {}),
            fixture_args=[],
        )
        with mock.patch.object(self.bench, "ensure_fixture_binary", return_value=sleeper), \
             mock.patch.object(self.bench.time, "sleep", lambda _seconds: original_sleep(0.01)):
            self.bench.launch_target_for_task(task, driver, Path(self.launch_root), "arm")
        return pidfile

    def test_missing_state_file_reaps_the_fixture_without_calling_the_driver(self):
        with tempfile.TemporaryDirectory() as directory:
            self.launch_root = directory
            pidfile = Path(directory) / "child.pid"
            self.addCleanup(lambda: kill_pid(int(pidfile.read_text())) if pidfile.exists() and pidfile.read_text().strip().isdigit() else None)
            driver = mock.Mock()
            driver.call_tool.side_effect = RuntimeError("driver should not run")
            with self.assertRaises(RuntimeError) as caught:
                self.launch(False, driver)
            self.assertIn("state file", str(caught.exception))
            self.assertFalse(driver.call_tool.called)
            self.assertTrue(pidfile.exists())
            self.assertTrue(process_gone(int(pidfile.read_text().strip())))

    def test_driver_failure_reaps_the_fixture(self):
        with tempfile.TemporaryDirectory() as directory:
            self.launch_root = directory
            pidfile = Path(directory) / "child.pid"
            self.addCleanup(lambda: kill_pid(int(pidfile.read_text())) if pidfile.exists() and pidfile.read_text().strip().isdigit() else None)
            driver = mock.Mock()
            driver.call_tool.side_effect = RuntimeError("list_windows failed")
            with self.assertRaisesRegex(RuntimeError, "^list_windows failed$"):
                self.launch(True, driver)
            self.assertTrue(pidfile.exists())
            self.assertTrue(process_gone(int(pidfile.read_text().strip())))

    def test_cleanup_kills_a_descendant_that_ignores_sigterm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "grand.pid"
            helper = root / "pause_helper"
            write_executable(helper, (
                "import os, signal, time\n"
                "if os.fork() == 0:\n"
                "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "    open(" + repr(str(marker)) + ", 'w').write(str(os.getpid()))\n"
                "    time.sleep(60)\n"
                "    os._exit(0)\n"
                "time.sleep(60)\n"
            ))
            proc = subprocess.Popen([str(helper)], start_new_session=True)
            grand = None
            previous = sys.modules.get("native_benchmark_authority")
            sys.modules["native_benchmark_authority"] = self.bench
            try:
                deadline = time.time() + 2
                while time.time() < deadline and not marker.exists():
                    time.sleep(0.01)
                self.assertTrue(marker.exists(), "descendant pid was not published")
                grand = int(marker.read_text().strip())
                self.runner.cleanup(proc)
                self.assertTrue(process_gone(proc.pid))
                self.assertTrue(process_gone(grand))
            finally:
                kill_pid(proc.pid)
                kill_pid(grand)
                if previous is None:
                    sys.modules.pop("native_benchmark_authority", None)
                else:
                    sys.modules["native_benchmark_authority"] = previous


if __name__ == "__main__":
    unittest.main()
