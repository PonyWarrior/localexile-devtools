"""Reusable context manager for LocalExile live robot runs.

Handles safe port allocation (avoiding Windows excluded ranges and busy ports),
user-client safety guards, client lock acquire/release, DB and extra file
backups with SHA-256 verification, temporary gm-commands staging, Extreme Trace
env wiring, and guaranteed cleanup on exit.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import time
from typing import Any, Callable, Sequence
import wave

ROBOT_DIR = Path(__file__).resolve().parent
REPO_ROOT = ROBOT_DIR.parent
_USER_CLIENT_ENV = os.environ.get("LOCALEXILE_CLIENT_ROOT", "").strip()
USER_CLIENT_PATH: Path | None = Path(_USER_CLIENT_ENV) if _USER_CLIENT_ENV else None
_SERVER_ROOT_ENV = os.environ.get("LOCALEXILE_SERVER_ROOT", "").strip()
DEFAULT_LOCK_PS1 = ROBOT_DIR / "client-lock.ps1"
DEFAULT_GM_SRC = (
    Path(_SERVER_ROOT_ENV) / "Mods" / "Binaries" / "gm-commands"
    if _SERVER_ROOT_ENV
    else REPO_ROOT.parent / "server" / "Mods" / "Binaries" / "gm-commands"
)
DEFAULT_DB_FILES = ("characters.db", "characters.db-wal", "characters.db-shm")

_EXCLUDED_RANGE_RE = re.compile(r"^\s*(\d+)\s+(\d+)(?:\s+\*)?\s*$")
_LOG_PATTERNS = {
    "CRIT": re.compile(r"\bCRIT\b"),
    "ERROR": re.compile(r"\bERROR\b"),
    "Unhandled": re.compile(r"Unhandled"),
    "VEH": re.compile(r"\bVEH\b"),
}

CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class BackupEntry:
    path: Path
    existed: bool
    sha256: str | None
    backup_path: Path | None


def sha256_file(path: Path) -> str:
    """Return uppercase hex SHA-256 digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _norm_path(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _is_user_client_path(path: Path, user_client_path: Path | None = None) -> bool:
    """Return True if path is the configured user client (LOCALEXILE_CLIENT_ROOT)."""
    target = user_client_path
    if target is None:
        raw = os.environ.get("LOCALEXILE_CLIENT_ROOT", "").strip()
        target = Path(raw) if raw else USER_CLIENT_PATH
    if target is None:
        return False
    user_norm = _norm_path(target)
    for candidate in (path, Path(os.path.realpath(path))):
        cand_norm = _norm_path(candidate)
        if cand_norm == user_norm or cand_norm.startswith(user_norm + os.sep):
            return True
    return False


def parse_excluded_port_ranges(output: str) -> list[tuple[int, int]]:
    """Parse `netsh interface ipv4 show excludedportrange protocol=tcp` output."""
    ranges: list[tuple[int, int]] = []
    for line in output.splitlines():
        match = _EXCLUDED_RANGE_RE.match(line)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            ranges.append((start, end) if start <= end else (end, start))
    return ranges


def get_excluded_port_ranges(
    runner: CommandRunner | None = None,
) -> list[tuple[int, int]]:
    """Query Windows TCP excluded port ranges via netsh."""
    run = runner or _default_runner
    proc = run(
        ["netsh", "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"]
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"netsh excludedportrange failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )
    return parse_excluded_port_ranges(proc.stdout)


def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    """Return True if binding a TCP socket to (host, port) succeeds."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _overlaps_any(start: int, end: int, ranges: Sequence[tuple[int, int]]) -> bool:
    return any(start <= hi and end >= lo for lo, hi in ranges)


def find_free_port_base(
    preferred: int = 25200,
    span: int = 20,
    step: int = 100,
    *,
    excluded_ranges: Sequence[tuple[int, int]] | None = None,
    port_check: Callable[[int], bool] | None = None,
    runner: CommandRunner | None = None,
    max_port: int = 65535,
) -> int:
    """Find the first port base where [base, base + span - 1] is neither excluded nor bound."""
    if preferred < 1 or span < 1 or step < 1:
        raise ValueError("preferred, span, and step must be positive integers")

    excluded = (
        list(excluded_ranges)
        if excluded_ranges is not None
        else get_excluded_port_ranges(runner=runner)
    )
    check = port_check or is_port_free

    base = preferred
    while base + span - 1 <= max_port:
        end = base + span - 1
        if not _overlaps_any(base, end, excluded) and all(
            check(port) for port in range(base, base + span)
        ):
            return base
        base += step

    raise RuntimeError(
        f"No free port range of span={span} found starting from {preferred} (step={step})"
    )


def scan_gateway_log(
    log_path: str | Path,
    ignore_patterns: Sequence[str | re.Pattern[str]] = (),
) -> dict[str, int]:
    """Count CRIT, ERROR, Unhandled, and VEH lines in a gateway log."""
    counts = {key: 0 for key in _LOG_PATTERNS}
    path = Path(log_path)
    if not path.exists():
        return counts

    ignores = [
        p if isinstance(p, re.Pattern) else re.compile(p) for p in ignore_patterns
    ]
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if any(rx.search(line) for rx in ignores):
                continue
            for key, rx in _LOG_PATTERNS.items():
                if rx.search(line):
                    counts[key] += 1
    return counts


class LiveSession:
    """Context manager wrapping a single LocalExile live robot session."""

    def __init__(
        self,
        worktree: str | Path,
        owner: str,
        client: str = "A",
        port_base: int | None = None,
        gm: bool = False,
        trace: bool = False,
        extra_backups: Sequence[str | Path] = (),
        dry_run: bool = False,
        *,
        run_dir: str | Path | None = None,
        backup_dir: str | Path | None = None,
        lock_ps1: str | Path = DEFAULT_LOCK_PS1,
        gm_src: str | Path | None = None,
        runner: CommandRunner | None = None,
        port_finder: Callable[[], int] | None = None,
    ) -> None:
        self.worktree = Path(worktree)
        self.owner = owner.strip()
        self.client = client.strip()
        self._requested_port_base = port_base
        self.port_base: int | None = port_base
        self.gm = gm
        self.trace = trace
        self.extra_backups = tuple(extra_backups)
        self.dry_run = dry_run
        self.run_dir = Path(run_dir) if run_dir is not None else self.worktree / "logs"
        self._explicit_backup_dir = Path(backup_dir) if backup_dir is not None else None
        self.backup_dir: Path | None = self._explicit_backup_dir
        self._temp_backup_dir: tempfile.TemporaryDirectory[str] | None = None
        self.lock_ps1 = Path(lock_ps1)
        self._gm_src_override = Path(gm_src) if gm_src is not None else None
        self._runner = runner or _default_runner
        self._port_finder = port_finder or (lambda: find_free_port_base(runner=self._runner))

        self.live_ps1 = self.worktree / "scripts" / "dev" / "live.ps1"
        self.data_dir = self.worktree / "data"
        self.gm_dst = self.worktree / "Mods" / "Binaries" / "gm-commands"
        self.gateway_log = self.worktree / "logs" / "live-gateway.log"
        self.trace_out = self.run_dir / "lece_trace.ndjson"

        self.lock_taken = False
        self.gm_staged = False
        self._gm_preexisted = False
        self.gm_absent: bool | None = None
        self.sha_match: bool | None = None
        self.verify_results: dict[str, bool] = {}
        self.backup_manifest: list[BackupEntry] = []
        self.cleanup_errors: list[str] = []
        self.actions: list[str] = []
        self._saved_env: dict[str, str | None] = {}
        self._entered = False

    def _validate(self) -> None:
        if not self.owner:
            raise ValueError("owner must be non-empty")
        if self.owner.lower().startswith("user-"):
            raise ValueError(f"Refusing user-* owner {self.owner!r}; agents never take the user client")
        if not self.client or self.client.lower() == "user":
            raise ValueError(f"Refusing client {self.client!r}; agents never use the user client")
        if _is_user_client_path(self.worktree):
            raise ValueError(f"Refusing user client path: {self.worktree}")
        if not self.worktree.exists() or not self.worktree.is_dir():
            raise FileNotFoundError(f"Worktree does not exist or is not a directory: {self.worktree}")
        client_junction = self.worktree / "Client"
        if client_junction.exists() and _is_user_client_path(client_junction):
            raise ValueError(f"Refusing worktree whose Client resolves to user client: {client_junction}")

    def _resolve_gm_src(self) -> Path:
        if self._gm_src_override is not None:
            return self._gm_src_override
        robot_gm = ROBOT_DIR / "gm-commands"
        if robot_gm.exists():
            return robot_gm
        return DEFAULT_GM_SRC

    def _resolve_backup_path(self, item: str | Path) -> Path:
        path = Path(item)
        if path.is_absolute():
            return path
        if path.parent != Path("."):
            return self.worktree / path
        # Bare filename: prefer data/<name>, then Client/<name>, else worktree/<name>.
        for base in (self.data_dir, self.worktree / "Client", self.worktree):
            candidate = base / path.name
            if candidate.exists():
                return candidate
        return self.data_dir / path.name

    def _backup_targets(self) -> list[Path]:
        targets = [self.data_dir / name for name in DEFAULT_DB_FILES]
        seen = {_norm_path(p) for p in targets}
        for item in self.extra_backups:
            resolved = self._resolve_backup_path(item)
            key = _norm_path(resolved)
            if key not in seen:
                targets.append(resolved)
                seen.add(key)
        for target in targets:
            if _is_user_client_path(target):
                raise ValueError(f"Refusing to back up user client file: {target}")
        return targets

    def _ps_cmd(self, script: Path, *args: str) -> list[str]:
        return [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *args,
        ]

    def _set_env(self, updates: dict[str, str]) -> None:
        for key, value in updates.items():
            if key not in self._saved_env:
                self._saved_env[key] = os.environ.get(key)
            os.environ[key] = value

    def _restore_env(self) -> None:
        for key, old_value in self._saved_env.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value
        self._saved_env.clear()

    def _take_lock(self) -> None:
        cmd = self._ps_cmd(
            self.lock_ps1,
            "take",
            "-Owner",
            self.owner,
            "-Checkout",
            str(self.worktree),
        )
        self.actions.append(f"lock_take:{self.owner}")
        if self.dry_run:
            return
        proc = self._runner(cmd)
        if proc.returncode != 0:
            raise RuntimeError(
                f"client-lock take failed (rc={proc.returncode}): "
                f"{proc.stdout.strip()} {proc.stderr.strip()}".strip()
            )
        self.lock_taken = True

    def _release_lock(self) -> None:
        if self.dry_run or not self.lock_taken:
            return
        cmd = self._ps_cmd(self.lock_ps1, "release", "-Owner", self.owner)
        self.actions.append(f"lock_release:{self.owner}")
        proc = self._runner(cmd)
        self.lock_taken = False
        if proc.returncode != 0:
            raise RuntimeError(
                f"client-lock release failed (rc={proc.returncode}): "
                f"{proc.stdout.strip()} {proc.stderr.strip()}".strip()
            )

    def _stop_server(self) -> None:
        if self.port_base is None:
            return
        self.actions.append(f"server_stop:{self.port_base}")
        if self.dry_run:
            return
        if not self.live_ps1.exists():
            return
        cmd = self._ps_cmd(self.live_ps1, "-Stop", "-PortBase", str(self.port_base))
        proc = self._runner(cmd)
        if proc.returncode != 0:
            raise RuntimeError(
                f"live.ps1 -Stop failed (rc={proc.returncode}): "
                f"{proc.stdout.strip()} {proc.stderr.strip()}".strip()
            )

    def _create_backups(self) -> None:
        targets = self._backup_targets()
        self.actions.append(f"backup:{len(targets)}")
        if self.dry_run:
            self.backup_manifest = [
                BackupEntry(
                    path=p,
                    existed=p.exists(),
                    sha256=sha256_file(p) if p.is_file() else None,
                    backup_path=None,
                )
                for p in targets
            ]
            return

        if self.backup_dir is None:
            self._temp_backup_dir = tempfile.TemporaryDirectory(prefix="le_live_backup_")
            self.backup_dir = Path(self._temp_backup_dir.name)
        else:
            self.backup_dir.mkdir(parents=True, exist_ok=True)

        manifest: list[BackupEntry] = []
        for idx, target in enumerate(targets):
            if target.exists():
                backup_path = self.backup_dir / f"{idx:02d}_{target.name}"
                shutil.copy2(target, backup_path)
                digest = sha256_file(backup_path)
                manifest.append(
                    BackupEntry(
                        path=target,
                        existed=True,
                        sha256=digest,
                        backup_path=backup_path,
                    )
                )
            else:
                manifest.append(
                    BackupEntry(
                        path=target,
                        existed=False,
                        sha256=None,
                        backup_path=None,
                    )
                )
        self.backup_manifest = manifest

    def _restore_backups(self) -> None:
        if self.dry_run:
            self.sha_match = True
            return
        all_ok = True
        results: dict[str, bool] = {}
        for entry in self.backup_manifest:
            key = str(entry.path)
            try:
                if entry.existed:
                    assert entry.backup_path is not None
                    entry.path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(entry.backup_path, entry.path)
                    ok = entry.path.exists() and sha256_file(entry.path) == entry.sha256
                else:
                    if entry.path.exists():
                        entry.path.unlink()
                    ok = not entry.path.exists()
            except OSError as exc:
                self.cleanup_errors.append(f"restore {key}: {exc}")
                ok = False
            results[key] = ok
            if not ok:
                all_ok = False
        self.verify_results = results
        self.sha_match = all_ok
        if all_ok and self._temp_backup_dir is not None:
            self._temp_backup_dir.cleanup()
            self._temp_backup_dir = None

    def _stage_gm(self) -> None:
        if not self.gm:
            return
        self._gm_preexisted = self.gm_dst.exists()
        self.actions.append(f"gm_stage:{self.gm_dst}")
        if self.dry_run:
            return
        if self._gm_preexisted:
            return
        src = self._resolve_gm_src()
        if not src.exists():
            raise FileNotFoundError(f"gm-commands source not found: {src}")
        self.gm_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, self.gm_dst)
        self.gm_staged = True

    def _remove_gm(self) -> None:
        if not self.gm:
            return
        self.actions.append(f"gm_remove:{self.gm_dst}")
        if self.dry_run:
            self.gm_absent = not self.gm_dst.exists()
            return
        if self.gm_staged and self.gm_dst.exists():
            shutil.rmtree(self.gm_dst)
            self.gm_staged = False
        self.gm_absent = not self.gm_dst.exists()
        if not self.gm_absent and not self._gm_preexisted:
            self.cleanup_errors.append(f"gm-commands still present: {self.gm_dst}")

    def _cleanup(self) -> None:
        for step_name, fn in (
            ("stop_server", self._stop_server),
            ("remove_gm", self._remove_gm),
            ("restore_backups", self._restore_backups),
            ("restore_env", self._restore_env),
            ("release_lock", self._release_lock),
        ):
            try:
                fn()
            except Exception as exc:  # pragma: no cover - defensive cleanup guard
                self.cleanup_errors.append(f"{step_name}: {exc}")

    def __enter__(self) -> "LiveSession":
        self._validate()
        self.port_base = (
            self._requested_port_base
            if self._requested_port_base is not None
            else self._port_finder()
        )
        try:
            self._take_lock()
            self._create_backups()
            self._stage_gm()
            env_updates = {
                "ROBOT_CHECKOUT": str(self.worktree),
                "ROBOT_LOCK_OWNER": self.owner,
                "Game_PORT_BASE": str(self.port_base),
            }
            if self.trace:
                if not self.dry_run:
                    self.run_dir.mkdir(parents=True, exist_ok=True)
                env_updates.update(
                    {
                        "LECE_TRACE": "1",
                        "ROBOT_TRACE": "1",
                        "LECE_TRACE_OUT": str(self.trace_out),
                    }
                )
            self._set_env(env_updates)
            self._entered = True
            return self
        except Exception:
            self._cleanup()
            raise

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._cleanup()
        return False

    def scan_gateway_log(
        self,
        log_path: str | Path | None = None,
        ignore_patterns: Sequence[str | re.Pattern[str]] = (),
    ) -> dict[str, int]:
        """Convenience wrapper around module-level scan_gateway_log."""
        return scan_gateway_log(log_path or self.gateway_log, ignore_patterns)


DEFAULT_AUDIO_PATTERNS: tuple[str, ...] = (
    r"\b(?:audio|sound|fmod|sfx|playsound|play_sound)\b",
    r"event:/",
)


def _wav_peak_amplitude(wav_path: Path) -> float:
    """Return normalized peak amplitude in [0.0, 1.0] for an uncompressed PCM WAV file."""
    with wave.open(str(wav_path), "rb") as wf:
        sampwidth = wf.getsampwidth()
        nframes = wf.getnframes()
        if nframes == 0:
            return 0.0
        raw = wf.readframes(nframes)

    if sampwidth == 1:
        # 8-bit PCM WAV is unsigned [0, 255], centered at 128.
        peak = max(abs(b - 128) for b in raw) / 128.0
    elif sampwidth == 2:
        count = len(raw) // 2
        if count == 0:
            return 0.0
        samples = struct.unpack(f"<{count}h", raw[: count * 2])
        peak = max(abs(s) for s in samples) / 32768.0
    elif sampwidth == 3:
        peak_int = 0
        for i in range(0, len(raw) - 2, 3):
            val = raw[i] | (raw[i + 1] << 8) | (raw[i + 2] << 16)
            if val & 0x800000:
                val -= 0x1000000
            if abs(val) > peak_int:
                peak_int = abs(val)
        peak = peak_int / 8388608.0
    elif sampwidth == 4:
        count = len(raw) // 4
        if count == 0:
            return 0.0
        samples = struct.unpack(f"<{count}i", raw[: count * 4])
        peak = max(abs(s) for s in samples) / 2147483648.0
    else:
        raise ValueError(f"Unsupported WAV sample width: {sampwidth} bytes")
    return float(peak)


def assert_audio_fired(
    log_path: str | Path | None = None,
    since_offset: int = 0,
    patterns: Sequence[str | re.Pattern[str]] = DEFAULT_AUDIO_PATTERNS,
    timeout_ms: int = 0,
    wav_path: str | Path | None = None,
    min_peak: float = 0.01,
    *,
    poll_ms: int = 50,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Assert an audio event appeared in log_path (after since_offset) OR wav_path exceeds min_peak."""
    if log_path is None and wav_path is None:
        raise ValueError("assert_audio_fired requires log_path or wav_path")
    if since_offset < 0:
        raise ValueError("since_offset must be non-negative")

    compiled = [
        p if isinstance(p, re.Pattern) else re.compile(p, re.IGNORECASE)
        for p in patterns
    ]
    log_file = Path(log_path) if log_path is not None else None
    wav_file = Path(wav_path) if wav_path is not None else None

    deadline = time.monotonic() + max(0, timeout_ms) / 1000.0
    last_peak: float | None = None

    while True:
        if log_file is not None and log_file.is_file():
            with log_file.open("rb") as fh:
                fh.seek(since_offset)
                chunk = fh.read()
            text = chunk.decode("utf-8", errors="replace")
            for line in text.splitlines():
                for rx in compiled:
                    if rx.search(line):
                        return {
                            "matched": True,
                            "source": "log",
                            "pattern": rx.pattern,
                            "line": line,
                            "offset": since_offset + len(chunk),
                            "peak": last_peak,
                        }

        if wav_file is not None and wav_file.is_file():
            peak = _wav_peak_amplitude(wav_file)
            last_peak = peak
            if peak >= min_peak:
                return {
                    "matched": True,
                    "source": "wav",
                    "pattern": None,
                    "line": None,
                    "offset": since_offset,
                    "peak": peak,
                }

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sleep_fn(min(max(poll_ms, 1) / 1000.0, remaining))

    parts = []
    if log_file is not None:
        pats = ", ".join(rx.pattern for rx in compiled)
        parts.append(f"log={log_file} (offset={since_offset}, patterns=[{pats}])")
    if wav_file is not None:
        parts.append(f"wav={wav_file} (peak={last_peak}, min_peak={min_peak})")
    raise AssertionError(
        f"Audio event not detected within {timeout_ms}ms: " + "; ".join(parts)
    )


def _frame_to_bytes(frame: Any) -> bytes | Sequence[float]:
    if isinstance(frame, (bytes, bytearray, memoryview)):
        return bytes(frame)
    if hasattr(frame, "convert") and hasattr(frame, "tobytes"):
        return frame.convert("RGB").tobytes()
    if hasattr(frame, "tobytes"):
        return frame.tobytes()
    return frame


def _frame_delta(frame_a: Any, frame_b: Any) -> float:
    a = _frame_to_bytes(frame_a)
    b = _frame_to_bytes(frame_b)
    if len(a) != len(b):
        raise ValueError(f"Frame size mismatch: {len(a)} != {len(b)}")
    if not a:
        return 0.0
    if isinstance(a, bytes) and isinstance(b, bytes):
        return sum(abs(x - y) for x, y in zip(a, b)) / len(a)
    return sum(abs(float(x) - float(y)) for x, y in zip(a, b)) / len(a)


def assert_animation_frames(
    capture_fn: Callable[[Any], Any],
    rect: Any,
    duration_ms: int = 500,
    samples: int = 5,
    min_frame_delta: float = 2.0,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Capture `samples` frames across `duration_ms` and assert consecutive motion > min_frame_delta."""
    if samples < 2:
        raise ValueError("samples must be >= 2")
    if duration_ms < 0:
        raise ValueError("duration_ms must be non-negative")

    interval_s = (duration_ms / 1000.0) / (samples - 1) if samples > 1 else 0.0
    frames: list[Any] = []
    for idx in range(samples):
        if idx > 0 and interval_s > 0:
            sleep_fn(interval_s)
        frames.append(capture_fn(rect))

    deltas = [
        _frame_delta(frames[i], frames[i + 1]) for i in range(len(frames) - 1)
    ]
    max_delta = max(deltas) if deltas else 0.0
    if max_delta <= min_frame_delta:
        raise AssertionError(
            f"No transient animation detected: max_delta={max_delta:.3f} <= "
            f"min_frame_delta={min_frame_delta:.3f} (deltas={[round(d, 3) for d in deltas]})"
        )
    return {
        "samples": len(frames),
        "deltas": deltas,
        "max_delta": max_delta,
        "min_frame_delta": min_frame_delta,
    }
