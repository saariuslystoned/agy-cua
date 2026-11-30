"""Host-only raw MCP session lifecycle tests. No driver binary is launched."""

import importlib.util
import inspect
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("raw_mcp_guard", ROOT / "scripts" / "raw_mcp.py")
raw = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(raw)


def session_kwargs(timeout, grace):
    params = inspect.signature(raw.Session).parameters
    kwargs = {}
    if "timeout" in params:
        kwargs["timeout"] = timeout
    if "grace" in params:
        kwargs["grace"] = grace
    return kwargs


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


class RawMcpSessionTest(unittest.TestCase):
    def setUp(self):
        self._previous = os.environ.get("AGY_CUA_DRIVER")
        self._candidates = list(raw.DRIVER_CANDIDATES)
        self._tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self._tmpdir.name)
        self.pids = []
        self.threads = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for pid in self.pids:
            kill_pid(pid)
        for thread in self.threads:
            thread.join(2)
        if self._previous is None:
            os.environ.pop("AGY_CUA_DRIVER", None)
        else:
            os.environ["AGY_CUA_DRIVER"] = self._previous
        raw.DRIVER_CANDIDATES = self._candidates
        self._tmpdir.cleanup()

    def use_driver(self, path):
        # The candidate list is captured when the module loads, so point it at
        # this test's executable before opening a session.
        raw.DRIVER_CANDIDATES = [str(path)]
        os.environ["AGY_CUA_DRIVER"] = str(path)
        self.assertEqual(raw.driver_path(), str(path))

    def track(self, path):
        if path.exists() and path.read_text().strip().isdigit():
            pid = int(path.read_text().strip())
            if pid not in self.pids:
                self.pids.append(pid)
            return pid
        return None

    def wait_pid(self, path, timeout=2):
        deadline = time.time() + timeout
        while time.time() < deadline:
            pid = self.track(path)
            if pid:
                return pid
            time.sleep(0.01)
        self.fail("driver pid was not published")

    def test_bad_frame_closes_a_driver_that_ignores_sigterm(self):
        marker = self.root / "driver.pid"
        driver = self.root / "driver"
        write_executable(driver, (
            "import os, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "open(" + repr(str(marker)) + ", 'w').write(str(os.getpid()))\n"
            "sys.stdout.write('not-json\\n')\n"
            "sys.stdout.flush()\n"
            "time.sleep(60)\n"
        ))
        self.use_driver(driver)
        with self.assertRaises(Exception) as caught:
            raw.Session(**session_kwargs(0.4, 0.2))
        pid = self.wait_pid(marker)
        self.assertEqual(type(caught.exception), RuntimeError)
        self.assertEqual(str(caught.exception), "mcp_protocol_error")
        self.assertTrue(process_gone(pid))

    def test_silent_driver_times_out_and_is_reaped(self):
        marker = self.root / "driver.pid"
        driver = self.root / "driver"
        write_executable(driver, (
            "import os, signal, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "open(" + repr(str(marker)) + ", 'w').write(str(os.getpid()))\n"
            "time.sleep(60)\n"
        ))
        self.use_driver(driver)
        box = {}

        def run():
            try:
                box["session"] = raw.Session(**session_kwargs(0.4, 0.2))
            except BaseException as exc:
                box["exc"] = exc

        thread = threading.Thread(target=run)
        self.threads.append(thread)
        thread.start()
        pid = self.wait_pid(marker)
        thread.join(2)
        self.assertFalse(thread.is_alive(), "session init hung")
        self.assertIn("mcp_timeout", str(box.get("exc")))
        self.assertTrue(process_gone(pid))

    def test_close_kills_descendant_that_ignores_sigterm(self):
        parent_marker = self.root / "parent.pid"
        grand_marker = self.root / "grand.pid"
        driver = self.root / "driver"
        write_executable(driver, (
            "import json, os, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "if os.fork() == 0:\n"
            "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "    open(" + repr(str(grand_marker)) + ", 'w').write(str(os.getpid()))\n"
            "    for fd in (0, 1, 2):\n"
            "        try:\n"
            "            os.close(fd)\n"
            "        except OSError:\n"
            "            pass\n"
            "    time.sleep(60)\n"
            "    os._exit(0)\n"
            "open(" + repr(str(parent_marker)) + ", 'w').write(str(os.getpid()))\n"
            "line = sys.stdin.readline()\n"
            "msg = json.loads(line)\n"
            "sys.stdout.write(json.dumps({'jsonrpc':'2.0','id':msg['id'],'result':{}}) + '\\n')\n"
            "sys.stdout.flush()\n"
            "time.sleep(60)\n"
        ))
        self.use_driver(driver)
        box = {}

        def run():
            try:
                box["session"] = raw.Session(**session_kwargs(2.0, 0.2))
            except BaseException as exc:
                box["exc"] = exc

        thread = threading.Thread(target=run)
        self.threads.append(thread)
        thread.start()
        parent = self.wait_pid(parent_marker)
        grand = self.wait_pid(grand_marker)
        thread.join(3)
        self.assertFalse(thread.is_alive(), "session init hung")
        self.assertNotIn("exc", box, str(box.get("exc")))
        box["session"].close()
        self.assertTrue(process_gone(parent))
        self.assertTrue(process_gone(grand))


if __name__ == "__main__":
    unittest.main()
