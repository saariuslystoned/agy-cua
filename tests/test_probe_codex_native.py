"""Admission and privacy checks for the native-plugin probe (no model calls)."""
import importlib.util
import inspect
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "probe_codex_native", Path(__file__).resolve().parents[1] / "scripts/probe_codex_native.py",
)
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


class FakeProbe:
    def __init__(self, receipt=None, tier="priority", native=True, thread_model="gpt-6.1-sol"):
        self.receipt = receipt or {"content": [{"type": "text", "text": "PRIVATE_UI_SENTINEL"}]}
        self.tier, self.native, self.thread_model = tier, native, thread_model
        self.methods = []
        self.closed = False

    def send(self, message):
        pass

    def call(self, method, params):
        self.methods.append(method)
        return {
            "initialize": {"userAgent": "test", "platformOs": "macos", "codexHome": "PRIVATE_PATH"},
            "account/read": {"account": {"type": "chatgpt", "email": "PRIVATE_ACCOUNT"}},
            "model/list": {"data": [{"id": "gpt-6.1-sol", "serviceTiers": [{"id": self.tier}]}]},
            "mcpServerStatus/list": {"data": [{"name": "cua_repl", "tools": {"js": {}}}] if self.native else []},
            "thread/start": {"thread": {"id": "test"}, "model": self.thread_model,
                             "serviceTier": "priority", "reasoningEffort": "low"},
            "mcpServer/tool/call": self.receipt,
        }[method]

    def close(self):
        self.closed = True


class AdmissionTests(unittest.TestCase):
    def test_silent_server_is_classified_as_timeout(self):
        client = object.__new__(probe.Probe)
        client.next_id = 0
        client.messages = probe.queue.Queue()
        client.send = lambda message: None
        with self.assertRaisesRegex(TimeoutError, "^app_server_timeout$"):
            client.call("model/list", {}, timeout=0.001)

    def execute(self, fake):
        with patch.object(probe, "Probe", return_value=fake):
            result = probe.run()
        self.assertTrue(fake.closed)
        self.assertNotIn("turn/start", fake.methods)
        return result

    def test_positive_access_does_not_admit_measurement_or_persist_ui(self):
        result = self.execute(FakeProbe())
        self.assertEqual(result["status"], "plugin_accessible_measurement_not_admitted")
        self.assertIsNone(result["cost_usd"])
        encoded = json.dumps(result)
        for private in ("PRIVATE_UI_SENTINEL", "PRIVATE_ACCOUNT", "PRIVATE_PATH"):
            self.assertNotIn(private, encoded)

    def test_denied_plugin_is_blocked(self):
        result = self.execute(FakeProbe(receipt={"isError": True, "content": [
            {"type": "text", "text": "Computer Use was not approved to use Calculator"},
        ]}))
        self.assertEqual(result["blocker"], "native_calculator_not_approved")
        self.assertEqual(result["status"], "blocked")

    def test_other_plugin_error_never_counts_as_access(self):
        result = self.execute(FakeProbe(receipt={"isError": True, "content": [
            {"type": "text", "text": "PRIVATE_ERROR"},
        ]}))
        self.assertEqual(result["blocker"], "native_plugin_call_failed")
        self.assertNotIn("PRIVATE_ERROR", json.dumps(result))

    def test_missing_speed_stops_before_thread(self):
        fake = FakeProbe(tier="default")
        self.assertEqual(self.execute(fake)["blocker"], "sol_fast_not_in_live_catalog")
        self.assertNotIn("thread/start", fake.methods)

    def test_missing_native_plugin_stops_before_thread(self):
        fake = FakeProbe(native=False)
        self.assertEqual(self.execute(fake)["blocker"], "native_plugin_not_in_inventory")
        self.assertNotIn("thread/start", fake.methods)

    def test_substituted_model_stops_before_app_access(self):
        fake = FakeProbe(thread_model="other")
        self.assertEqual(self.execute(fake)["blocker"], "thread_configuration_mismatch")
        self.assertNotIn("mcpServer/tool/call", fake.methods)

    def test_rpc_error_closes_process(self):
        fake = FakeProbe()
        fake.call = lambda *args: (_ for _ in ()).throw(RuntimeError("app_server_rpc_error"))
        self.assertEqual(self.execute(fake)["blocker"], "app_server_rpc_error")


class ScriptedStdout:
    def __init__(self, lines):
        self.lines = list(lines)
        self.sizes = []

    def readline(self, size=-1):
        self.sizes.append(size)
        if not self.lines:
            return ""
        return self.lines.pop(0)

    def __iter__(self):
        self.sizes.append(-1)
        return iter(self.lines)


class ProtocolTests(unittest.TestCase):
    def client(self, lines):
        stdout = ScriptedStdout(lines)
        client = object.__new__(probe.Probe)
        client.next_id = 0
        client.messages = probe.queue.Queue()
        client.process = type("Proc", (), {"stdout": stdout, "stdin": None})()
        client.send = lambda message: None
        client._read()
        return client, stdout

    def assert_protocol_error(self, lines):
        client, _stdout = self.client(lines)
        with self.assertRaises(Exception) as caught:
            client.call("model/list", {}, timeout=0.2)
        self.assertEqual(type(caught.exception), RuntimeError)
        self.assertEqual(str(caught.exception), "app_server_protocol_error")

    def test_malformed_frame_is_not_a_clean_close(self):
        self.assert_protocol_error(["not-json\n", '{"id": 1, "result": {}}\n'])

    def test_json_null_is_not_a_clean_close(self):
        self.assert_protocol_error(["null\n"])

    def test_json_array_is_not_a_clean_close(self):
        self.assert_protocol_error(["[]\n"])

    def test_reader_bounds_each_line(self):
        _client, stdout = self.client([])
        self.assertTrue(any(isinstance(size, int) and size > 0 for size in stdout.sizes))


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


class OrphanTests(unittest.TestCase):
    def test_close_kills_descendant_that_ignores_sigterm(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "grand.pid"
            binary = root / "bin"
            binary.mkdir()
            codex = binary / "codex"
            codex.write_text(
                "#!" + sys.executable + "\n"
                "import os, signal, time\n"
                "if os.fork() == 0:\n"
                "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "    open(" + repr(str(marker)) + ", 'w').write(str(os.getpid()))\n"
                "    for fd in (0, 1, 2):\n"
                "        try:\n"
                "            os.close(fd)\n"
                "        except OSError:\n"
                "            pass\n"
                "    time.sleep(60)\n"
                "    os._exit(0)\n"
                "time.sleep(60)\n"
            )
            codex.chmod(0o755)
            previous_path = os.environ.get("PATH")
            os.environ["PATH"] = str(binary) + ":/usr/bin:/bin"
            client = None
            grand = None
            try:
                kwargs = {}
                if "grace" in inspect.signature(probe.Probe).parameters:
                    kwargs["grace"] = 0.2
                client = probe.Probe(**kwargs)
                deadline = time.time() + 2
                while time.time() < deadline and not marker.exists():
                    time.sleep(0.01)
                self.assertTrue(marker.exists(), "descendant pid was not published")
                grand = int(marker.read_text().strip())
                started = time.time()
                client.close()
                self.assertLess(time.time() - started, 1.5)
                self.assertTrue(process_gone(client.process.pid))
                self.assertTrue(process_gone(grand))
            finally:
                if client is not None and client.process is not None:
                    kill_pid(client.process.pid)
                kill_pid(grand)
                if previous_path is None:
                    os.environ.pop("PATH", None)
                else:
                    os.environ["PATH"] = previous_path


if __name__ == "__main__":
    unittest.main()
