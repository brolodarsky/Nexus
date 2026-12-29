"""
supervisor.py — Zero-Drop Pure-Stdlib `stdio` Hot-Reload Supervisor for the Nexus FastMCP Server.

Architecture & Design Rationale:
  IDE hosts spawn `stdio` MCP servers once per window and keep the JSON-RPC pipe open for hours or days.
  When engine code changes under `src/nexus/`, long-lived workers hold stale schemas and old fixes until
  manually restarted. This supervisor sits as a tiny (<20 MB, 100% stdlib) proxy on the IDE's `stdin`/`stdout`
  pipe, forwards JSON-RPC frames untouched to a child `nexus.mcp.server --worker` process, monitors source
  mtimes while idle, performs a transactional candidate handshake before swapping workers, and emits
  `notifications/tools/list_changed` + `notifications/resources/list_changed` so the host refreshes schemas
  without ever dropping the `stdio` connection.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO, Optional, Sequence

# Default watch root points to `src/nexus/` (two levels above `src/nexus/mcp/supervisor.py`).
DEFAULT_WATCH_ROOT = Path(__file__).resolve().parents[1]

# Directories skipped during mtime scans so Node dependencies, caches, and runtime artifacts stay invisible.
_IGNORED_DIR_NAMES = frozenset(
    {
        "__pycache__",
        "node_modules",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

# Extensions that affect runtime behavior or tool schemas (ignores SQLite `.db`/`.db-wal`, `.log`, `.jsonl`).
_WATCHED_EXTENSIONS = (".py", ".js", ".json")

# Sentinel JSON-RPC ID used strictly for supervisor-to-candidate `initialize` probes (never leaked to host).
_CANDIDATE_INIT_ID = "__nexus_supervisor_init__"

# Wait briefly after detecting an mtime change so multi-file saves settle into one worker reload.
_RELOAD_DEBOUNCE_SECONDS = 0.35


# Signature breakdown:
# - watch_root: Optional[Path] directory tree to scan; defaults to `src/nexus/`.
# - Returns tuple[int, int, int]: `(file_count, max_mtime_ns, sum_mtime_ns)` source fingerprint.
def compute_source_fingerprint(watch_root: Optional[Path] = None) -> tuple[int, int, int]:
    """Compute a fast, deterministic mtime fingerprint over `.py`, `.js`, and `.json` files in `watch_root`."""
    root = Path(watch_root) if watch_root is not None else DEFAULT_WATCH_ROOT
    if not root.exists():
        return (0, 0, 0)

    file_count = 0
    max_mtime_ns = 0
    sum_mtime_ns = 0

    for dirpath, dirnames, filenames in os.walk(root):
        # Mutating `dirnames[:]` in-place prevents `os.walk` from descending into ignored folders.
        dirnames[:] = [d for d in dirnames if d not in _IGNORED_DIR_NAMES]
        for filename in filenames:
            if not filename.endswith(_WATCHED_EXTENSIONS):
                continue
            full_path = os.path.join(dirpath, filename)
            try:
                mtime_ns = os.stat(full_path).st_mtime_ns
            except OSError:
                # Tolerate transient swap/delete races while an editor writes a file atomically.
                continue
            file_count += 1
            if mtime_ns > max_mtime_ns:
                max_mtime_ns = mtime_ns
            sum_mtime_ns += mtime_ns

    return (file_count, max_mtime_ns, sum_mtime_ns)


# Signature breakdown:
# - payload: dict representing a single JSON-RPC 2.0 frame.
# - Returns bytes: compact UTF-8 JSON line terminated with `\n` matching `mcp.server.stdio` framing.
def _encode_jsonrpc_frame(payload: dict[str, Any]) -> bytes:
    """Serialize a JSON-RPC message dict into one UTF-8 newline-delimited frame."""
    return (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


# Signature breakdown:
# - raw_line: bytes read from a newline-delimited JSON-RPC pipe (`stdin` or worker `stdout`).
# - Returns Optional[dict[str, Any]]: parsed JSON object, or `None` for blank/non-dict/malformed lines.
def _decode_jsonrpc_frame(raw_line: bytes) -> Optional[dict[str, Any]]:
    """Best-effort decode of a single UTF-8 JSON-RPC line into a dictionary."""
    stripped = raw_line.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


# Signature breakdown:
# - msg: str diagnostic line written strictly to `stderr` so `stdout` stays pure JSON-RPC.
def _log_stderr(msg: str) -> None:
    """Write supervisor diagnostics to `stderr` without corrupting the MCP `stdio` frame stream."""
    try:
        sys.stderr.write(f"[nexus-mcp-supervisor] {msg}\n")
        sys.stderr.flush()
    except OSError:
        pass


class _WorkerHandle:
    """Encapsulates one child MCP worker subprocess, its source fingerprint, and reader thread state."""

    # Signature breakdown:
    # - proc: subprocess.Popen[bytes] launched with piped binary `stdin`/`stdout` (inheriting parent `stderr`).
    # - fingerprint: tuple[int, int, int] source snapshot captured immediately before launching this worker.
    def __init__(self, proc: subprocess.Popen[bytes], fingerprint: tuple[int, int, int]) -> None:
        self.proc = proc
        self.fingerprint = fingerprint
        # Serializes writes to `proc.stdin` across host forwarding and supervisor probe calls.
        self.write_lock = threading.Lock()
        # Set to True when the supervisor intentionally replaces or stops this worker (suppresses crash errors).
        self.retired = False
        # Event + slot used to capture the synthetic `__nexus_supervisor_init__` reply on candidate startup.
        self.init_event = threading.Event()
        self.init_response: Optional[dict[str, Any]] = None
        self.reader_thread: Optional[threading.Thread] = None

    def is_alive(self) -> bool:
        """Return True while the child process has not yet terminated."""
        return self.proc.poll() is None

    def send_raw(self, raw_bytes: bytes) -> bool:
        """Write raw UTF-8 frame bytes to the worker's `stdin`; returns False if the pipe is closed."""
        if self.proc.stdin is None:
            return False
        with self.write_lock:
            try:
                self.proc.stdin.write(raw_bytes)
                self.proc.stdin.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                return False

    def send_json(self, payload: dict[str, Any]) -> bool:
        """Encode and send a JSON-RPC dict to the worker's `stdin`."""
        return self.send_raw(_encode_jsonrpc_frame(payload))

    def shutdown(self, wait_timeout_s: float = 2.0) -> None:
        """Mark retired, close `stdin`, terminate gracefully, and force-kill if still running."""
        self.retired = True
        with self.write_lock:
            if self.proc.stdin is not None:
                try:
                    self.proc.stdin.close()
                except OSError:
                    pass
        if self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=wait_timeout_s)
            except subprocess.TimeoutExpired:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=1.0)
                except OSError:
                    pass
            except OSError:
                pass
        if self.proc.stdout is not None:
            try:
                self.proc.stdout.close()
            except OSError:
                pass


class StdioHotReloadSupervisor:
    """Transparent `stdio` JSON-RPC proxy that hot-reloads a child MCP worker safely between requests."""

    # Signature breakdown:
    # - worker_cmd: Optional[Sequence[str]] command launched per worker generation; defaults to
    #   `[sys.executable, "-m", "nexus.mcp.server", "--transport", "stdio", "--worker"]`.
    # - watch_root: Optional[Path] folder monitored for source changes (defaults to `src/nexus/`).
    # - stdin_stream / stdout_stream: Optional[BinaryIO] streams for deterministic pipe testing.
    # - handshake_timeout_s: float max seconds a candidate worker gets to answer synthetic `initialize`.
    # - poll_interval_s: float idle watcher polling cadence (`<= 0` disables background polling thread).
    def __init__(
        self,
        worker_cmd: Optional[Sequence[str]] = None,
        watch_root: Optional[Path] = None,
        stdin_stream: Optional[BinaryIO] = None,
        stdout_stream: Optional[BinaryIO] = None,
        handshake_timeout_s: float = 30.0,
        poll_interval_s: float = 2.0,
    ) -> None:
        self.worker_cmd: list[str] = (
            list(worker_cmd)
            if worker_cmd is not None
            else [sys.executable, "-m", "nexus.mcp.server", "--transport", "stdio", "--worker"]
        )
        self.watch_root: Path = Path(watch_root) if watch_root is not None else DEFAULT_WATCH_ROOT
        # Use underlying binary buffers so UTF-8 decoding/encoding never depends on Windows cp1252 defaults.
        self.stdin_stream: BinaryIO = stdin_stream if stdin_stream is not None else sys.stdin.buffer
        self.stdout_stream: BinaryIO = stdout_stream if stdout_stream is not None else sys.stdout.buffer
        self.handshake_timeout_s: float = max(0.5, float(handshake_timeout_s))
        self.poll_interval_s: float = float(poll_interval_s)

        # Locks enforce ordering: `swap_lock` serializes reloads; `state_lock` protects request tracking;
        # `host_write_lock` ensures complete JSON-RPC lines never interleave on host `stdout`.
        self._swap_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._host_write_lock = threading.Lock()
        self._stop_event = threading.Event()

        self._active_worker: Optional[_WorkerHandle] = None
        self._saved_init_params: dict[str, Any] = {}
        self._initial_init_id: Any = None
        self._handshake_completed: bool = False
        self._sent_initialized_notification: bool = False
        self._in_flight_ids: set[Any] = set()
        # Remember the most recent broken source snapshot so we do not loop-spawn failing workers on every call.
        self._last_failed_fingerprint: Optional[tuple[int, int, int]] = None

    # Signature breakdown:
    # - raw_bytes: complete JSON-RPC line terminated with `\n`.
    # - Returns bool: True if flushed to host `stdout`, False if host pipe closed.
    def _write_host_raw(self, raw_bytes: bytes) -> bool:
        """Atomically write one frame line to the IDE host `stdout` stream."""
        with self._host_write_lock:
            try:
                self.stdout_stream.write(raw_bytes)
                self.stdout_stream.flush()
                return True
            except (BrokenPipeError, OSError, ValueError):
                return False

    def _write_host_json(self, payload: dict[str, Any]) -> bool:
        """Encode and atomically write one JSON-RPC dict to the IDE host `stdout` stream."""
        return self._write_host_raw(_encode_jsonrpc_frame(payload))

    # Signature breakdown:
    # - fingerprint: tuple[int, int, int] source snapshot recorded prior to process start.
    # - Returns _WorkerHandle: started worker with its background `stdout` reader thread running.
    def _spawn_worker(self, fingerprint: tuple[int, int, int]) -> _WorkerHandle:
        """Spawn a child MCP worker process inheriting `stderr` and attach its stdout pump thread."""
        worker_env = dict(os.environ)
        worker_env["NEXUS_STDIO_MCP"] = "1"
        worker_env["NEXUS_MCP_WORKER"] = "1"
        worker_env.setdefault("NEXUS_NONINTERACTIVE_AUTH", "1")
        worker_env.setdefault("PYTHONUNBUFFERED", "1")

        # Keep `bufsize=0` so binary pipe reads deliver complete JSON lines immediately with zero libc buffering lag.
        proc = subprocess.Popen(
            self.worker_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            env=worker_env,
            bufsize=0,
        )
        handle = _WorkerHandle(proc=proc, fingerprint=fingerprint)
        reader = threading.Thread(
            target=self._pump_worker_stdout,
            args=(handle,),
            name=f"nexus-mcp-worker-reader-{proc.pid}",
            daemon=True,
        )
        handle.reader_thread = reader
        reader.start()
        return handle

    # Signature breakdown:
    # - handle: _WorkerHandle whose `stdout` pipe is drained line by line until EOF.
    def _pump_worker_stdout(self, handle: _WorkerHandle) -> None:
        """Forward child worker JSON-RPC lines to host `stdout`, intercepting supervisor probe responses."""
        stdout = handle.proc.stdout
        if stdout is None:
            return
        try:
            for raw_line in iter(stdout.readline, b""):
                msg = _decode_jsonrpc_frame(raw_line)
                if msg is None:
                    # Drop unparseable noise rather than corrupting the host's JSON-RPC stream.
                    if raw_line.strip():
                        _log_stderr(f"Dropped non-JSON stdout line from worker pid={handle.proc.pid}")
                    continue

                msg_id = msg.get("id")
                has_outcome = "result" in msg or "error" in msg

                # Intercept synthetic candidate handshake response before it can ever reach host `stdout`.
                if msg_id == _CANDIDATE_INIT_ID and has_outcome:
                    handle.init_response = msg
                    handle.init_event.set()
                    continue

                # Ignore stray trailing output emitted by an already-retired worker generation.
                if handle.retired:
                    continue

                # Track completion of the host's initial `initialize` handshake and advertise `listChanged: true`.
                mark_handshake_done = False
                with self._state_lock:
                    if (
                        not self._handshake_completed
                        and self._initial_init_id is not None
                        and msg_id == self._initial_init_id
                        and has_outcome
                    ):
                        if isinstance(msg.get("result"), dict):
                            caps = msg["result"].setdefault("capabilities", {})
                            if isinstance(caps, dict):
                                # FastMCP defaults both flags to False; flip them so hosts honor reload notifications.
                                tools_cap = caps.get("tools")
                                if not isinstance(tools_cap, dict):
                                    tools_cap = {}
                                    caps["tools"] = tools_cap
                                tools_cap["listChanged"] = True

                                res_cap = caps.get("resources")
                                if not isinstance(res_cap, dict):
                                    res_cap = {}
                                    caps["resources"] = res_cap
                                res_cap["listChanged"] = True
                        mark_handshake_done = True

                # Write response to host before clearing in-flight tracking to avoid premature swap mid-delivery.
                self._write_host_json(msg)

                with self._state_lock:
                    if has_outcome and msg_id is not None:
                        self._in_flight_ids.discard(msg_id)
                    if mark_handshake_done:
                        self._handshake_completed = True
        except Exception as exc:
            if not handle.retired:
                _log_stderr(f"Worker reader error (pid={handle.proc.pid}): {type(exc).__name__}: {exc}")
        finally:
            # Wake any pending candidate handshake probe immediately if the candidate exited before replying.
            if not handle.init_event.is_set():
                handle.init_event.set()

            # Emit JSON-RPC errors for orphaned in-flight requests so the IDE never hangs on a crashed worker.
            orphaned_ids: list[Any] = []
            with self._state_lock:
                if handle is self._active_worker and not handle.retired and self._in_flight_ids:
                    orphaned_ids = list(self._in_flight_ids)
                    self._in_flight_ids.clear()
            if orphaned_ids:
                _log_stderr(
                    f"Active worker pid={handle.proc.pid} exited unexpectedly with "
                    f"{len(orphaned_ids)} in-flight request(s); emitting error responses."
                )
                for req_id in orphaned_ids:
                    self._write_host_json(
                        {
                            "jsonrpc": "2.0",
                            "id": req_id,
                            "error": {
                                "code": -32603,
                                "message": (
                                    "Nexus MCP worker exited unexpectedly; "
                                    "supervisor will respawn on next request."
                                ),
                            },
                        }
                    )

    # Signature breakdown:
    # - target_fp: tuple[int, int, int] source snapshot to boot the candidate worker against.
    # - Returns Optional[_WorkerHandle]: initialized ready-to-swap worker, or `None` if boot/handshake failed.
    def _boot_candidate_worker(self, target_fp: tuple[int, int, int]) -> Optional[_WorkerHandle]:
        """Spawn a candidate worker and validate it via a synthetic `initialize` handshake off-pipe."""
        try:
            candidate = self._spawn_worker(target_fp)
        except Exception as exc:
            _log_stderr(f"Reload aborted (failed to spawn candidate worker): {type(exc).__name__}: {exc}")
            return None

        init_req = {
            "jsonrpc": "2.0",
            "id": _CANDIDATE_INIT_ID,
            "method": "initialize",
            "params": self._saved_init_params,
        }
        if not candidate.send_json(init_req):
            _log_stderr("Reload aborted (candidate stdin closed before initialize).")
            candidate.shutdown()
            return None

        if not candidate.init_event.wait(timeout=self.handshake_timeout_s):
            _log_stderr(
                f"Reload aborted (candidate handshake timed out after {self.handshake_timeout_s:.1f}s)."
            )
            candidate.shutdown()
            return None

        resp = candidate.init_response
        if not isinstance(resp, dict) or "result" not in resp:
            err_detail = resp.get("error") if isinstance(resp, dict) else "worker exited during boot"
            _log_stderr(f"Reload aborted (keeping previous healthy worker): {err_detail}")
            candidate.shutdown()
            return None

        # Complete the MCP lifecycle handshake on the candidate before exposing it to live host requests.
        if not candidate.send_json({"jsonrpc": "2.0", "method": "notifications/initialized"}):
            _log_stderr("Reload aborted (candidate stdin closed on notifications/initialized).")
            candidate.shutdown()
            return None

        return candidate

    # Signature breakdown:
    # - debounce: bool when True (background watcher), sleeps briefly so multi-file edits coalesce into one reload.
    # - Returns bool: True if a new worker was swapped in successfully, False otherwise.
    def _maybe_reload_if_idle(self, debounce: bool = False) -> bool:
        """Reload the active worker transactionally if it died or watched source files changed while idle."""
        if not self._swap_lock.acquire(blocking=False):
            return False
        try:
            with self._state_lock:
                if not self._handshake_completed or self._in_flight_ids:
                    return False
                current_worker = self._active_worker

            current_fp = compute_source_fingerprint(self.watch_root)
            worker_dead = current_worker is None or not current_worker.is_alive()
            source_changed = current_worker is not None and current_fp != current_worker.fingerprint

            if not worker_dead and not source_changed:
                return False

            # Skip retrying the exact same broken snapshot while a healthy worker is still serving requests.
            if not worker_dead and current_fp == self._last_failed_fingerprint:
                return False

            target_fp = current_fp
            if debounce and not worker_dead:
                time.sleep(_RELOAD_DEBOUNCE_SECONDS)
                if self._stop_event.is_set():
                    return False
                with self._state_lock:
                    if not self._handshake_completed or self._in_flight_ids:
                        return False
                target_fp = compute_source_fingerprint(self.watch_root)
                if current_worker is not None and target_fp == current_worker.fingerprint:
                    return False
                if target_fp == self._last_failed_fingerprint:
                    return False

            candidate = self._boot_candidate_worker(target_fp)
            if candidate is None:
                self._last_failed_fingerprint = target_fp
                return False

            with self._state_lock:
                old_worker = self._active_worker
                self._active_worker = candidate
                self._last_failed_fingerprint = None

            if old_worker is not None:
                old_worker.shutdown()

            reason = "worker crash recovery" if worker_dead else "source change detected"
            _log_stderr(f"Swapped active worker -> pid={candidate.proc.pid} ({reason}).")

            # Notify the IDE host so lazy tool/resource schemas refresh without restarting the MCP session.
            self._write_host_json({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            self._write_host_json({"jsonrpc": "2.0", "method": "notifications/resources/list_changed"})
            return True
        finally:
            self._swap_lock.release()

    def _idle_watcher_loop(self) -> None:
        """Background daemon thread that triggers debounced hot-reloads while no requests are in flight."""
        while not self._stop_event.wait(timeout=self.poll_interval_s):
            try:
                self._maybe_reload_if_idle(debounce=True)
            except Exception as exc:
                _log_stderr(f"Idle watcher error: {type(exc).__name__}: {exc}")

    def run(self) -> int:
        """Run the `stdio` supervisor loop until host `stdin` closes or `KeyboardInterrupt` arrives."""
        initial_fp = compute_source_fingerprint(self.watch_root)
        try:
            self._active_worker = self._spawn_worker(initial_fp)
        except Exception as exc:
            _log_stderr(f"Failed to start initial MCP worker: {type(exc).__name__}: {exc}")
            return 1

        watcher_thread: Optional[threading.Thread] = None
        if self.poll_interval_s > 0:
            watcher_thread = threading.Thread(
                target=self._idle_watcher_loop,
                name="nexus-mcp-idle-watcher",
                daemon=True,
            )
            watcher_thread.start()

        try:
            for raw_line in iter(self.stdin_stream.readline, b""):
                msg = _decode_jsonrpc_frame(raw_line)
                if msg is None:
                    # Forward raw bytes only when non-empty and unparseable if needed; skip blank lines safely.
                    continue

                method = msg.get("method")
                has_id = "id" in msg and msg["id"] is not None
                is_request = isinstance(method, str) and has_id
                is_initialize = method == "initialize" and has_id
                is_initialized_notif = method == "notifications/initialized"

                if is_initialize:
                    params = msg.get("params")
                    with self._state_lock:
                        self._saved_init_params = dict(params) if isinstance(params, dict) else {}
                        self._initial_init_id = msg["id"]
                        self._handshake_completed = False
                elif is_initialized_notif:
                    with self._state_lock:
                        self._sent_initialized_notification = True
                else:
                    # Synchronous pre-dispatch check ensures stale/dead workers swap before the next tool call runs.
                    self._maybe_reload_if_idle(debounce=False)

                with self._state_lock:
                    worker = self._active_worker
                    if is_request:
                        self._in_flight_ids.add(msg["id"])

                if worker is None or not worker.send_json(msg):
                    # If the worker died between reload check and write, attempt one immediate crash respawn.
                    if not is_initialize and self._maybe_reload_if_idle(debounce=False):
                        with self._state_lock:
                            worker = self._active_worker
                        if worker is not None and worker.send_json(msg):
                            continue
                    if is_request:
                        with self._state_lock:
                            self._in_flight_ids.discard(msg["id"])
                        self._write_host_json(
                            {
                                "jsonrpc": "2.0",
                                "id": msg["id"],
                                "error": {
                                    "code": -32603,
                                    "message": "Nexus MCP worker unavailable.",
                                },
                            }
                        )
        except KeyboardInterrupt:
            pass
        finally:
            self._stop_event.set()
            if watcher_thread is not None:
                watcher_thread.join(timeout=1.0)
            with self._state_lock:
                worker_to_stop = self._active_worker
                self._active_worker = None
            if worker_to_stop is not None:
                worker_to_stop.shutdown()
        return 0


# Signature breakdown:
# - argv: Optional[Sequence[str]] CLI argument list (defaults to `sys.argv[1:]`).
# - Returns int: process exit code (`0` on clean host EOF).
def run_stdio_supervisor(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint running the zero-drop `stdio` hot-reload supervisor over `nexus.mcp.server --worker`."""
    parser = argparse.ArgumentParser(description="Zero-drop stdio hot-reload supervisor for Nexus FastMCP.")
    parser.add_argument(
        "--watch-root",
        default=str(DEFAULT_WATCH_ROOT),
        help="Directory monitored for .py/.js/.json changes (default: src/nexus).",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=2.0,
        help="Idle polling cadence in seconds (default: 2.0).",
    )
    parser.add_argument(
        "--handshake-timeout",
        type=float,
        default=30.0,
        help="Max seconds to wait for candidate worker initialize handshake (default: 30.0).",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    supervisor = StdioHotReloadSupervisor(
        watch_root=Path(args.watch_root),
        poll_interval_s=args.poll_interval,
        handshake_timeout_s=args.handshake_timeout,
    )
    return supervisor.run()


if __name__ == "__main__":
    raise SystemExit(run_stdio_supervisor())
