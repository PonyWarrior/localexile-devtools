"""Targeted H.264 MP4 video capture for the LocalExile robot harness.

Supports:
- Standalone WGC per-HWND capture helper (`robot/capture/wgc_capture.exe`)
  with automatic `PrintWindow` fallback when missing or `ROBOT_VIDEO_BACKEND=printwindow`.
- Optional per-PID WASAPI process loopback audio capture (`capture_audio=True`, `mux_audio=True`).
- Encoding via `ffmpeg` (`libx264` default, `ROBOT_VIDEO_ENCODER` override, `ROBOT_FFMPEG` path override).
- Even-clamped ROI crop & scale filters for `yuv420p` compatibility.
- Sidecar JSON metadata with log byte offsets (without clobbering `Robot.marks`),
  frame timestamps, and deterministic numeric checks via optional PyAV (`av`).
- Rolling `RingBufferRecorder` for failure clips without keeping `ffmpeg` running idle.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ctypes
import ctypes.wintypes as W
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import wave

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
WGC_EXE = HERE / "capture" / "wgc_capture.exe"

PRESETS: dict[str, dict[str, Any]] = {
    "ui": {"fps": 15, "scale": (960, 540), "crf": 26},
    "combat": {"fps": 24, "scale": (1280, 720), "crf": 25},
    "ring": {"fps": 15, "scale": (960, 540), "crf": 28},
}

_SIZE_RE = re.compile(r"^SIZE\s+(\d+)\s+(\d+)\s*$")
_FRAMES_RE = re.compile(r"^FRAMES\s+(\d+)\s*$")
_u = ctypes.windll.user32
_g = ctypes.windll.gdi32


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def even_floor(value: int, minimum: int = 2) -> int:
    v = int(value)
    v -= v % 2
    return max(minimum, v)


def clamp_roi(
    roi: tuple[int, int, int, int] | None,
    src_size: tuple[int, int] | None = None,
) -> tuple[int, int, int, int] | None:
    """Return even-clamped (x, y, w, h) safe for yuv420p ffmpeg crop filter."""
    if roi is None:
        return None
    x, y, w, h = (int(v) for v in roi)
    x = max(0, x)
    y = max(0, y)
    w = max(2, w)
    h = max(2, h)
    if src_size is not None:
        sw, sh = int(src_size[0]), int(src_size[1])
        if sw < 2 or sh < 2:
            return None
        x = min(x, sw - 2)
        y = min(y, sh - 2)
    x -= x % 2
    y -= y % 2
    if src_size is not None:
        sw, sh = int(src_size[0]), int(src_size[1])
        w = min(w, sw - x)
        h = min(h, sh - y)
    w = even_floor(w, 2)
    h = even_floor(h, 2)
    if src_size is not None:
        sw, sh = int(src_size[0]), int(src_size[1])
        if x + w > sw:
            w = even_floor(sw - x, 2)
        if y + h > sh:
            h = even_floor(sh - y, 2)
    return (x, y, w, h)


def clamp_scale(scale: tuple[int, int] | None) -> tuple[int, int] | None:
    if scale is None:
        return None
    w, h = (int(v) for v in scale)
    return (even_floor(w, 2), even_floor(h, 2))


def resolve_encoder(encoder: str | None = None) -> str:
    enc = (encoder or os.environ.get("ROBOT_VIDEO_ENCODER") or "libx264").strip()
    if not enc:
        return "libx264"
    return enc


def resolve_backend(backend: str | None = None) -> str:
    choice = (backend or os.environ.get("ROBOT_VIDEO_BACKEND") or "").strip().lower()
    if choice in ("wgc", "printwindow"):
        if choice == "wgc" and not WGC_EXE.exists():
            return "printwindow"
        return choice
    return "wgc" if WGC_EXE.exists() else "printwindow"


def resolve_ffmpeg() -> str:
    override = (os.environ.get("ROBOT_FFMPEG") or "").strip()
    if override:
        p = Path(override)
        if p.exists():
            return str(p)
        raise FileNotFoundError(f"ROBOT_FFMPEG points to missing file: {override}")
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    raise FileNotFoundError("ffmpeg executable not found on PATH (set ROBOT_FFMPEG to override)")


def resolve_preset(
    preset: str = "combat",
    *,
    fps: int | None = None,
    roi: tuple[int, int, int, int] | None = None,
    scale: tuple[int, int] | None = None,
    crf: int | None = None,
) -> dict[str, Any]:
    if preset not in PRESETS:
        raise ValueError(f"Unknown video preset {preset!r}; expected one of {sorted(PRESETS)}")
    base = PRESETS[preset]
    out_fps = int(base["fps"] if fps is None else fps)
    if out_fps < 1 or out_fps > 60:
        raise ValueError(f"fps must be in 1..60, got {out_fps}")
    out_crf = int(base["crf"] if crf is None else crf)
    if out_crf < 0 or out_crf > 51:
        raise ValueError(f"crf must be in 0..51, got {out_crf}")
    # Preset scale applies only when no ROI crop is requested.
    if scale is not None:
        out_scale = clamp_scale(scale)
    elif roi is None:
        out_scale = clamp_scale(base["scale"])
    else:
        out_scale = None
    return {"preset": preset, "fps": out_fps, "crf": out_crf, "scale": out_scale, "roi": roi}


def build_vf(
    *,
    roi: tuple[int, int, int, int] | None = None,
    scale: tuple[int, int] | None = None,
    src_size: tuple[int, int] | None = None,
) -> str | None:
    filters: list[str] = []
    clamped_roi = clamp_roi(roi, src_size)
    if clamped_roi is not None:
        rx, ry, rw, rh = clamped_roi
        filters.append(f"crop={rw}:{rh}:{rx}:{ry}")
    clamped_scale = clamp_scale(scale)
    if clamped_scale is not None:
        sw, sh = clamped_scale
        filters.append(f"scale={sw}:{sh}")
    elif clamped_roi is None and src_size is not None:
        # Ensure odd source dimensions are padded/truncated to even for yuv420p.
        sw, sh = int(src_size[0]), int(src_size[1])
        if (sw % 2) or (sh % 2):
            filters.append(f"scale={even_floor(sw, 2)}:{even_floor(sh, 2)}")
    return ",".join(filters) if filters else None


def build_ffmpeg_cmd(
    *,
    out_path: Path,
    src_size: tuple[int, int],
    fps: int,
    crf: int,
    encoder: str,
    pix_fmt_in: str = "bgra",
    roi: tuple[int, int, int, int] | None = None,
    scale: tuple[int, int] | None = None,
) -> list[str]:
    sw, sh = int(src_size[0]), int(src_size[1])
    cmd = [
        resolve_ffmpeg(),
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-f", "rawvideo",
        "-pix_fmt", pix_fmt_in,
        "-s", f"{sw}x{sh}",
        "-r", str(int(fps)),
        "-i", "pipe:0",
    ]
    vf = build_vf(roi=roi, scale=scale, src_size=(sw, sh))
    if vf:
        cmd += ["-vf", vf]
    gop = max(2, int(fps) * 2)
    if encoder == "h264_nvenc":
        cmd += [
            "-c:v", "h264_nvenc",
            "-preset", "p4",
            "-rc", "vbr",
            "-cq", str(int(crf)),
            "-pix_fmt", "yuv420p",
            "-g", str(gop),
            "-movflags", "+faststart",
        ]
    else:
        cmd += [
            "-c:v", encoder,
            "-preset", "veryfast",
            "-crf", str(int(crf)),
            "-pix_fmt", "yuv420p",
            "-g", str(gop),
            "-movflags", "+faststart",
        ]
    cmd.append(str(out_path))
    return cmd


def _snapshot_log_offsets(robot: Any) -> dict[str, dict[str, Any]]:
    """Read current byte offsets of robot logs without mutating robot.marks."""
    out: dict[str, dict[str, Any]] = {}
    logs = getattr(robot, "logs", None)
    if not isinstance(logs, dict):
        return out
    for key, path in logs.items():
        try:
            p = Path(path)
            size = p.stat().st_size if p.exists() else 0
            out[key] = {"path": str(p), "offset": int(size)}
        except OSError:
            continue
    return out


def _merge_log_marks(start: dict[str, dict[str, Any]], end: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for key in sorted(set(start) | set(end)):
        s = start.get(key, {})
        e = end.get(key, {})
        merged[key] = {
            "path": e.get("path") or s.get("path") or "",
            "start_offset": int(s.get("offset", 0)),
            "end_offset": int(e.get("offset", 0)),
        }
    return merged


def _window_client_size(hwnd: int) -> tuple[int, int]:
    r = W.RECT()
    if not _u.IsWindow(hwnd):
        return (0, 0)
    if not _u.GetClientRect(hwnd, ctypes.byref(r)):
        return (0, 0)
    return (max(0, r.right - r.left), max(0, r.bottom - r.top))


def _grab_printwindow_bgra(hwnd: int, w: int, h: int, flags: int = 3) -> bytes | None:
    """Capture a window as raw BGRA bytes via PrintWindow, returning None if HWND is invalid."""
    if not _u.IsWindow(hwnd) or w <= 0 or h <= 0:
        return None
    dc = _u.GetDC(hwnd)
    if not dc:
        return None
    mdc = None
    bmp = None
    try:
        mdc = _g.CreateCompatibleDC(dc)
        bmp = _g.CreateCompatibleBitmap(dc, w, h)
        if not mdc or not bmp:
            return None
        _g.SelectObject(mdc, bmp)
        if not _u.PrintWindow(hwnd, mdc, flags):
            return None
        bi = (ctypes.c_uint32 * 10)(40, w, (-h) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        if not _g.GetDIBits(mdc, bmp, 0, h, buf, bi, 0):
            return None
        return buf.raw
    finally:
        if bmp:
            _g.DeleteObject(bmp)
        if mdc:
            _g.DeleteDC(mdc)
        _u.ReleaseDC(hwnd, dc)


def analyze_clip(
    mp4_path: Path | str,
    *,
    fps: float | None = None,
    diff_threshold: float = 2.0,
    black_threshold: float = 12.0,
    sample_size: tuple[int, int] = (160, 90),
) -> dict[str, Any]:
    """Compute deterministic numeric checks on a finished MP4 using PyAV streaming."""
    path = Path(mp4_path)
    empty = {
        "motion_mean": 0.0,
        "motion_max": 0.0,
        "max_static_run_s": 0.0,
        "black_frames": 0,
        "frames_analyzed": 0,
    }
    if not path.exists() or path.stat().st_size == 0:
        return empty

    import av

    prev: np.ndarray | None = None
    diffs: list[float] = []
    black_frames = 0
    frames_analyzed = 0
    cur_static_frames = 0
    max_static_frames = 0
    stream_fps = float(fps) if fps and fps > 0 else 0.0

    with av.open(str(path)) as container:
        vstream = next((s for s in container.streams if s.type == "video"), None)
        if vstream is None:
            return empty
        if stream_fps <= 0 and vstream.average_rate:
            try:
                stream_fps = float(vstream.average_rate)
            except (TypeError, ValueError, ZeroDivisionError):
                stream_fps = 1.0
        if stream_fps <= 0:
            stream_fps = 1.0

        for frame in container.decode(vstream):
            arr = frame.to_ndarray(format="gray")
            if arr.shape[1] > sample_size[0] or arr.shape[0] > sample_size[1]:
                # Lightweight stride downsample avoids PIL round-trips per frame.
                step_y = max(1, arr.shape[0] // sample_size[1])
                step_x = max(1, arr.shape[1] // sample_size[0])
                small = arr[::step_y, ::step_x].astype(np.float32)
            else:
                small = arr.astype(np.float32)

            frames_analyzed += 1
            if float(small.mean()) < black_threshold:
                black_frames += 1

            if prev is not None and prev.shape == small.shape:
                d = float(np.abs(small - prev).mean())
                diffs.append(d)
                if d < diff_threshold:
                    cur_static_frames += 1
                    if cur_static_frames > max_static_frames:
                        max_static_frames = cur_static_frames
                else:
                    cur_static_frames = 0
            prev = small

    motion_mean = float(sum(diffs) / len(diffs)) if diffs else 0.0
    motion_max = float(max(diffs)) if diffs else 0.0
    # Include the leading anchor frame of a static run (frames - 1 diffs = frames identical frames).
    static_frames_total = (max_static_frames + 1) if (max_static_frames > 0 or frames_analyzed == 1) else 0
    return {
        "motion_mean": round(motion_mean, 4),
        "motion_max": round(motion_max, 4),
        "max_static_run_s": round(static_frames_total / stream_fps, 3) if stream_fps > 0 else 0.0,
        "black_frames": int(black_frames),
        "frames_analyzed": int(frames_analyzed),
    }


def _rms_db_f32(samples: np.ndarray) -> float:
    if samples.size == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(samples.astype(np.float64) ** 2)))
    return round(20.0 * math.log10(rms), 2) if rms > 1e-6 else -120.0


def analyze_wav_stereo(wav_path: Path | str, *, window_s: float = 0.5) -> dict[str, Any]:
    """Compute overall and per-window Left/Right RMS dB from a PCM WAV file."""
    path = Path(wav_path)
    if not path.exists() or path.stat().st_size <= 44:
        return {"frames": 0, "channels": 0, "sample_rate": 0, "duration_s": 0.0,
                "left_rms_db": -120.0, "right_rms_db": -120.0, "diff_db": 0.0, "windows": []}

    with wave.open(str(path), "rb") as wf:
        ch = wf.getnchannels()
        sr = wf.getframerate()
        sw = wf.getsampwidth()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if nframes == 0 or ch < 1 or sw not in (2, 4):
        return {"frames": int(nframes), "channels": int(ch), "sample_rate": int(sr), "duration_s": 0.0,
                "left_rms_db": -120.0, "right_rms_db": -120.0, "diff_db": 0.0, "windows": []}

    if sw == 2:
        data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    else:
        data = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    data = data.reshape(-1, ch)
    left = data[:, 0]
    right = data[:, 1] if ch >= 2 else left

    l_db = _rms_db_f32(left)
    r_db = _rms_db_f32(right)
    win_frames = max(1, int(round(sr * max(0.05, float(window_s)))))
    windows: list[dict[str, Any]] = []
    for start in range(0, len(left), win_frames):
        end = min(len(left), start + win_frames)
        wl = _rms_db_f32(left[start:end])
        wr = _rms_db_f32(right[start:end])
        windows.append({
            "start_s": round(start / sr, 3),
            "end_s": round(end / sr, 3),
            "left_rms_db": wl,
            "right_rms_db": wr,
            "diff_db": round(wr - wl, 2),
        })

    return {
        "frames": int(len(left)),
        "channels": int(ch),
        "sample_rate": int(sr),
        "duration_s": round(len(left) / sr, 3) if sr > 0 else 0.0,
        "left_rms_db": l_db,
        "right_rms_db": r_db,
        "diff_db": round(r_db - l_db, 2),
        "windows": windows,
    }


def mux_audio_mp4(mp4_path: Path | str, wav_path: Path | str, out_path: Path | str | None = None) -> Path:
    """Mux a captured stereo WAV into an H.264 MP4 using ffmpeg (stream-copy video, AAC audio)."""
    mp4 = Path(mp4_path)
    wav = Path(wav_path)
    dst = Path(out_path) if out_path is not None else mp4
    in_place = dst.resolve() == mp4.resolve()
    target = mp4.with_name(f".{mp4.stem}.muxing.mp4") if in_place else dst
    cmd = [
        resolve_ffmpeg(),
        "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(mp4),
        "-i", str(wav),
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest",
        "-movflags", "+faststart",
        str(target),
    ]
    subprocess.run(cmd, check=True)
    if in_place:
        target.replace(mp4)
        return mp4
    return target


def _stop_process(proc: subprocess.Popen[Any] | None, *, close_stdin: bool = True, timeout: float = 5.0) -> None:
    if proc is None:
        return
    if close_stdin and proc.stdin is not None:
        try:
            proc.stdin.close()
        except OSError:
            pass
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
    for stream in (proc.stdout, proc.stderr):
        if stream is not None and not stream.closed:
            try:
                stream.close()
            except OSError:
                pass


@dataclass
class ClipResult:
    mp4_path: Path
    json_path: Path
    checks: dict[str, Any] = field(default_factory=dict)
    size_bytes: int = 0
    frames_captured: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


class ClipRecorder:
    """Context manager capturing a target HWND clip into an H.264 MP4 + sidecar JSON."""

    def __init__(
        self,
        name: str,
        *,
        hwnd: int | None = None,
        robot: Any = None,
        preset: str = "combat",
        fps: int | None = None,
        roi: tuple[int, int, int, int] | None = None,
        scale: tuple[int, int] | None = None,
        crf: int | None = None,
        encoder: str | None = None,
        backend: str | None = None,
        render_ms: int | None = 0,
        out_dir: Path | str | None = None,
        max_seconds: float = 60.0,
        cursor: bool = False,
        capture_audio: bool = False,
        mux_audio: bool = False,
    ) -> None:
        self.name = re.sub(r'[\\/:*?"<>| ]+', "_", name).strip("_") or "clip"
        self.robot = robot
        self._explicit_hwnd = int(hwnd) if hwnd is not None else None
        cfg = resolve_preset(preset, fps=fps, roi=roi, scale=scale, crf=crf)
        self.preset = cfg["preset"]
        self.fps = int(cfg["fps"])
        self.crf = int(cfg["crf"])
        self.roi = cfg["roi"]
        self.scale = cfg["scale"]
        self.encoder = resolve_encoder(encoder)
        self.backend = resolve_backend(backend)
        self.render_ms_target = render_ms
        self.max_seconds = float(max_seconds)
        self.cursor = bool(cursor)
        self.capture_audio = bool(capture_audio)
        self.mux_audio = bool(mux_audio)

        if out_dir is not None:
            self.out_dir = Path(out_dir)
        elif robot is not None and getattr(robot, "run_dir", None):
            self.out_dir = Path(robot.run_dir) / "clips"
        else:
            self.out_dir = HERE / "runs" / "clips"

        self.mp4_path = self.out_dir / f"{self.name}.mp4"
        self.wav_path = self.out_dir / f"{self.name}.wav"
        self.json_path = self.out_dir / f"{self.name}.json"

        self.result: ClipResult | None = None
        self.checks: dict[str, Any] = {}
        self.size_bytes: int = 0
        self.frames_captured: int = 0
        self.meta: dict[str, Any] = {}

        self._hwnd: int = 0
        self._src_size: tuple[int, int] | None = None
        self._output_size: tuple[int, int] | None = None
        self._start_utc: str = ""
        self._end_utc: str = ""
        self._t0: float = 0.0
        self._log_marks_start: dict[str, dict[str, Any]] = {}
        self._render_ms_prev: int | None = None
        self._render_ms_during: int | None = None
        self._render_ms_restored: int | None = None
        self._render_ms_changed = False

        self._wgc_proc: subprocess.Popen[bytes] | None = None
        self._ffmpeg_proc: subprocess.Popen[bytes] | None = None
        self._stderr_lines: list[str] = []
        self._stderr_thread: threading.Thread | None = None
        self._pw_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._size_event = threading.Event()
        self._ts_path: Path | None = None
        self._pw_timestamps: list[float] = []
        self._pw_frames: int = 0
        self._error: str | None = None

    def _resolve_hwnd(self) -> int:
        if self._explicit_hwnd is not None:
            return self._explicit_hwnd
        if self.robot is not None:
            return int(self.robot.window())
        raise ValueError("Either hwnd or robot must be provided to ClipRecorder")

    def _set_render_interval(self) -> None:
        if self.render_ms_target is None or self.robot is None:
            return
        setter = getattr(self.robot, "set_render_interval", None)
        if not callable(setter):
            return
        try:
            prev = setter(int(self.render_ms_target))
        except Exception as e:
            self._error = f"set_render_interval({self.render_ms_target}) failed: {e!r}"
            return
        if prev is not None:
            self._render_ms_prev = int(prev)
            self._render_ms_during = int(self.render_ms_target)
            self._render_ms_changed = True

    def _restore_render_interval(self) -> None:
        if not self._render_ms_changed or self.robot is None:
            return
        setter = getattr(self.robot, "set_render_interval", None)
        if not callable(setter):
            return
        try:
            setter(int(self._render_ms_prev))
            self._render_ms_restored = int(self._render_ms_prev)
        except Exception as e:
            if not self._error:
                self._error = f"restore render_interval({self._render_ms_prev}) failed: {e!r}"
        finally:
            self._render_ms_changed = False

    def _start_wgc(self) -> None:
        fd, ts_name = tempfile.mkstemp(prefix="wgc_ts_", suffix=".txt")
        os.close(fd)
        self._ts_path = Path(ts_name)

        cmd = [
            str(WGC_EXE),
            "--hwnd", hex(self._hwnd),
            "--fps", str(self.fps),
            "--max-seconds", str(self.max_seconds),
            "--timestamps", str(self._ts_path),
        ]
        if self.cursor:
            cmd.append("--cursor")
        if self.capture_audio:
            cmd += ["--audio-out", str(self.wav_path)]

        self._wgc_proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        def _read_stderr() -> None:
            assert self._wgc_proc is not None and self._wgc_proc.stderr is not None
            try:
                for raw in self._wgc_proc.stderr:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    self._stderr_lines.append(line)
                    m = _SIZE_RE.match(line)
                    if m and self._src_size is None:
                        self._src_size = (int(m.group(1)), int(m.group(2)))
                        self._size_event.set()
            finally:
                self._size_event.set()

        self._stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
        self._stderr_thread.start()

        # Wait for SIZE line or early exit (e.g. invalid HWND).
        self._size_event.wait(timeout=5.0)
        if self._src_size is None:
            self._error = "; ".join(self._stderr_lines) or "wgc_capture exited without reporting frame size"
            _stop_process(self._wgc_proc)
            self._wgc_proc = None
            return

        ff_cmd = build_ffmpeg_cmd(
            out_path=self.mp4_path,
            src_size=self._src_size,
            fps=self.fps,
            crf=self.crf,
            encoder=self.encoder,
            pix_fmt_in="bgra",
            roi=self.roi,
            scale=self.scale,
        )
        assert self._wgc_proc.stdout is not None
        self._ffmpeg_proc = subprocess.Popen(
            ff_cmd,
            stdin=self._wgc_proc.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        # Closing parent's copy of wgc.stdout ensures ffmpeg gets EOF immediately when wgc exits.
        self._wgc_proc.stdout.close()

    def _start_printwindow(self) -> None:
        w, h = _window_client_size(self._hwnd)
        if w < 2 or h < 2:
            self._error = f"PrintWindow target HWND {hex(self._hwnd)} has empty/invalid size {(w, h)}"
            return
        self._src_size = (w, h)
        ff_cmd = build_ffmpeg_cmd(
            out_path=self.mp4_path,
            src_size=self._src_size,
            fps=self.fps,
            crf=self.crf,
            encoder=self.encoder,
            pix_fmt_in="bgra",
            roi=self.roi,
            scale=self.scale,
        )
        self._ffmpeg_proc = subprocess.Popen(
            ff_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

        def _pw_loop() -> None:
            period = 1.0 / float(self.fps)
            t_start = time.monotonic()
            next_tick = t_start
            last_buf: bytes | None = None
            while not self._stop_event.is_set():
                now = time.monotonic()
                elapsed = now - t_start
                if elapsed >= self.max_seconds:
                    break
                if not _u.IsWindow(self._hwnd):
                    break
                buf = _grab_printwindow_bgra(self._hwnd, w, h)
                if buf is not None:
                    last_buf = buf
                if last_buf is not None and self._ffmpeg_proc is not None and self._ffmpeg_proc.stdin is not None:
                    try:
                        self._ffmpeg_proc.stdin.write(last_buf)
                    except OSError:
                        break
                    self._pw_frames += 1
                    self._pw_timestamps.append(round(elapsed * 1000.0, 3))
                next_tick += period
                wait_s = next_tick - time.monotonic()
                if wait_s > 0:
                    self._stop_event.wait(wait_s)
                elif wait_s < -period * 4:
                    next_tick = time.monotonic()

        self._pw_thread = threading.Thread(target=_pw_loop, daemon=True)
        self._pw_thread.start()

    def _compute_output_size(self) -> tuple[int, int] | None:
        if self.scale is not None:
            return clamp_scale(self.scale)
        if self.roi is not None and self._src_size is not None:
            r = clamp_roi(self.roi, self._src_size)
            return (r[2], r[3]) if r else None
        if self._src_size is not None:
            return (even_floor(self._src_size[0], 2), even_floor(self._src_size[1], 2))
        return None

    def _read_wgc_timestamps(self) -> tuple[list[float], int]:
        timestamps: list[float] = []
        if self._ts_path and self._ts_path.exists():
            try:
                for line in self._ts_path.read_text(encoding="utf-8", errors="replace").splitlines():
                    parts = line.strip().split()
                    if len(parts) >= 2:
                        try:
                            timestamps.append(float(parts[1]))
                        except ValueError:
                            pass
            except OSError:
                pass
        reported = len(timestamps)
        for line in self._stderr_lines:
            m = _FRAMES_RE.match(line)
            if m:
                reported = int(m.group(1))
        return timestamps, reported

    def __enter__(self) -> ClipRecorder:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self._hwnd = self._resolve_hwnd()
        self._start_utc = _utc_now_iso()
        self._t0 = time.monotonic()
        self._log_marks_start = _snapshot_log_offsets(self.robot)
        self._set_render_interval()
        try:
            if self.backend == "wgc":
                self._start_wgc()
            else:
                self._start_printwindow()
        except Exception:
            self._restore_render_interval()
            _stop_process(self._wgc_proc)
            _stop_process(self._ffmpeg_proc, close_stdin=(self.backend != "wgc"))
            raise
        self._output_size = self._compute_output_size()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        try:
            self._stop_event.set()
            if self._pw_thread is not None:
                self._pw_thread.join(timeout=5.0)
            if self._wgc_proc is not None:
                _stop_process(self._wgc_proc, close_stdin=True, timeout=5.0)
            if self._stderr_thread is not None:
                self._stderr_thread.join(timeout=2.0)
            if self._ffmpeg_proc is not None:
                # For WGC backend, ffmpeg stdin is already closed in parent and gets EOF from wgc exit.
                _stop_process(self._ffmpeg_proc, close_stdin=(self.backend != "wgc"), timeout=10.0)
        finally:
            self._restore_render_interval()
            self._end_utc = _utc_now_iso()

        duration_s = round(max(0.0, time.monotonic() - self._t0), 3)
        log_marks = _merge_log_marks(self._log_marks_start, _snapshot_log_offsets(self.robot))

        if self.backend == "wgc":
            timestamps_ms, frames_captured = self._read_wgc_timestamps()
        else:
            timestamps_ms = self._pw_timestamps
            frames_captured = self._pw_frames

        if self._ts_path and self._ts_path.exists():
            try:
                self._ts_path.unlink()
            except OSError:
                pass

        # Remove empty/broken output on zero-frame clips so downstream tools never see corrupt MP4s.
        size_bytes = self.mp4_path.stat().st_size if self.mp4_path.exists() else 0
        if frames_captured == 0 and size_bytes == 0 and self.mp4_path.exists():
            try:
                self.mp4_path.unlink()
            except OSError:
                pass

        if size_bytes > 0 and frames_captured > 0:
            try:
                checks = analyze_clip(self.mp4_path, fps=self.fps)
            except Exception as e:
                checks = {
                    "motion_mean": 0.0,
                    "motion_max": 0.0,
                    "max_static_run_s": 0.0,
                    "black_frames": 0,
                    "frames_analyzed": 0,
                    "error": repr(e),
                }
        else:
            checks = {
                "motion_mean": 0.0,
                "motion_max": 0.0,
                "max_static_run_s": 0.0,
                "black_frames": 0,
                "frames_analyzed": 0,
            }

        audio_meta: dict[str, Any] | None = None
        if self.capture_audio and self.wav_path.exists():
            try:
                audio_meta = analyze_wav_stereo(self.wav_path)
            except Exception as e:
                audio_meta = {"error": repr(e)}
            if self.mux_audio and size_bytes > 0 and self.wav_path.stat().st_size > 44:
                try:
                    mux_audio_mp4(self.mp4_path, self.wav_path)
                    size_bytes = self.mp4_path.stat().st_size if self.mp4_path.exists() else size_bytes
                except Exception as e:
                    audio_meta["mux_error"] = repr(e)

        self.meta = {
            "clip": self.mp4_path.name,
            "preset": self.preset,
            "backend": self.backend,
            "encoder": self.encoder,
            "crf": self.crf,
            "fps": self.fps,
            "hwnd": hex(self._hwnd) if self._hwnd else None,
            "roi": list(clamp_roi(self.roi, self._src_size)) if self.roi else None,
            "source_size": list(self._src_size) if self._src_size else None,
            "output_size": list(self._output_size) if self._output_size else None,
            "render_ms_during": self._render_ms_during,
            "render_ms_restored": self._render_ms_restored,
            "start_utc": self._start_utc,
            "end_utc": self._end_utc,
            "duration_s": duration_s,
            "frames_captured": int(frames_captured),
            "file_size_bytes": int(size_bytes),
            "log_marks": log_marks,
            "frame_timestamps_ms": timestamps_ms,
            "checks": checks,
        }
        if audio_meta is not None:
            self.meta["audio_wav"] = self.wav_path.name
            self.meta["audio"] = audio_meta
        if self._error:
            self.meta["error"] = self._error

        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.json_path.write_text(json.dumps(self.meta, indent=2), encoding="utf-8")

        self.checks = checks
        self.size_bytes = int(size_bytes)
        self.frames_captured = int(frames_captured)
        self.result = ClipResult(
            mp4_path=self.mp4_path,
            json_path=self.json_path,
            checks=checks,
            size_bytes=self.size_bytes,
            frames_captured=self.frames_captured,
            meta=self.meta,
        )
        return False


def capture_clip(
    name: str,
    *,
    hwnd: int | None = None,
    robot: Any = None,
    preset: str = "combat",
    fps: int | None = None,
    roi: tuple[int, int, int, int] | None = None,
    scale: tuple[int, int] | None = None,
    crf: int | None = None,
    encoder: str | None = None,
    backend: str | None = None,
    render_ms: int | None = 0,
    out_dir: Path | str | None = None,
    max_seconds: float = 60.0,
    cursor: bool = False,
    capture_audio: bool = False,
    mux_audio: bool = False,
) -> ClipRecorder:
    return ClipRecorder(
        name,
        hwnd=hwnd,
        robot=robot,
        preset=preset,
        fps=fps,
        roi=roi,
        scale=scale,
        crf=crf,
        encoder=encoder,
        backend=backend,
        render_ms=render_ms,
        out_dir=out_dir,
        max_seconds=max_seconds,
        cursor=cursor,
        capture_audio=capture_audio,
        mux_audio=mux_audio,
    )


class RingBufferRecorder:
    """Rolling low-memory JPEG ring buffer flushed to MP4 only on failure."""

    def __init__(
        self,
        *,
        hwnd: int | None = None,
        robot: Any = None,
        seconds: float = 10.0,
        preset: str = "ring",
        fps: int | None = None,
        scale: tuple[int, int] | None = None,
        crf: int | None = None,
        encoder: str | None = None,
        jpeg_quality: int = 75,
    ) -> None:
        self.robot = robot
        self._explicit_hwnd = int(hwnd) if hwnd is not None else None
        cfg = resolve_preset(preset, fps=fps, scale=scale, crf=crf)
        self.preset = cfg["preset"]
        self.fps = int(cfg["fps"])
        self.scale = cfg["scale"] or (960, 540)
        self.crf = int(cfg["crf"])
        self.encoder = resolve_encoder(encoder)
        self.seconds = float(seconds)
        self.jpeg_quality = int(jpeg_quality)

        maxlen = max(1, int(round(self.fps * self.seconds)))
        self._frames: deque[tuple[float, bytes]] = deque(maxlen=maxlen)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _get_hwnd(self) -> int | None:
        if self._explicit_hwnd is not None:
            return self._explicit_hwnd
        if self.robot is not None:
            try:
                return int(self.robot.window())
            except Exception:
                return None
        return None

    def start(self) -> RingBufferRecorder:
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return self

    def _loop(self) -> None:
        period = 1.0 / float(self.fps)
        t_start = time.monotonic()
        next_tick = t_start
        while not self._stop_event.is_set():
            hwnd = self._get_hwnd()
            if hwnd:
                w, h = _window_client_size(hwnd)
                if w >= 2 and h >= 2:
                    raw = _grab_printwindow_bgra(hwnd, w, h)
                    if raw is not None:
                        img = Image.frombuffer("RGBA", (w, h), raw, "raw", "BGRA", 0, 1).convert("RGB")
                        if img.size != self.scale:
                            img = img.resize(self.scale, Image.Resampling.BILINEAR)
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=self.jpeg_quality)
                        ts_ms = round((time.monotonic() - t_start) * 1000.0, 3)
                        with self._lock:
                            self._frames.append((ts_ms, buf.getvalue()))
            next_tick += period
            wait_s = next_tick - time.monotonic()
            if wait_s > 0:
                self._stop_event.wait(wait_s)
            elif wait_s < -period * 4:
                next_tick = time.monotonic()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def discard(self) -> None:
        with self._lock:
            self._frames.clear()

    def flush(self, out_path: Path | str, *, metadata: dict[str, Any] | None = None) -> ClipResult:
        """Encode currently buffered frames to out_path (.mp4) + sidecar .json."""
        mp4_path = Path(out_path)
        if mp4_path.suffix.lower() != ".mp4":
            mp4_path = mp4_path.with_suffix(".mp4")
        json_path = mp4_path.with_suffix(".json")
        mp4_path.parent.mkdir(parents=True, exist_ok=True)

        with self._lock:
            snapshot = list(self._frames)
            self._frames.clear()

        if not snapshot:
            meta = {
                "clip": mp4_path.name,
                "preset": self.preset,
                "backend": "ring_printwindow",
                "encoder": self.encoder,
                "crf": self.crf,
                "fps": self.fps,
                "output_size": list(self.scale),
                "frames_captured": 0,
                "file_size_bytes": 0,
                "frame_timestamps_ms": [],
                "checks": {"motion_mean": 0.0, "motion_max": 0.0, "max_static_run_s": 0.0, "black_frames": 0, "frames_analyzed": 0},
                **(metadata or {}),
            }
            json_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            return ClipResult(mp4_path=mp4_path, json_path=json_path, checks=meta["checks"], size_bytes=0, frames_captured=0, meta=meta)

        cmd = build_ffmpeg_cmd(
            out_path=mp4_path,
            src_size=self.scale,
            fps=self.fps,
            crf=self.crf,
            encoder=self.encoder,
            pix_fmt_in="rgb24",
            roi=None,
            scale=None,
        )
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        try:
            for _, jpeg_bytes in snapshot:
                img = Image.open(io.BytesIO(jpeg_bytes)).convert("RGB")
                if img.size != self.scale:
                    img = img.resize(self.scale, Image.Resampling.BILINEAR)
                proc.stdin.write(img.tobytes())
        except OSError:
            pass
        finally:
            _stop_process(proc, close_stdin=True, timeout=10.0)

        size_bytes = mp4_path.stat().st_size if mp4_path.exists() else 0
        checks = analyze_clip(mp4_path, fps=self.fps) if size_bytes > 0 else {
            "motion_mean": 0.0, "motion_max": 0.0, "max_static_run_s": 0.0, "black_frames": 0, "frames_analyzed": 0,
        }
        meta = {
            "clip": mp4_path.name,
            "preset": self.preset,
            "backend": "ring_printwindow",
            "encoder": self.encoder,
            "crf": self.crf,
            "fps": self.fps,
            "output_size": list(self.scale),
            "frames_captured": len(snapshot),
            "file_size_bytes": int(size_bytes),
            "frame_timestamps_ms": [ts for ts, _ in snapshot],
            "checks": checks,
            **(metadata or {}),
        }
        json_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return ClipResult(mp4_path=mp4_path, json_path=json_path, checks=checks, size_bytes=int(size_bytes), frames_captured=len(snapshot), meta=meta)

    def __enter__(self) -> RingBufferRecorder:
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.stop()
        return False
