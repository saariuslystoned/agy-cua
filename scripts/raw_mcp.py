#!/usr/bin/env python3
"""Talk to `cua-driver mcp` over raw stdio JSON-RPC, independent of Antigravity.

Used by the qualification harness to check results on a fresh connection.

  raw_mcp.py call <tool> '<json-args>'           print text content and structuredContent
  raw_mcp.py window-state <app-name> [--png OUT]  print the app window's static texts
"""
import base64
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time

DRIVER_CANDIDATES = [
    os.environ.get("AGY_CUA_DRIVER", ""),
    os.path.expanduser("~/.local/bin/cua-driver"),
    "/Applications/CuaDriver.app/Contents/MacOS/cua-driver",
]


def driver_path():
    for candidate in DRIVER_CANDIDATES:
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    sys.exit("cua-driver not found; install it from https://cua.ai/driver/install.sh")


# One JSON-RPC frame. Large enough for a window screenshot, still bounded.
MAX_FRAME_CHARS = 32 * 1024 * 1024


def _signal_owned_process(proc, sig, group=None):
    pid = proc.pid
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return
    if group is None:
        group = False
        if hasattr(os, "killpg") and hasattr(os, "getpgid"):
            try:
                group = os.getpgid(pid) == pid
            except (ProcessLookupError, PermissionError, OSError):
                group = False
    if group:
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.send_signal(sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _process_group_leader(proc):
    pid = proc.pid
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if not hasattr(os, "killpg") or not hasattr(os, "getpgid"):
        return False
    try:
        return os.getpgid(pid) == pid
    except (ProcessLookupError, PermissionError, OSError):
        return False


def _reap_owned_process(proc, grace):
    if proc is None:
        return
    # Remember leadership while the pid is still alive. After it exits, killpg
    # is the only signal that still reaches descendants that ignored SIGTERM.
    leader = _process_group_leader(proc) if proc.poll() is None else False
    if proc.poll() is None:
        _signal_owned_process(proc, signal.SIGTERM, group=leader)
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
    else:
        try:
            proc.wait(timeout=0)
        except (subprocess.TimeoutExpired, OSError):
            pass
    if leader or proc.poll() is None:
        _signal_owned_process(proc, signal.SIGKILL, group=leader)
        try:
            proc.wait(timeout=grace)
        except (subprocess.TimeoutExpired, OSError):
            pass


class Session:
    def __init__(self, timeout=30.0, grace=0.5):
        self.timeout = timeout
        self.grace = grace
        self.proc = None
        self.reader = None
        self._closed = False
        self.messages = queue.Queue()
        self.next_id = 0
        self.proc = subprocess.Popen(
            [driver_path(), "mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=True,
            env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": os.environ["HOME"]},
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.request("initialize", {
                "protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "agy-cua-raw", "version": "0"},
            })
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            while True:
                line = self.proc.stdout.readline(MAX_FRAME_CHARS)
                if line == "":
                    return
                if len(line) >= MAX_FRAME_CHARS and not line.endswith("\n"):
                    self.messages.put(RuntimeError("mcp_protocol_error"))
                    return
                try:
                    message = json.loads(line)
                except ValueError:
                    self.messages.put(RuntimeError("mcp_protocol_error"))
                    return
                if not isinstance(message, dict):
                    self.messages.put(RuntimeError("mcp_protocol_error"))
                    return
                self.messages.put(message)
        except OSError:
            self.messages.put(RuntimeError("mcp_protocol_error"))
        finally:
            self.messages.put(None)

    def _send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def _take(self, timeout):
        try:
            message = self.messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("mcp_timeout") from exc
        if isinstance(message, BaseException):
            raise RuntimeError("mcp_protocol_error") from message
        if message is None:
            raise RuntimeError("mcp_closed")
        if not isinstance(message, dict):
            raise RuntimeError("mcp_protocol_error")
        return message

    def request(self, method, params):
        self.next_id += 1
        request_id = self.next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("mcp_timeout")
            message = self._take(remaining)
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(f"{method} failed: {message['error']}")
                return message["result"]

    def call(self, tool, arguments):
        return self.request("tools/call", {"name": tool, "arguments": arguments})

    def close(self):
        if self._closed:
            return
        self._closed = True
        proc = self.proc
        self.proc = None
        if proc is not None:
            _reap_owned_process(proc, self.grace)
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
        reader = self.reader
        if reader is not None and reader.is_alive() and threading.current_thread() is not reader:
            reader.join(timeout=self.grace)


def text_of(result):
    return "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")


def window_state(app_name, png_out):
    session = Session()
    try:
        apps = session.call("list_apps", {}).get("structuredContent", {}).get("apps", [])
        running = [a for a in apps if a.get("name") == app_name and a.get("running", a.get("pid"))]
        if not running:
            sys.exit(f"{app_name} is not running")
        pid = running[0]["pid"]
        windows = session.call("list_windows", {"pid": pid}).get("structuredContent", {}).get("windows", [])
        titled = [w for w in windows if w.get("title") == app_name] or windows
        if not titled:
            sys.exit(f"{app_name} (pid {pid}) has no windows")
        window_id = titled[0]["window_id"]
        result = session.call("get_window_state", {
            "pid": pid, "window_id": window_id, "include_screenshot": bool(png_out),
        })
    finally:
        session.close()
    text = text_of(result)
    static_texts = [t.replace("‎", "") for t in re.findall(r'AXStaticText = "([^"]*)"', text)]
    print(json.dumps({"pid": pid, "window_id": window_id, "static_texts": static_texts[:5],
                      "text_has_snapshot_id": "snapshot_id" in text}))
    for content in result.get("content", []):
        if png_out and content.get("type") == "image":
            with open(png_out, "wb") as handle:
                handle.write(base64.b64decode(content["data"]))


def main(argv):
    if len(argv) >= 3 and argv[1] == "call":
        session = Session()
        try:
            result = session.call(argv[2], json.loads(argv[3]) if len(argv) > 3 else {})
        finally:
            session.close()
        print(text_of(result))
        print(json.dumps(result.get("structuredContent"), indent=2))
    elif len(argv) >= 3 and argv[1] == "window-state":
        png_out = argv[argv.index("--png") + 1] if "--png" in argv else None
        window_state(argv[2], png_out)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main(sys.argv)
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        sys.exit(str(exc) or type(exc).__name__)
