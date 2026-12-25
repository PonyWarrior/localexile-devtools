#!/usr/bin/env python3
"""Align and slice Extreme Trace NDJSON, optional live-gateway.log, and WGC timestamps.

Dependency-free CLI (Python standard library only). Aligns all streams onto a single
relative timebase (milliseconds from client meta.qpc_start) using raw QPC ticks when
available and falling back to UTC / local HH:mm:ss.fff timestamps.
"""

from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any

_QPC_RE = re.compile(r"\bqpc=(\d+)\b")
_LOCAL_TIME_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})\.(\d{3})\s+(.*)$")
_PACKET_RE = re.compile(
    r"(?:\[packets\]|\[move-trace\]|\bC2S\b|\bS2C\b|C->S|S->C|C→S|S→C|\bopcode\b|\b0x[0-9a-fA-F]{2,}\b|\brecv\b|\bsend\b)",
    re.IGNORECASE,
)
_CLICK_EVENTS = frozenset({"mouse_down", "mouse_up", "click", "dblclick", "double_click"})


@dataclass
class TraceMeta:
    qpc_start: int | None = None
    qpc_freq: int | None = None
    utc_dt: datetime | None = None
    tz_offset_min: int = 0
    raw: dict[str, Any] | None = None


@dataclass
class FrameStamp:
    index: int
    t_ms: float
    utc_dt: datetime | None = None
    elapsed_ms: float | None = None
    qpc: int | None = None


@dataclass
class AlignedEvent:
    t_ms: float
    src: str
    ev_type: str
    detail: str
    video_frame: int | None = None
    align_mode: str = "t_ms"
    raw: dict[str, Any] | str | None = None
    is_click: bool = False
    is_hook: bool = False
    is_packet: bool = False


def _parse_iso_utc(text: str) -> datetime | None:
    s = text.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _qpc_to_ms(qpc: int, meta: TraceMeta) -> float | None:
    if meta.qpc_start is None or meta.qpc_freq is None or meta.qpc_freq <= 0:
        return None
    return (qpc - meta.qpc_start) * 1000.0 / meta.qpc_freq


def _local_hms_to_ms(hh: int, mm: int, ss: int, ms: int, meta: TraceMeta) -> float | None:
    if meta.utc_dt is None:
        return None
    tz = timezone(timedelta(minutes=meta.tz_offset_min))
    anchor_local = meta.utc_dt.astimezone(tz)
    candidate = anchor_local.replace(hour=hh, minute=mm, second=ss, microsecond=ms * 1000)
    delta_s = (candidate - anchor_local).total_seconds()
    # Handle midnight rollover relative to the session anchor.
    if delta_s < -43200.0:
        candidate += timedelta(days=1)
    elif delta_s > 43200.0:
        candidate -= timedelta(days=1)
    return (candidate.astimezone(timezone.utc) - meta.utc_dt).total_seconds() * 1000.0


def _format_client_detail(obj: dict[str, Any]) -> str:
    ev_type = str(obj.get("type", ""))
    parts: list[str] = []
    if ev_type == "input":
        ev = obj.get("ev")
        if ev is not None:
            parts.append(str(ev))
        if "btn" in obj and obj["btn"] not in (None, 0):
            parts.append(f"btn={obj['btn']}")
        if "x" in obj and "y" in obj:
            parts.append(f"({obj['x']},{obj['y']})")
        if "key" in obj:
            parts.append(f"key={obj['key']}")
        elif "vk" in obj:
            parts.append(f"vk={obj['vk']}")
        if obj.get("rep"):
            parts.append("rep")
        if obj.get("overlay_want"):
            parts.append("overlay")
    elif ev_type == "hook":
        if "name" in obj:
            parts.append(str(obj["name"]))
        if "status" in obj:
            parts.append(f"[{obj['status']}]")
        if "detail" in obj:
            parts.append(str(obj["detail"]))
        if "bytes" in obj:
            parts.append(f"bytes={obj['bytes']}")
        if "n" in obj and obj["n"] != 1:
            parts.append(f"n={obj['n']}")
    elif ev_type == "frame":
        if "dt_ms" in obj:
            parts.append(f"dt={obj['dt_ms']}ms")
        if obj.get("hitch"):
            parts.append("HITCH")
        if obj.get("dropped"):
            parts.append(f"dropped={obj['dropped']}")
    elif ev_type == "ui":
        for key in ("ev", "area", "ctrl", "graphId", "tooltip"):
            if key in obj:
                parts.append(f"{key}={obj[key]}")
    elif ev_type == "net":
        for key in ("dir", "opcode", "len", "raw"):
            if key in obj:
                parts.append(str(obj[key]) if key == "raw" else f"{key}={obj[key]}")
    else:
        for key, val in obj.items():
            if key not in {"type", "qpc", "t_ms", "sf", "pf", "tid"}:
                parts.append(f"{key}={val}")
    if "sf" in obj or "pf" in obj:
        sf = obj.get("sf", "-")
        pf = obj.get("pf", "-")
        parts.append(f"sf={sf} pf={pf}")
    return " ".join(parts)


def load_trace(path: Path) -> tuple[TraceMeta, list[AlignedEvent], int, int]:
    """Load client NDJSON trace. Returns (meta, events, bad_lines, max_dropped)."""
    meta = TraceMeta()
    events: list[AlignedEvent] = []
    bad_lines = 0
    max_dropped = 0
    raw_rows: list[dict[str, Any]] = []

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                bad_lines += 1
                continue
            if not isinstance(obj, dict):
                bad_lines += 1
                continue
            if obj.get("type") == "meta":
                qpc_start = obj.get("qpc_start", obj.get("qpc"))
                qpc_freq = obj.get("qpc_freq")
                meta.qpc_start = int(qpc_start) if qpc_start is not None else None
                meta.qpc_freq = int(qpc_freq) if qpc_freq is not None else None
                if isinstance(obj.get("utc"), str):
                    meta.utc_dt = _parse_iso_utc(obj["utc"])
                if obj.get("tz_offset_min") is not None:
                    meta.tz_offset_min = int(obj["tz_offset_min"])
                meta.raw = obj
                continue
            raw_rows.append(obj)

    for obj in raw_rows:
        t_ms: float | None = None
        align_mode = "t_ms"
        if obj.get("qpc") is not None:
            qpc_ms = _qpc_to_ms(int(obj["qpc"]), meta)
            if qpc_ms is not None:
                t_ms = qpc_ms
                align_mode = "qpc"
        if t_ms is None and obj.get("t_ms") is not None:
            t_ms = float(obj["t_ms"])
            align_mode = "t_ms"
        if t_ms is None:
            continue

        ev_type = str(obj.get("type", "unknown"))
        if ev_type == "frame" and obj.get("dropped") is not None:
            max_dropped = max(max_dropped, int(obj["dropped"]))

        ev_name = str(obj.get("ev", "")).lower()
        is_click = ev_type == "input" and ev_name in _CLICK_EVENTS
        is_hook = ev_type == "hook"
        is_packet = ev_type == "net"
        events.append(
            AlignedEvent(
                t_ms=t_ms,
                src="client",
                ev_type=ev_type,
                detail=_format_client_detail(obj),
                align_mode=align_mode,
                raw=obj,
                is_click=is_click,
                is_hook=is_hook,
                is_packet=is_packet,
            )
        )

    return meta, events, bad_lines, max_dropped


def load_gateway_log(path: Path, meta: TraceMeta) -> list[AlignedEvent]:
    """Load optional live-gateway.log, aligning via qpc=<N> first, else HH:mm:ss.fff."""
    events: list[AlignedEvent] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            line = raw_line.rstrip("\r\n")
            if not line.strip():
                continue

            t_ms: float | None = None
            align_mode = ""
            m_qpc = _QPC_RE.search(line)
            if m_qpc:
                qpc_ms = _qpc_to_ms(int(m_qpc.group(1)), meta)
                if qpc_ms is not None:
                    t_ms = qpc_ms
                    align_mode = "qpc"

            detail = line
            m_time = _LOCAL_TIME_RE.match(line)
            if m_time:
                hh, mm, ss, ms, rest = (
                    int(m_time.group(1)),
                    int(m_time.group(2)),
                    int(m_time.group(3)),
                    int(m_time.group(4)),
                    m_time.group(5),
                )
                detail = rest
                if t_ms is None:
                    utc_ms = _local_hms_to_ms(hh, mm, ss, ms, meta)
                    if utc_ms is not None:
                        t_ms = utc_ms
                        align_mode = "utc"

            if t_ms is None:
                continue

            is_packet = bool(_PACKET_RE.search(detail))
            events.append(
                AlignedEvent(
                    t_ms=t_ms,
                    src="gateway",
                    ev_type="net" if is_packet else "log",
                    detail=detail,
                    align_mode=align_mode,
                    raw=line,
                    is_packet=is_packet,
                )
            )
    return events


def load_wgc_timestamps(path: Path, meta: TraceMeta) -> list[FrameStamp]:
    """Load wgc_capture --timestamps file (<UTC_ISO_MS> <elapsed_ms> [<qpc>])."""
    frames: list[FrameStamp] = []
    idx = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            parts = raw_line.strip().split()
            if len(parts) < 2:
                continue
            utc_dt = _parse_iso_utc(parts[0])
            try:
                elapsed_ms = float(parts[1])
            except ValueError:
                continue
            qpc: int | None = None
            if len(parts) >= 3:
                try:
                    qpc = int(parts[2])
                except ValueError:
                    qpc = None

            t_ms: float | None = None
            if qpc is not None:
                t_ms = _qpc_to_ms(qpc, meta)
            if t_ms is None and utc_dt is not None and meta.utc_dt is not None:
                t_ms = (utc_dt - meta.utc_dt).total_seconds() * 1000.0
            if t_ms is None:
                t_ms = elapsed_ms

            frames.append(
                FrameStamp(
                    index=idx,
                    t_ms=t_ms,
                    utc_dt=utc_dt,
                    elapsed_ms=elapsed_ms,
                    qpc=qpc,
                )
            )
            idx += 1
    return frames


def assign_video_frames(events: list[AlignedEvent], frames: list[FrameStamp]) -> None:
    """Attach nearest 0-based video frame index to each event via binary search."""
    if not frames:
        return
    frame_times = [f.t_ms for f in frames]
    n = len(frames)
    for ev in events:
        pos = bisect_left(frame_times, ev.t_ms)
        if pos == 0:
            ev.video_frame = frames[0].index
        elif pos == n:
            ev.video_frame = frames[-1].index
        else:
            before = frames[pos - 1]
            after = frames[pos]
            if abs(ev.t_ms - before.t_ms) <= abs(after.t_ms - ev.t_ms):
                ev.video_frame = before.index
            else:
                ev.video_frame = after.index


def filter_events(
    events: list[AlignedEvent],
    *,
    around_sec: float | None = None,
    window_sec: float | None = None,
    clicks: bool = False,
    hooks: bool = False,
    packets: bool = False,
) -> list[AlignedEvent]:
    """Filter aligned events by time window and optional category flags."""
    start_ms: float | None = None
    end_ms: float | None = None
    if around_sec is not None:
        half_sec = (window_sec / 2.0) if window_sec is not None else 1.0
        start_ms = (around_sec - half_sec) * 1000.0
        end_ms = (around_sec + half_sec) * 1000.0
    elif window_sec is not None:
        start_ms = 0.0
        end_ms = window_sec * 1000.0

    cat_filter = clicks or hooks or packets
    out: list[AlignedEvent] = []
    for ev in events:
        if start_ms is not None and ev.t_ms < start_ms:
            continue
        if end_ms is not None and ev.t_ms > end_ms:
            continue
        if cat_filter:
            if not (
                (clicks and ev.is_click)
                or (hooks and ev.is_hook)
                or (packets and ev.is_packet)
            ):
                continue
        out.append(ev)
    return out


def format_summary(
    events: list[AlignedEvent],
    *,
    meta: TraceMeta,
    frames: list[FrameStamp],
    bad_lines: int,
    max_dropped: int,
) -> str:
    by_src = Counter(ev.src for ev in events)
    by_type = Counter(f"{ev.src}:{ev.ev_type}" for ev in events)
    align_modes = Counter(ev.align_mode for ev in events)
    lines = [
        "=== Extreme Trace Summary ===",
        f"events: {len(events)}",
        f"by_src: {dict(sorted(by_src.items()))}",
        f"by_type: {dict(sorted(by_type.items()))}",
        f"align_modes: {dict(sorted(align_modes.items()))}",
        f"clicks: {sum(1 for e in events if e.is_click)}  hooks: {sum(1 for e in events if e.is_hook)}  packets: {sum(1 for e in events if e.is_packet)}",
        f"video_frames: {len(frames)}",
        f"dropped_events: {max_dropped}",
        f"bad_ndjson_lines: {bad_lines}",
    ]
    if meta.qpc_start is not None and meta.qpc_freq:
        lines.append(f"qpc_anchor: start={meta.qpc_start} freq={meta.qpc_freq}")
    if meta.utc_dt is not None:
        lines.append(f"utc_anchor: {meta.utc_dt.isoformat()} tz_offset_min={meta.tz_offset_min}")
    if events:
        t_min = events[0].t_ms / 1000.0
        t_max = events[-1].t_ms / 1000.0
        lines.append(f"span_s: {t_min:.3f} .. {t_max:.3f} (duration={t_max - t_min:.3f}s)")
    return "\n".join(lines)


def format_timeline(events: list[AlignedEvent]) -> str:
    lines: list[str] = []
    for ev in events:
        f_col = f"f={ev.video_frame}" if ev.video_frame is not None else "f=-"
        lines.append(f"{ev.t_ms / 1000.0:9.3f}s  {f_col:<7}  {ev.src:<7}  {ev.ev_type:<6}  {ev.detail}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Align and slice Extreme Trace NDJSON with optional gateway log and WGC timestamps."
    )
    p.add_argument("--trace", required=True, help="Client trace .ndjson file")
    p.add_argument("--gateway", help="Optional live-gateway.log file")
    p.add_argument("--timestamps", help="Optional wgc_capture --timestamps file")
    p.add_argument("--around", type=float, help="Center time in seconds relative to meta.qpc_start")
    p.add_argument("--window", type=float, help="Window width in seconds (centered on --around, or [0, window])")
    p.add_argument("--clicks", action="store_true", help="Include click input events")
    p.add_argument("--hooks", action="store_true", help="Include hook events")
    p.add_argument("--packets", action="store_true", help="Include net events and gateway packet lines")
    p.add_argument("--summary", action="store_true", help="Include compact summary header")
    p.add_argument("--out", help="Write output to this file instead of stdout")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    trace_path = Path(args.trace)
    if not trace_path.exists():
        print(f"ERROR: trace file not found: {trace_path}", file=sys.stderr)
        return 2

    meta, events, bad_lines, max_dropped = load_trace(trace_path)

    if args.gateway:
        gw_path = Path(args.gateway)
        if gw_path.exists():
            events.extend(load_gateway_log(gw_path, meta))
        else:
            print(f"WARN: optional gateway log not found, skipping: {gw_path}", file=sys.stderr)

    frames: list[FrameStamp] = []
    if args.timestamps:
        ts_path = Path(args.timestamps)
        if ts_path.exists():
            frames = load_wgc_timestamps(ts_path, meta)
        else:
            print(f"WARN: optional timestamps file not found, skipping: {ts_path}", file=sys.stderr)

    events.sort(key=lambda e: e.t_ms)
    if frames:
        assign_video_frames(events, frames)

    filtered = filter_events(
        events,
        around_sec=args.around,
        window_sec=args.window,
        clicks=args.clicks,
        hooks=args.hooks,
        packets=args.packets,
    )

    chunks: list[str] = []
    if args.summary:
        chunks.append(
            format_summary(
                filtered,
                meta=meta,
                frames=frames,
                bad_lines=bad_lines,
                max_dropped=max_dropped,
            )
        )
    timeline = format_timeline(filtered)
    if timeline:
        chunks.append(timeline)
    output = "\n\n".join(chunks) + ("\n" if chunks else "")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output, encoding="utf-8")
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
