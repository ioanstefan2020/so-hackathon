"""One-command Pitwall demo runner and shared interactive live/fixture loop (task I5.3)."""

from __future__ import annotations

import json
import logging
import os
import pwd
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pitwall import impact
from pitwall.baseline import RobustBaseline
from pitwall.channels.ntfy import (
    DEFAULT_SERVER,
    NtfyChannel,
    default_push_config_path,
    subscribe_url,
)
from pitwall.channels.terminal import write_card
from pitwall.engine import Engine, EngineContext
from pitwall.fixer import (
    Action,
    ActionResult,
    apply as default_apply,
    plan as plan_fix,
    undo as default_undo,
)
from pitwall.model import Event, Finding, Sample
from pitwall.narrator import explain_why, narrate, narrate_action
from pitwall.reader import iter_records, read_file
from pitwall.verify import Verifier
from pitwall.web import StatusServer

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURE = ROOT / "tests" / "fixtures" / "samples" / "noisy-neighbor.jsonl"
DEFAULT_OBSERVER = ROOT / "bazel-bin" / "observer" / "observer"
DEFAULT_SCENARIO = ROOT / "tools" / "scenario.sh"

DEFAULT_AUTO_DELAY_S = 8.0
DEFAULT_FIXTURE_PACE_S = 0.03
DEFAULT_DURATION_S = 65
DEFAULT_NOISE_AT_S = 20
DEFAULT_INTERVAL_MS = 500
MAX_FIXTURE_INTERACTIVE_WAIT_S = 30.0

logger = logging.getLogger("pitwall.demo")


class _FakeClock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@dataclass(frozen=True)
class DemoConfig:
    """Configuration for `pitwall demo` and `tools/demo.sh`."""

    fixtures: bool = False
    fixture_path: Path = DEFAULT_FIXTURE
    auto: bool = False
    auto_delay_s: float = DEFAULT_AUTO_DELAY_S
    pace_s: float = DEFAULT_FIXTURE_PACE_S
    web_port: int | None = 8080
    push_topic: str | None = None
    ntfy_server: str = DEFAULT_SERVER
    audience: str = "trader"
    duration_s: int = DEFAULT_DURATION_S
    noise_at_s: int = DEFAULT_NOISE_AT_S
    noise_threads: int = 1
    interval_ms: int = DEFAULT_INTERVAL_MS
    cpu: int | None = None
    ipc: str = "net"
    observer_bin: Path = DEFAULT_OBSERVER
    scenario_script: Path = DEFAULT_SCENARIO
    json_output: bool = False


@dataclass
class DemoResult:
    """Collected artifacts and final verdict from a demo run."""

    findings: list[Finding] = field(default_factory=list)
    actions: list[ActionResult] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    verdict: str = ""
    interrupted: bool = False


class DemoCleanup:
    """Idempotent teardown: terminates child processes and undoes applied fixes in LIFO order."""

    def __init__(self, *, undo_fn: Callable[[str], ActionResult] = default_undo) -> None:
        self._undo_fn = undo_fn
        self._lock = threading.Lock()
        self._procs: list[tuple[subprocess.Popen[Any], bool]] = []
        self._undo_tokens: list[str] = []
        self._cleaned = False

    def register_process(self, proc: subprocess.Popen[Any], *, process_group: bool = False) -> None:
        with self._lock:
            self._procs.append((proc, process_group))

    def register_undo_token(self, token: str) -> None:
        if not token:
            return
        with self._lock:
            if token not in self._undo_tokens:
                self._undo_tokens.append(token)

    def unregister_undo_token(self, token: str) -> None:
        with self._lock:
            self._undo_tokens = [t for t in self._undo_tokens if t != token]

    def cleanup(self) -> list[ActionResult]:
        with self._lock:
            if self._cleaned:
                return []
            self._cleaned = True
            procs = list(reversed(self._procs))
            tokens = list(reversed(self._undo_tokens))

        for proc, is_pg in procs:
            self._stop_process(proc, process_group=is_pg)

        undone: list[ActionResult] = []
        for token in tokens:
            try:
                undone.append(self._undo_fn(token))
            except Exception as exc:  # noqa: BLE001 - best-effort cleanup
                logger.warning("cleanup undo %s failed: %s", token, exc)
        return undone

    @staticmethod
    def _stop_process(proc: subprocess.Popen[Any], *, process_group: bool) -> None:
        if proc.poll() is None:
            try:
                if process_group:
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    if process_group:
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass


def format_timeline(cfg: DemoConfig) -> str:
    """Return the human-readable demo timeline for `--dry-run`."""
    web_str = f"http://127.0.0.1:{cfg.web_port}" if cfg.web_port is not None else "disabled"
    push_str = cfg.push_topic or "saved topic (or offline fallback)"
    apply_str = (
        f"--auto: apply automatically after {cfg.auto_delay_s:g} s"
        if cfg.auto
        else "wait for Fix it tap on page or phone"
    )
    return "\n".join(
        [
            "Pitwall Demo Timeline (--dry-run)",
            "  0. Build observer, feed producers, market-data consumers, and syscall-gen",
            f"  1. Start scenario.sh noisy-neighbor --noise-at {cfg.noise_at_s} --ipc {cfg.ipc} "
            f"+ observer (-i {cfg.interval_ms} ms) + pitwall watch (web={web_str}, push={push_str})",
            f"  2. [00s..{cfg.noise_at_s:02d}s] Calm phase: baseline learns normal behavior; page says All clear",
            f"  3. [{cfg.noise_at_s:02d}s] backup-job starts on consumer CPU -> finding -> "
            'page & phone show "Your price feed is ... behind" with Fix it',
            f"  4. Action: {apply_str} -> pin_cpu to idle core -> verify 10s before vs 10s after -> "
            '"Fixed. Latency is back to normal"',
            "  5. Ctrl-C at any time: stop all child processes and undo every applied fix",
        ]
    )


def resolve_saved_push_topic() -> str | None:
    """Find an existing setup-push topic, checking SUDO_USER's home when run via sudo."""
    candidates = [default_push_config_path()]
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and "PITWALL_PUSH_CONFIG" not in os.environ:
        try:
            pw = pwd.getpwnam(sudo_user)
            candidates.append(Path(pw.pw_dir) / ".config" / "pitwall" / "push.json")
        except KeyError:
            pass
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        topic = data.get("topic") if isinstance(data, dict) else None
        if isinstance(topic, str) and len(topic) >= 20:
            return topic
    return None


def _fixture_apply(action: Action, dry_run: bool = False) -> ActionResult:
    """Validate guardrails without touching /proc or journal (returns applied for Verifier)."""
    del dry_run
    if action.action == "advice_only":
        return ActionResult(
            finding_id=action.finding_id,
            action=action.action,
            status="refused",
            dry_run=False,
            detail="advice_only: nothing to apply",
        )
    if action.target_pid <= 1 or action.target_pid not in action.allowed_pids:
        return ActionResult(
            finding_id=action.finding_id,
            action=action.action,
            status="refused",
            dry_run=False,
            detail=f"refused: target pid {action.target_pid} outside scope",
        )
    cpu = action.params.get("cpu")
    detail = (
        f"dry-run: pid {action.target_pid} -> CPU {cpu}"
        if action.action == "pin_cpu" and cpu is not None
        else f"dry-run: {action.action} on pid {action.target_pid}"
    )
    return ActionResult(
        finding_id=action.finding_id,
        action=action.action,
        status="applied",
        undo_token=f"{action.action}:{action.target_pid}:fixture",
        dry_run=False,
        detail=detail,
    )


def _fixture_undo(token: str) -> ActionResult:
    parts = token.split(":", 2)
    action = parts[0] if parts else "pin_cpu"
    return ActionResult(
        finding_id="fixture",
        action=action,
        status="undone",
        undo_token=token,
        dry_run=False,
        detail=f"dry-run: restored {token}",
    )


def record_web_sample(web: StatusServer | None, rec: Sample | Event) -> None:
    """Push latest sample latency into StatusStore for the projector sparkline."""
    if web is None or not isinstance(rec, Sample):
        return
    if rec.msg is not None and isinstance(rec.msg.get("p99_us"), (int, float)):
        web.store.record_latency(
            rec.ts_ms, float(rec.msg["p99_us"]) / 1000.0, metric_label="msg p99"
        )
    elif rec.runnable_delay_ms is not None:
        web.store.record_latency(
            rec.ts_ms, float(rec.runnable_delay_ms), metric_label="CPU wait"
        )


class LiveSession:
    """Thread-safe coordinator between Engine, StatusServer, NtfyChannel, and Fixer/Verifier."""

    def __init__(
        self,
        engine: Engine,
        *,
        audience: str = "ops",
        push: NtfyChannel | None = None,
        web: StatusServer | None = None,
        apply_fn: Callable[..., ActionResult] = default_apply,
        undo_fn: Callable[[str], ActionResult] = default_undo,
        cleanup: DemoCleanup | None = None,
        auto_delay_s: float | None = None,
        mark_dry_run: bool = False,
        quiet: bool = False,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.engine = engine
        self.audience = audience
        self.push = push
        self.web = web
        self.apply_fn = apply_fn
        self.undo_fn = undo_fn
        self.cleanup = cleanup
        self.auto_delay_s = auto_delay_s
        self.mark_dry_run = mark_dry_run
        self.quiet = quiet
        self.stop_event = stop_event or threading.Event()

        self._lock = threading.Lock()
        self.findings: list[Finding] = []
        self.actions: list[ActionResult] = []
        self.messages: list[dict[str, Any]] = []
        self._findings_by_id: dict[str, Finding] = {}
        self._handled_ids: set[str] = set()
        self._snoozed_keys: set[tuple[str, int]] = set()
        self._applied_tokens: dict[str, str] = {}
        self._pending_auto: tuple[str, float] | None = None
        self._reply_thread: threading.Thread | None = None
        self.applied_event = threading.Event()
        self.verified_event = threading.Event()

    def start(self) -> None:
        if self.web is not None:
            self.web.on_action = self.handle_action
            self.web.start()
        if self.push is not None:
            self._reply_thread = threading.Thread(target=self._listen_ntfy_loop, daemon=True)
            self._reply_thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.web is not None:
            self.web.stop()
        if self._reply_thread is not None:
            self._reply_thread.join(timeout=1.5)
            self._reply_thread = None

    def _listen_ntfy_loop(self) -> None:
        assert self.push is not None
        while not self.stop_event.is_set():
            for action, finding_id in self.push.listen_replies(stop_event=self.stop_event):
                if self.stop_event.is_set():
                    break
                self.handle_action(action, finding_id)
            if not self.stop_event.is_set():
                self.stop_event.wait(0.5)

    def _emit_msg_locked(self, msg: dict[str, Any], *, why: str = "") -> None:
        self.messages.append(msg)
        if not self.quiet:
            write_card(msg)
        if self.web is not None:
            self.web.store.set_message(msg, why=why)
        if self.push is not None:
            self.push.send(msg)

    def _apply_locked(self, finding_id: str) -> ActionResult | None:
        finding = self._findings_by_id.get(finding_id)
        if finding is None or finding_id in self._handled_ids:
            return None
        self._handled_ids.add(finding_id)
        if self._pending_auto is not None and self._pending_auto[0] == finding_id:
            self._pending_auto = None
        if self.web is not None:
            self.web.store.set_fixing()

        res = self.engine.apply_fix(
            finding,
            dry_run=False,
            apply_fn=self.apply_fn,
            undo_fn=self.undo_fn,
        )
        recorded = replace(res, dry_run=True) if self.mark_dry_run else res
        self.actions.append(recorded)
        if res.status == "applied" and res.undo_token:
            self._applied_tokens[finding_id] = res.undo_token
            if self.cleanup is not None:
                self.cleanup.register_undo_token(res.undo_token)
            self.applied_event.set()
            if not self.quiet:
                print(f"Applying fix: {res.detail}", flush=True)
        else:
            msg = narrate_action(recorded.to_dict(), audience=self.audience)
            self._emit_msg_locked(msg, why=explain_why(finding))
        return recorded

    def _drain_verified_locked(self) -> None:
        pairs = self.engine.pop_verified()
        for res, msg in pairs:
            recorded = replace(res, dry_run=True) if self.mark_dry_run else res
            replaced = False
            for idx in range(len(self.actions) - 1, -1, -1):
                if self.actions[idx].finding_id == recorded.finding_id and not self.actions[idx].verdict:
                    self.actions[idx] = recorded
                    replaced = True
                    break
            if not replaced:
                self.actions.append(recorded)
            if res.status == "undone" and self.cleanup is not None and res.undo_token:
                self.cleanup.unregister_undo_token(res.undo_token)
            self._emit_msg_locked(msg)
            self.verified_event.set()

    def process_record(self, rec: Sample | Event) -> list[Finding]:
        with self._lock:
            record_web_sample(self.web, rec)
            emitted = self.engine.process(rec)
            kept: list[Finding] = []
            for f in emitted:
                if (f.kind, f.pid) in self._snoozed_keys:
                    continue
                kept.append(f)
                self.findings.append(f)
                self._findings_by_id[f.id] = f
                msg = narrate(f, audience=self.audience)
                self._emit_msg_locked(msg, why=explain_why(f))
                if (
                    self.auto_delay_s is not None
                    and f.fix.action != "advice_only"
                    and f.confidence >= 0.7
                    and self._pending_auto is None
                    and f.id not in self._handled_ids
                ):
                    if self.auto_delay_s <= 0:
                        self._apply_locked(f.id)
                    else:
                        self._pending_auto = (f.id, time.monotonic() + self.auto_delay_s)
            self._drain_verified_locked()
            return kept

    def maybe_auto_apply(self) -> None:
        with self._lock:
            if self._pending_auto is not None:
                fid, due = self._pending_auto
                if time.monotonic() >= due:
                    self._apply_locked(fid)
            self.engine.tick_verifications()
            self._drain_verified_locked()

    def handle_action(self, action: str, finding_id: str) -> None:
        with self._lock:
            if action == "apply":
                self._apply_locked(finding_id)
                return
            if action == "why":
                finding = self._findings_by_id.get(finding_id)
                if finding is not None and self.web is not None:
                    self.web.store.set_why(explain_why(finding))
                return
            if action == "snooze":
                self._handled_ids.add(finding_id)
                if self._pending_auto is not None and self._pending_auto[0] == finding_id:
                    self._pending_auto = None
                finding = self._findings_by_id.get(finding_id)
                if finding is not None:
                    self._snoozed_keys.add((finding.kind, finding.pid))
                if self.web is not None:
                    self.web.store.clear()
                return
            if action == "undo":
                token = self._applied_tokens.pop(finding_id, None)
                if token is None and self._applied_tokens:
                    last_fid = next(reversed(self._applied_tokens))
                    token = self._applied_tokens.pop(last_fid)
                if token is None:
                    return
                res = self.undo_fn(token)
                recorded = replace(res, dry_run=True) if self.mark_dry_run else res
                self.actions.append(recorded)
                if self.cleanup is not None:
                    self.cleanup.unregister_undo_token(token)
                msg = narrate_action(recorded.to_dict(), audience=self.audience)
                self._emit_msg_locked(msg)

    def last_verdict(self) -> str:
        with self._lock:
            for act in reversed(self.actions):
                if act.verdict:
                    return act.verdict
            return ""


def _install_signal_handlers(stop_event: threading.Event) -> Callable[[], None]:
    if threading.current_thread() is not threading.main_thread():
        return lambda: None

    prev_int = signal.getsignal(signal.SIGINT)
    prev_term = signal.getsignal(signal.SIGTERM)

    def _on_sig(signum: int, frame: Any) -> None:
        del signum, frame
        stop_event.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    def _restore() -> None:
        signal.signal(signal.SIGINT, prev_int)
        signal.signal(signal.SIGTERM, prev_term)

    return _restore


def _make_demo_engine(
    clock: Callable[[], float],
    audience: str,
    *,
    undo_fn: Callable[[str], ActionResult] = default_undo,
) -> Engine:
    cfg = impact.load_config()
    return Engine(
        baseline=RobustBaseline(),
        impact_fn=impact.make_impact_fn(cfg),
        ctx=EngineContext(now=clock, cooldown_s=60.0),
        verifier=Verifier(before_s=2.0, after_s=10.0, undo_fn=undo_fn, now=clock),
        audience=audience,
    )


def _as_sudo_user_popen_kwargs() -> dict[str, Any]:
    uid = int(os.environ.get("SUDO_UID") or 0)
    if not uid or os.geteuid() != 0:
        return {}
    pw = pwd.getpwuid(uid)
    env = {
        "HOME": pw.pw_dir,
        "USER": pw.pw_name,
        "LOGNAME": pw.pw_name,
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
    }
    return {"user": uid, "group": pw.pw_gid, "extra_groups": [], "env": env}


def _renice_all_threads(pid: int, nice_val: int) -> None:
    task_dir = Path(f"/proc/{pid}/task")
    tids: list[int] = [pid]
    try:
        tids = [int(name) for name in os.listdir(task_dir) if name.isdigit()] or [pid]
    except OSError:
        pass
    for tid in tids:
        try:
            os.setpriority(os.PRIO_PROCESS, tid, nice_val)
        except OSError:
            pass


def _run_fixtures_demo(
    cfg: DemoConfig,
    session: LiveSession,
    clock: _FakeClock,
    stop_event: threading.Event,
) -> DemoResult:
    if not cfg.fixture_path.is_file():
        raise FileNotFoundError(f"fixture file not found: {cfg.fixture_path}")

    records = list(read_file(cfg.fixture_path))
    if not cfg.json_output:
        print(f"Replaying {cfg.fixture_path.name} (dry-run fixer)...", flush=True)

    auto_triggered = False
    noisy_samples_since_finding = 0
    fast_forward_calm = False
    sim_wall_s = 0.0

    for idx, rec in enumerate(records):
        if stop_event.is_set():
            break

        if fast_forward_calm and isinstance(rec, Sample):
            if rec.wait_culprits or (rec.runnable_delay_ms is not None and rec.runnable_delay_ms >= 5.0):
                continue
            fast_forward_calm = False

        if sim_wall_s == 0.0:
            sim_wall_s = rec.ts_ms / 1000.0
        elif isinstance(rec, Sample):
            sim_wall_s += max(0.1, rec.interval_ms / 1000.0)
        clock.t = sim_wall_s

        emitted = session.process_record(rec)
        if emitted and not cfg.json_output:
            print(f"Detected {emitted[0].kind}; awaiting fix...", flush=True)

        if session.findings and not session.applied_event.is_set():
            if isinstance(rec, Sample):
                noisy_samples_since_finding += 1
            if cfg.auto and not auto_triggered and noisy_samples_since_finding >= 4:
                auto_triggered = True
                fid = session.findings[0].id
                session.handle_action("apply", fid)
                fast_forward_calm = True
            elif not cfg.auto:
                # If fixture is about to enter post-fix calm phase, wait for user tap before continuing.
                next_is_calm = (
                    idx + 1 < len(records)
                    and isinstance(records[idx + 1], Sample)
                    and not records[idx + 1].wait_culprits
                    and (records[idx + 1].runnable_delay_ms or 0.0) < 5.0
                )
                if next_is_calm:
                    deadline = time.monotonic() + MAX_FIXTURE_INTERACTIVE_WAIT_S
                    while not stop_event.is_set() and not session.applied_event.is_set():
                        if time.monotonic() >= deadline:
                            break
                        stop_event.wait(0.05)
                    if session.applied_event.is_set():
                        fast_forward_calm = True

        if session.applied_event.is_set() and isinstance(rec, Sample) and rec.wait_culprits:
            fast_forward_calm = True

        if cfg.pace_s > 0:
            stop_event.wait(cfg.pace_s)

    session.maybe_auto_apply()
    return DemoResult(
        findings=list(session.findings),
        actions=list(session.actions),
        messages=list(session.messages),
        verdict=session.last_verdict(),
        interrupted=stop_event.is_set(),
    )


def _run_live_demo(
    cfg: DemoConfig,
    session: LiveSession,
    cleanup: DemoCleanup,
    stop_event: threading.Event,
) -> DemoResult:
    if os.geteuid() != 0:
        raise PermissionError(
            "live mode needs root for eBPF observer (run with: sudo tools/demo.sh, or use --fixtures)"
        )
    if not cfg.observer_bin.is_file():
        raise FileNotFoundError(f"observer binary not found: {cfg.observer_bin} (run: bazel build //observer)")
    if not cfg.scenario_script.is_file():
        raise FileNotFoundError(f"scenario script not found: {cfg.scenario_script}")

    sc_args = [
        str(cfg.scenario_script),
        "noisy-neighbor",
        "--duration",
        str(cfg.duration_s),
        "--noise-at",
        str(cfg.noise_at_s),
        "--ipc",
        cfg.ipc,
        "--threads",
        str(cfg.noise_threads),
    ]
    if cfg.cpu is not None:
        sc_args.extend(["--cpu", str(cfg.cpu)])

    sudo_kwargs = _as_sudo_user_popen_kwargs()
    if sudo_kwargs:
        sc_cmd = ["bash", "-lc", 'cd "$1" && shift && exec "$@"', "scenario", str(ROOT), *sc_args]
    else:
        sc_cmd = sc_args

    sc = subprocess.Popen(
        sc_cmd,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
        start_new_session=True,
        **sudo_kwargs,
    )
    cleanup.register_process(sc, process_group=True)

    assert sc.stdout is not None
    first_line = sc.stdout.readline()
    if not first_line:
        raise RuntimeError("scenario.sh exited without printing target PIDs")
    info = json.loads(first_line)
    consumer_pid = int(info["consumer"])
    producer_pid = int(info["producer"])
    cpu = int(info["cpu"])

    # Isolate consumer contention on kernel 7.0 EEVDF by moving producer to another core.
    if (os.cpu_count() or 1) > 1:
        other_cpu = 0 if cpu != 0 else 1
        try:
            os.sched_setaffinity(producer_pid, {other_cpu})
        except OSError:
            pass

    if not cfg.json_output:
        print(
            f"[00s] Watching md-{cfg.ipc}-consumer (pid {consumer_pid}) on CPU {cpu}; "
            f"backup-job starts in {cfg.noise_at_s}s...",
            flush=True,
        )

    def _watch_noise() -> None:
        assert sc.stdout is not None
        line2 = sc.stdout.readline()
        if not line2 or stop_event.is_set():
            return
        try:
            ev = json.loads(line2)
        except ValueError:
            return
        npid = ev.get("noise")
        if isinstance(npid, int) and npid > 0:
            _renice_all_threads(npid, -20)
            if not cfg.json_output:
                print(
                    f"[{cfg.noise_at_s:02d}s] {ev.get('comm', 'backup-job')} started "
                    f"(pid {npid}, nice -20) on CPU {cpu}",
                    flush=True,
                )

    noise_thread = threading.Thread(target=_watch_noise, daemon=True)
    noise_thread.start()

    obs_cmd = [str(cfg.observer_bin), "-i", str(cfg.interval_ms), "-d", str(cfg.duration_s)]
    if cfg.ipc in ("net", "unix"):
        obs_cmd.extend(["--msg-layout", cfg.ipc])
    obs_cmd.append(str(consumer_pid))

    obs = subprocess.Popen(
        obs_cmd,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    cleanup.register_process(obs)

    assert obs.stdout is not None
    post_verify_deadline: float | None = None
    for rec in iter_records(obs.stdout):
        if stop_event.is_set():
            break
        session.process_record(rec)
        session.maybe_auto_apply()
        if session.verified_event.is_set():
            if post_verify_deadline is None:
                post_verify_deadline = time.monotonic() + 5.0
            elif time.monotonic() >= post_verify_deadline:
                break

    session.maybe_auto_apply()
    return DemoResult(
        findings=list(session.findings),
        actions=list(session.actions),
        messages=list(session.messages),
        verdict=session.last_verdict(),
        interrupted=stop_event.is_set(),
    )


def run_demo(
    cfg: DemoConfig,
    *,
    on_web_ready: Callable[[str], None] | None = None,
) -> DemoResult:
    """Execute the full Pitwall demo (fixtures or live) with complete cleanup on exit."""
    stop_event = threading.Event()
    restore_signals = _install_signal_handlers(stop_event)

    undo_fn = _fixture_undo if cfg.fixtures else default_undo
    apply_fn = _fixture_apply if cfg.fixtures else default_apply
    cleanup = DemoCleanup(undo_fn=undo_fn)

    clock: Callable[[], float]
    fake_clock = _FakeClock(0.0)
    clock = fake_clock if cfg.fixtures else time.monotonic

    engine = _make_demo_engine(clock, cfg.audience, undo_fn=undo_fn)
    push_ch: NtfyChannel | None = None
    if cfg.push_topic:
        push_ch = NtfyChannel(cfg.push_topic, server=cfg.ntfy_server)
        if not cfg.json_output:
            print(f"Phone/watch push: {subscribe_url(cfg.push_topic, cfg.ntfy_server)}", flush=True)

    web_srv: StatusServer | None = None
    if cfg.web_port is not None:
        web_srv = StatusServer(port=cfg.web_port)

    auto_delay: float | None = None
    if cfg.auto:
        auto_delay = None if cfg.fixtures else cfg.auto_delay_s

    session = LiveSession(
        engine,
        audience=cfg.audience,
        push=push_ch,
        web=web_srv,
        apply_fn=apply_fn,
        undo_fn=undo_fn,
        cleanup=cleanup,
        auto_delay_s=auto_delay,
        mark_dry_run=cfg.fixtures,
        quiet=cfg.json_output,
        stop_event=stop_event,
    )

    try:
        session.start()
        if web_srv is not None:
            if on_web_ready is not None:
                on_web_ready(web_srv.url)
            if not cfg.json_output:
                print(f"Pitwall status page: {web_srv.url}/", flush=True)

        if cfg.fixtures:
            result = _run_fixtures_demo(cfg, session, fake_clock, stop_event)
        else:
            result = _run_live_demo(cfg, session, cleanup, stop_event)
    finally:
        session.stop()
        cleanup.cleanup()
        restore_signals()

    return result
