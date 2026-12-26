"""Declarative hand-check runner driven by JSON manifests.

Usage:
  python verify-hand.py <manifest.json> --dry-run [--trace]
  python verify-hand.py <manifest.json> --start   [--trace]
  python verify-hand.py <manifest.json> --stop

Stdlib-only. Keeps -PortBase 0 by default so Game.patched.exe always hits
stock Auth 20493, and picks the first free TCP port >= 22001 outside Hyper-V
netsh excluded ranges for Game_PATCH_URL / Game_PATCH_WEB_ROOT.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CLIENT_ENV = os.environ.get("LOCALEXILE_CLIENT_ROOT", "").strip()
DEFAULT_CLIENT = Path(DEFAULT_CLIENT_ENV) if DEFAULT_CLIENT_ENV else None
DEFAULT_STOCK_PORTS = (12995, 20493, 20495, 6112)
DEFAULT_PATCH_PORT_START = 22001
DEFAULT_SERVER_DB_PREFIXES = ("characters.db", "client.db")
DEFAULT_LOCK = ROOT / "robot/client-lock.ps1"
PS = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]

# Real markers emitted by extreme_trace.cpp (ShadowPlay ring dump + fatal-crash auto-dump).
TRACE_REQUIRED_MARKERS: tuple[bytes, ...] = (
    b"LECE_TRACE_RING_SEC",
    b"LECE_TRACE_DUMP_VK",
    b"ShadowPlay",
    b"lece_trace_crash_",
)

_EXCLUDED_RANGE_RE = re.compile(r"^\s*(\d+)\s+(\d+)(?:\s+\*)?\s*$", re.MULTILINE)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_dir(root: Path) -> str:
    """Deterministic digest over relative paths and contents of a directory."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        h.update(f"{rel}\0{sha256_file(p)}\n".encode("utf-8"))
    return h.hexdigest()


def sha256_path(path: Path) -> str:
    return sha256_dir(path) if path.is_dir() else sha256_file(path)


def _copy_retry(src: Path, dst: Path, attempts: int = 20, delay: float = 0.25) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    for i in range(attempts):
        try:
            shutil.copy2(src, dst)
            return
        except OSError:
            if i == attempts - 1:
                raise
            time.sleep(delay)


def _unlink_retry(path: Path, attempts: int = 20, delay: float = 0.25) -> None:
    for i in range(attempts):
        try:
            path.unlink()
            return
        except OSError:
            if i == attempts - 1:
                raise
            time.sleep(delay)


def _rmtree_retry(path: Path, attempts: int = 20, delay: float = 0.25) -> None:
    for i in range(attempts):
        try:
            shutil.rmtree(path)
            return
        except OSError:
            if i == attempts - 1:
                raise
            time.sleep(delay)


def _is_junction(path: Path) -> bool:
    return hasattr(path, "is_junction") and path.is_junction()


def _junction_target(path: Path) -> str | None:
    if not os.path.lexists(path):
        return None
    if not _is_junction(path):
        raise RuntimeError(f"{path} exists and is not a junction; refusing to touch it")
    return str(path.resolve())


def _set_junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(link):
        if not _is_junction(link):
            raise RuntimeError(f"{link} exists and is not a junction; refusing to replace it")
        link.rmdir()
    subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        check=True,
        capture_output=True,
        text=True,
    )


def _remove_junction_if_target(link: Path, expected_target: Path) -> None:
    if os.path.lexists(link) and _is_junction(link) and link.resolve() == expected_target.resolve():
        link.rmdir()


def resolve_path(raw: str | Path, base: Path = ROOT) -> Path:
    p = Path(raw)
    return p if p.is_absolute() else (base / p)


def parse_excluded_port_ranges(text: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for match in _EXCLUDED_RANGE_RE.finditer(text):
        lo, hi = int(match.group(1)), int(match.group(2))
        if lo <= hi:
            ranges.append((lo, hi))
    return ranges


def get_hyperv_excluded_ranges() -> list[tuple[int, int]]:
    try:
        out = subprocess.check_output(
            ["netsh", "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    return parse_excluded_port_ranges(out)


def is_port_excluded(port: int, excluded: list[tuple[int, int]]) -> bool:
    return any(lo <= port <= hi for lo, hi in excluded)


def can_bind_port(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, port))
        return True
    except OSError:
        return False


def pick_free_patch_port(
    start: int = DEFAULT_PATCH_PORT_START,
    limit: int = 29999,
    excluded: list[tuple[int, int]] | None = None,
    bind_check: Callable[[int], bool] = can_bind_port,
) -> int:
    ranges = get_hyperv_excluded_ranges() if excluded is None else excluded
    for port in range(start, limit + 1):
        if is_port_excluded(port, ranges):
            continue
        if bind_check(port):
            return port
    raise RuntimeError(f"No free non-excluded TCP port found in [{start}, {limit}]")


def check_ports_free(
    ports: tuple[int, ...] | list[int],
    excluded: list[tuple[int, int]] | None = None,
    bind_check: Callable[[int], bool] = can_bind_port,
) -> list[int]:
    """Return list of ports that are busy (cannot bind) or in Hyper-V excluded ranges."""
    ranges = get_hyperv_excluded_ranges() if excluded is None else excluded
    busy: list[int] = []
    for port in sorted(set(ports)):
        if is_port_excluded(port, ranges) or not bind_check(port):
            busy.append(port)
    return busy


def normalize_server_mods(raw_mods: list) -> list[dict[str, str]]:
    mods: list[dict[str, str]] = []
    for item in raw_mods:
        if isinstance(item, str):
            mods.append({"name": Path(item).name, "src": item})
        elif isinstance(item, dict):
            src = item["src"]
            name = item.get("name") or Path(src).name
            mods.append({"name": name, "src": src})
        else:
            raise ValueError(f"Invalid server_mods entry: {item!r}")
    return mods


def load_manifest(manifest_path: Path) -> dict:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Manifest root must be a JSON object")
    for req in ("name", "server_worktree"):
        if not raw.get(req):
            raise ValueError(f"Manifest missing required field: {req}")

    manifest = dict(raw)
    manifest.setdefault("port_base", 0)
    manifest.setdefault("patch_port_auto", True)
    manifest.setdefault("client_files", [])
    manifest.setdefault("server_files", [])
    manifest.setdefault("server_mods", [])
    if not manifest.get("client_dir"):
        client_env = os.environ.get("LOCALEXILE_CLIENT_ROOT", "").strip()
        if client_env:
            manifest["client_dir"] = client_env
        elif DEFAULT_CLIENT is not None:
            manifest["client_dir"] = str(DEFAULT_CLIENT)
        else:
            raise ValueError("Manifest missing client_dir (or set LOCALEXILE_CLIENT_ROOT)")
    manifest.setdefault("lock_owner", f"user-{manifest['name']}")
    manifest.setdefault("state_dir", str(ROOT / "checks/hand/.state" / f"hand-{manifest['name']}"))
    manifest["server_mods"] = normalize_server_mods(manifest["server_mods"])
    return manifest


def build_trace_env(manifest: dict, force_trace: bool = False) -> dict[str, str]:
    cfg = manifest.get("trace_shadowplay") or {}
    enabled = force_trace or bool(cfg.get("enabled", False))
    if not enabled:
        return {}
    ring_sec = int(cfg.get("ring_sec", 30))
    dump_vk = str(cfg.get("dump_vk", "0x78"))
    return {
        "LECE_TRACE": "1",
        "LECE_TRACE_RING_SEC": str(ring_sec),
        "LECE_TRACE_DUMP_VK": dump_vk,
    }


def build_launch_env(
    manifest: dict,
    patch_port: int | None,
    force_trace: bool = False,
    base_dir: Path = ROOT,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    port_base = int(manifest.get("port_base", 0))
    if port_base == 0:
        env.pop("Game_PORT_BASE", None)
    else:
        env["Game_PORT_BASE"] = str(port_base)

    if patch_port is not None:
        url = f"http://127.0.0.1:{patch_port}/"
        env["Game_PATCH_URL"] = url
        env["Game_PATCH_WEB_ROOT"] = url

    overlay = manifest.get("overlay_dir")
    if overlay:
        overlay_path = str(resolve_path(overlay, base_dir))
        env["LECE_OVERLAY_DIR"] = overlay_path
        env["NATIVEMODS_OVERLAY_DIR"] = overlay_path

    env.update(build_trace_env(manifest, force_trace=force_trace))
    return env


def find_missing_trace_markers(dll_path: Path) -> list[bytes]:
    """Return required Extreme Trace / ShadowPlay markers absent from dll_path."""
    data = dll_path.read_bytes()
    return [m for m in TRACE_REQUIRED_MARKERS if m not in data]


def validate_manifest(
    manifest: dict,
    base_dir: Path = ROOT,
    require_client: bool = True,
    require_trace: bool = True,
) -> list[dict]:
    """Validate source paths, any pinned expected_sha256 values, and F9 trace support.

    Computes live SHA-256 for every declared client_file/server_file entry.
    Only fails on hash mismatch when `expected_sha256` is explicitly pinned.
    """
    errors: list[str] = []
    entries: list[dict] = []

    if require_trace:
        trace_cfg = manifest.get("trace_shadowplay") or {}
        if not bool(trace_cfg.get("enabled", False)):
            errors.append(
                "trace_shadowplay.enabled must be true (pass --allow-no-trace to override)"
            )

    wt = resolve_path(manifest["server_worktree"], base_dir)
    if not wt.is_dir():
        errors.append(f"Missing server_worktree: {wt}")
    elif not (wt / "data/characters.db").is_file():
        errors.append(f"Missing character database: {wt / 'data/characters.db'}")

    client = resolve_path(manifest["client_dir"], base_dir)
    if require_client and not client.is_dir():
        errors.append(f"Missing client_dir: {client}")

    overlay = manifest.get("overlay_dir")
    if overlay:
        overlay_path = resolve_path(overlay, base_dir)
        if not overlay_path.is_dir():
            errors.append(f"Missing overlay_dir: {overlay_path}")

    for kind in ("client_files", "server_files"):
        for item in manifest.get(kind, []):
            src = resolve_path(item["src"], base_dir)
            dst_rel = item["dst_rel"]
            optional = bool(item.get("optional", False))
            pinned = item.get("expected_sha256")
            if not src.exists():
                if not optional:
                    errors.append(f"Missing {kind} src ({dst_rel}): {src}")
                continue
            if (
                require_trace
                and kind == "client_files"
                and src.is_file()
                and Path(dst_rel).name.lower() == "localexile.clienthost.dll"
            ):
                missing = find_missing_trace_markers(src)
                if missing:
                    names = ", ".join(m.decode("ascii") for m in missing)
                    errors.append(
                        f"Missing F9 ShadowPlay Extreme Trace markers in {dst_rel} ({src}): {names}"
                    )
            digest = sha256_path(src)
            if pinned and digest.lower() != str(pinned).lower():
                errors.append(
                    f"SHA-256 mismatch for {dst_rel} ({src}): expected {pinned}, got {digest}"
                )
            entries.append({
                "kind": kind,
                "src": str(src),
                "dst_rel": dst_rel,
                "is_dir": src.is_dir(),
                "sha256": digest,
                "pinned": bool(pinned),
            })

    for mod in manifest.get("server_mods", []):
        src = resolve_path(mod["src"], base_dir)
        if not src.is_dir():
            errors.append(f"Missing server_mod ({mod['name']}): {src}")

    if errors:
        raise RuntimeError("Manifest validation failed:\n  " + "\n  ".join(errors))
    return entries


def _snapshot_tree(root: Path, backup_root: Path, prefix: str) -> list[dict]:
    records: list[dict] = []
    if not root.exists():
        return records
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(root).as_posix()
        bkp = backup_root / prefix / rel
        _copy_retry(p, bkp)
        h = sha256_file(p)
        if sha256_file(bkp) != h:
            raise RuntimeError(f"Backup hash mismatch for {p}")
        records.append({
            "rel": rel,
            "backup": bkp.relative_to(backup_root).as_posix(),
            "sha256": h,
        })
    return records


def _record_file(path: Path, backup_root: Path, rel_key: str) -> dict:
    if not path.exists():
        return {"rel": rel_key, "existed": False, "backup": None, "sha256": None}
    bkp = backup_root / rel_key
    _copy_retry(path, bkp)
    h = sha256_file(path)
    if sha256_file(bkp) != h:
        raise RuntimeError(f"Backup hash mismatch for {path}")
    return {"rel": rel_key, "existed": True, "backup": rel_key, "sha256": h}


def _collect_server_db_names(data_dir: Path) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for prefix in DEFAULT_SERVER_DB_PREFIXES:
        for base in (prefix, f"{prefix}-wal", f"{prefix}-shm"):
            names.append(base)
            seen.add(base)
    if data_dir.exists():
        for prefix in DEFAULT_SERVER_DB_PREFIXES:
            for extra in sorted(data_dir.glob(f"{prefix}*")):
                if extra.is_file() and extra.name not in seen:
                    names.append(extra.name)
                    seen.add(extra.name)
    return names


def stage_hand_check(
    manifest: dict,
    state_dir: Path,
    base_dir: Path = ROOT,
    manage_junctions: bool = True,
) -> dict:
    """Back up target files + characters.db* with SHA-256, then stage manifest files."""
    state_file = state_dir / "state.json"
    if state_file.exists():
        raise RuntimeError(f"Existing state found at {state_file}; run --stop first")

    wt = resolve_path(manifest["server_worktree"], base_dir)
    client = resolve_path(manifest["client_dir"], base_dir)
    backup_root = state_dir / "backup"
    backup_root.mkdir(parents=True, exist_ok=True)

    client_file_recs: list[dict] = []
    client_dir_recs: dict[str, dict] = {}
    client_items: list[tuple[Path, str, bool]] = []

    for item in manifest.get("client_files", []):
        src = resolve_path(item["src"], base_dir)
        dst_rel = Path(item["dst_rel"]).as_posix()
        if not src.exists():
            if item.get("optional"):
                continue
            raise RuntimeError(f"Missing client_files src: {src}")
        dst = client / dst_rel
        if src.is_dir():
            client_dir_recs[dst_rel] = {
                "existed": dst.exists(),
                "files": _snapshot_tree(dst, backup_root, f"client/{dst_rel}"),
            }
            client_items.append((src, dst_rel, True))
        else:
            client_file_recs.append(
                _record_file(dst, backup_root, f"client/{dst_rel}")
            )
            client_items.append((src, dst_rel, False))

    version_txt = manifest.get("version_txt")
    if version_txt is not None:
        client_file_recs.append(
            _record_file(client / "version.txt", backup_root, "client/version.txt")
        )

    data_dir = wt / "data"
    server_db_names = _collect_server_db_names(data_dir)
    server_file_recs: list[dict] = [
        _record_file(data_dir / name, backup_root, f"server/data/{name}")
        for name in server_db_names
    ]
    server_file_recs.append(
        _record_file(data_dir / "stack.json", backup_root, "server/data/stack.json")
    )
    recorded_server_rels = {r["rel"] for r in server_file_recs}

    extra_server_items: list[tuple[Path, str]] = []
    for item in manifest.get("server_files", []):
        src = resolve_path(item["src"], base_dir)
        dst_rel = Path(item["dst_rel"]).as_posix()
        if not src.exists():
            if item.get("optional"):
                continue
            raise RuntimeError(f"Missing server_files src: {src}")
        rel_key = f"server/{dst_rel}"
        if rel_key not in recorded_server_rels:
            server_file_recs.append(
                _record_file(wt / dst_rel, backup_root, rel_key)
            )
            recorded_server_rels.add(rel_key)
        extra_server_items.append((src, dst_rel))

    junction_before = None
    server_mods_before: dict[str, str | None] = {}
    if manage_junctions:
        junction_before = _junction_target(wt / "Client")
        for mod in manifest.get("server_mods", []):
            server_mods_before[mod["name"]] = _junction_target(
                wt / "Mods/Binaries" / mod["name"]
            )

    state = {
        "name": manifest["name"],
        "client": str(client),
        "worktree": str(wt),
        "port_base": int(manifest.get("port_base", 0)),
        "manage_junctions": manage_junctions,
        "junction_before": junction_before,
        "server_mods": manifest.get("server_mods", []),
        "server_mods_before": server_mods_before,
        "client_files": client_file_recs,
        "client_dirs": client_dir_recs,
        "server_files": server_file_recs,
    }
    state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    # Stage client files/dirs.
    for src, dst_rel, is_dir in client_items:
        dst = client / dst_rel
        if is_dir:
            if dst.exists():
                _rmtree_retry(dst)
            shutil.copytree(src, dst)
        else:
            _copy_retry(src, dst)

    if version_txt is not None:
        (client / "version.txt").write_text(f"{version_txt}\n", encoding="utf-8")

    # Stage server files (clear stale SQLite WAL/SHM sidecars when replacing a .db).
    for src, dst_rel in extra_server_items:
        dst = wt / dst_rel
        if dst.suffix.lower() == ".db":
            for suffix in ("-wal", "-shm"):
                sidecar = dst.with_name(dst.name + suffix)
                if sidecar.exists():
                    _unlink_retry(sidecar)
        _copy_retry(src, dst)

    if manage_junctions:
        _set_junction(wt / "Client", client)
        for mod in manifest.get("server_mods", []):
            mod_src = resolve_path(mod["src"], base_dir)
            _set_junction(wt / "Mods/Binaries" / mod["name"], mod_src)

    return state


def restore_hand_check(
    state_dir: Path,
    base_dir: Path = ROOT,
) -> dict[str, int]:
    """Restore every backed-up file/dir, verify exact SHA-256, remove added files."""
    state_file = state_dir / "state.json"
    if not state_file.exists():
        raise RuntimeError(f"No state file found at {state_file}")

    state = json.loads(state_file.read_text(encoding="utf-8"))
    client = Path(state["client"])
    wt = Path(state["worktree"])
    backup_root = state_dir / "backup"
    run_artifacts = state_dir / "run-artifacts"
    verified = 0
    removed = 0

    for rec in state["client_files"]:
        rel_inside = rec["rel"].removeprefix("client/")
        dst = client / rel_inside
        if rec["existed"]:
            bkp = backup_root / rec["backup"]
            if not dst.exists() or sha256_file(dst) != rec["sha256"]:
                _copy_retry(bkp, dst)
            if sha256_file(dst) != rec["sha256"]:
                raise RuntimeError(f"Restore SHA-256 mismatch for {dst}")
            verified += 1
        elif dst.exists():
            _unlink_retry(dst)
            removed += 1

    for drel, info in state["client_dirs"].items():
        dpath = client / drel
        if not info["existed"]:
            if dpath.exists():
                _rmtree_retry(dpath)
                removed += 1
            continue
        expected_rels = {r["rel"] for r in info["files"]}
        if dpath.exists():
            for p in sorted(dpath.rglob("*"), reverse=True):
                if p.is_file():
                    rel = p.relative_to(dpath).as_posix()
                    if rel not in expected_rels:
                        _unlink_retry(p)
                        removed += 1
                elif p.is_dir():
                    try:
                        p.rmdir()
                    except OSError:
                        pass
        for rec in info["files"]:
            dst = dpath / rec["rel"]
            bkp = backup_root / rec["backup"]
            if not dst.exists() or sha256_file(dst) != rec["sha256"]:
                _copy_retry(bkp, dst)
            if sha256_file(dst) != rec["sha256"]:
                raise RuntimeError(f"Restore SHA-256 mismatch for {dst}")
            verified += 1

    data_dir = wt / "data"
    expected_server_rels = {rec["rel"] for rec in state["server_files"]}
    for prefix in DEFAULT_SERVER_DB_PREFIXES:
        if not data_dir.exists():
            break
        for extra in sorted(data_dir.glob(f"{prefix}*")):
            if not extra.is_file():
                continue
            rel = f"server/data/{extra.name}"
            if rel not in expected_server_rels:
                run_artifacts.mkdir(parents=True, exist_ok=True)
                dst_extra = run_artifacts / extra.name
                if dst_extra.exists():
                    dst_extra = run_artifacts / f"{extra.name}.{time.time_ns()}"
                shutil.move(str(extra), str(dst_extra))
                removed += 1

    for rec in state["server_files"]:
        rel_inside = rec["rel"].removeprefix("server/")
        dst = wt / rel_inside
        if rec["existed"]:
            bkp = backup_root / rec["backup"]
            if not dst.exists() or sha256_file(dst) != rec["sha256"]:
                _copy_retry(bkp, dst)
            if sha256_file(dst) != rec["sha256"]:
                raise RuntimeError(f"Restore SHA-256 mismatch for {dst}")
            verified += 1
        elif dst.exists():
            if dst.parent == data_dir:
                run_artifacts.mkdir(parents=True, exist_ok=True)
                dst_extra = run_artifacts / dst.name
                if dst_extra.exists():
                    dst_extra = run_artifacts / f"{dst.name}.{time.time_ns()}"
                shutil.move(str(dst), str(dst_extra))
            else:
                _unlink_retry(dst)
            removed += 1

    if state.get("manage_junctions", True):
        link = wt / "Client"
        _remove_junction_if_target(link, client)
        before = state.get("junction_before")
        if before and not os.path.lexists(link):
            _set_junction(link, Path(before))

        mods_before = state.get("server_mods_before", {})
        for mod in state.get("server_mods", []):
            mod_src = resolve_path(mod["src"], base_dir)
            srv_link = wt / "Mods/Binaries" / mod["name"]
            _remove_junction_if_target(srv_link, mod_src)
            prev = mods_before.get(mod["name"])
            if prev and not os.path.lexists(srv_link):
                _set_junction(srv_link, Path(prev))

    return {"verified": verified, "removed": removed}


def _assert_version_dll_unlocked(client: Path) -> None:
    vdll = client / "version.dll"
    if not vdll.exists():
        return
    try:
        with vdll.open("r+b"):
            pass
    except OSError as ex:
        raise RuntimeError(f"A game process is still holding {vdll}; close the game first.") from ex


def _assert_game_closed(client: Path) -> None:
    exe = str(client / "Game.patched.exe")
    subprocess.run(
        PS + [
            "-Command",
            "if (Get-Process Game.patched -ErrorAction SilentlyContinue | Where-Object Path -eq $env:HAND_GAME) "
            "{ throw 'Close the game first' }; exit 0",
        ],
        env=dict(os.environ, HAND_GAME=exe),
        check=True,
    )


def _stop_live(manifest: dict, state_dir: Path) -> None:
    wt = resolve_path(manifest["server_worktree"])
    client = resolve_path(manifest["client_dir"])
    owner = manifest["lock_owner"]
    holder = DEFAULT_LOCK.parent / "client-user.lock/owner.txt"
    live = PS + ["-File", "scripts/dev/live.ps1"]
    lock = PS + ["-File", str(DEFAULT_LOCK)]

    if DEFAULT_LOCK.is_file():
        if not holder.is_file() or not holder.read_text(encoding="utf-8-sig").startswith(f"{owner} since "):
            raise RuntimeError(f"No client lock held by {owner} at {holder}")

    if (state_dir / "launch").exists():
        if not _is_junction(wt / "Client") or (wt / "Client").resolve() != client.resolve():
            raise RuntimeError("Worktree Client junction changed. Check ownership before stopping.")
        subprocess.run(live + ["-Stop"], cwd=wt, check=True)
        time.sleep(5)
        (state_dir / "launch").unlink()

    _assert_version_dll_unlocked(client)
    if (state_dir / "state.json").exists():
        stats = restore_hand_check(state_dir)
        print(f"Restored and SHA-256 verified {stats['verified']} files (removed {stats['removed']} added files).")
        state_dir.rename(state_dir.with_name(f"{state_dir.name}-finished-{time.time_ns()}"))
    if DEFAULT_LOCK.is_file() and holder.parent.exists():
        subprocess.run(lock + ["release", "-Owner", owner], check=True)


def _print_summary(
    manifest: dict,
    entries: list[dict],
    stock_ports: list[int],
    busy_ports: list[int],
    patch_port: int | None,
    trace_env: dict[str, str],
) -> None:
    print(f"DRY RUN: {manifest['name']}")
    print(f"  server_worktree     : {resolve_path(manifest['server_worktree'])}")
    print(f"  client_dir          : {resolve_path(manifest['client_dir'])}")
    print(f"  state_dir           : {resolve_path(manifest['state_dir'])}")
    print(f"  port_base           : {manifest['port_base']} (stock ports {tuple(stock_ports)})")
    print(f"  busy/excluded ports : {busy_ports if busy_ports else 'none'}")
    if patch_port is not None:
        print(f"  Game_PATCH_URL      : http://127.0.0.1:{patch_port}/")
        print(f"  Game_PATCH_WEB_ROOT : http://127.0.0.1:{patch_port}/")
    if manifest.get("overlay_dir"):
        print(f"  overlay_dir         : {resolve_path(manifest['overlay_dir'])}")
    if trace_env:
        print(f"  trace_shadowplay    : {trace_env}")
    else:
        print("  trace_shadowplay    : disabled")
    print(f"  staged artifacts    : {len(entries)}")
    for e in entries:
        tag = "pinned" if e["pinned"] else "live"
        kind = "dir" if e["is_dir"] else "file"
        print(f"    [{tag} {kind}] {e['dst_rel']} = {e['sha256'][:16]}... ({e['src']})")
    if manifest.get("server_mods"):
        for mod in manifest["server_mods"]:
            print(f"    [mod] Mods/Binaries/{mod['name']} -> {resolve_path(mod['src'])}")


def validate_json_report(report_path: Path, label: str) -> dict:
    """Validate a matrix or catalog JSON report has status == 'PASS' and failed == 0."""
    if not report_path.is_file():
        raise RuntimeError(f"Missing {label} report: {report_path}")
    data = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid {label} report (expected JSON object): {report_path}")
    status = data.get("status")
    failed = data.get("failed")
    if status != "PASS" or not isinstance(failed, int) or isinstance(failed, bool) or failed != 0:
        raise RuntimeError(
            f"{label} report did not pass ({report_path}): status={status!r}, failed={failed!r}"
        )
    return data


def _parse_args(
    argv: list[str],
) -> tuple[Path, str, bool, bool, Path | None, Path | None]:
    if not argv:
        raise SystemExit(
            "Usage: verify-hand.py <manifest.json> [--start | --stop | --dry-run | --precheck] "
            "[--trace] [--allow-no-trace] [--matrix-report <path>] [--catalog-report <path>]"
        )
    manifest_path = Path(argv[0])
    action: str | None = None
    force_trace = False
    allow_no_trace = False
    matrix_report: Path | None = None
    catalog_report: Path | None = None
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in ("--start", "--stop", "--dry-run", "--precheck"):
            if action is not None and action != arg:
                raise SystemExit(f"Conflicting flags: {action} and {arg}")
            action = arg
        elif arg == "--trace":
            force_trace = True
        elif arg == "--allow-no-trace":
            allow_no_trace = True
        elif arg == "--matrix-report":
            i += 1
            if i >= len(argv):
                raise SystemExit("--matrix-report requires a path")
            matrix_report = Path(argv[i])
        elif arg == "--catalog-report":
            i += 1
            if i >= len(argv):
                raise SystemExit("--catalog-report requires a path")
            catalog_report = Path(argv[i])
        else:
            raise SystemExit(f"Unknown argument: {arg}")
        i += 1
    if action is None:
        raise SystemExit("Specify one of --dry-run, --precheck, --start, or --stop")
    return manifest_path, action, force_trace, allow_no_trace, matrix_report, catalog_report


def main(argv: list[str]) -> int:
    (
        manifest_path,
        action,
        force_trace,
        allow_no_trace,
        matrix_report,
        catalog_report,
    ) = _parse_args(argv)
    manifest = load_manifest(manifest_path)
    state_dir = resolve_path(manifest["state_dir"])
    port_base = int(manifest["port_base"])
    stock_ports = list(DEFAULT_STOCK_PORTS) if port_base == 0 else list(range(port_base, port_base + 5))
    require_trace = not allow_no_trace

    if action in ("--dry-run", "--precheck"):
        entries = validate_manifest(manifest, require_trace=require_trace)
        excluded = get_hyperv_excluded_ranges()
        busy = check_ports_free(stock_ports, excluded=excluded)
        patch_port = (
            pick_free_patch_port(excluded=excluded)
            if manifest.get("patch_port_auto", True)
            else manifest.get("patch_port")
        )
        trace_env = build_trace_env(manifest, force_trace=force_trace)
        _print_summary(manifest, entries, stock_ports, busy, patch_port, trace_env)

        report_errors: list[str] = []
        if action == "--precheck":
            for label, rpath in (("matrix", matrix_report), ("catalog", catalog_report)):
                if rpath is None:
                    continue
                try:
                    data = validate_json_report(rpath, label)
                    print(
                        f"  {label}_report       : PASS "
                        f"(passed={data.get('passed', '?')}, failed={data.get('failed')}, "
                        f"skipped={data.get('skipped', '?')}) ({rpath})"
                    )
                except RuntimeError as exc:
                    report_errors.append(str(exc))
                    print(f"  {label}_report       : FAIL ({exc})")

        if busy:
            print(f"FAIL: busy/excluded stock ports: {busy}")
            return 1
        if report_errors:
            print("FAIL: precheck report validation failed")
            return 1
        print("PASS")
        return 0

    if action == "--stop":
        _stop_live(manifest, state_dir)
        return 0

    # --start
    wt = resolve_path(manifest["server_worktree"])
    client = resolve_path(manifest["client_dir"])
    owner = manifest["lock_owner"]
    holder = DEFAULT_LOCK.parent / "client-user.lock/owner.txt"
    lock = PS + ["-File", str(DEFAULT_LOCK)]
    live = PS + ["-File", "scripts/dev/live.ps1"]

    if state_dir.exists() or (DEFAULT_LOCK.is_file() and holder.parent.exists()):
        raise RuntimeError("Finish the previous hand check with --stop first.")

    validate_manifest(manifest, require_trace=require_trace)
    excluded = get_hyperv_excluded_ranges()
    busy = check_ports_free(stock_ports, excluded=excluded)
    if busy:
        raise RuntimeError(f"Stock ports unavailable or excluded: {busy}")
    _assert_game_closed(client)
    _assert_version_dll_unlocked(client)

    patch_port = (
        pick_free_patch_port(excluded=excluded)
        if manifest.get("patch_port_auto", True)
        else manifest.get("patch_port")
    )

    state_dir.mkdir(parents=True)
    if DEFAULT_LOCK.is_file():
        try:
            subprocess.run(lock + ["take", "-Owner", owner, "-WaitMinutes", "1"], check=True)
        except subprocess.CalledProcessError:
            state_dir.rmdir()
            raise

    try:
        stage_hand_check(manifest, state_dir)
        (state_dir / "launch").touch()
        env = build_launch_env(manifest, patch_port=patch_port, force_trace=force_trace)
        subprocess.run(live + ["-PortBase", str(port_base)], cwd=wt, env=env, check=True)
        print(f"Started {manifest['name']} on -PortBase {port_base} (patch web {patch_port}).")
        if env.get("LECE_TRACE") == "1":
            print(f"Trace ShadowPlay enabled (ring={env['LECE_TRACE_RING_SEC']}s, dump_vk={env['LECE_TRACE_DUMP_VK']}).")
        print(f"Stop with: python {Path(__file__).name} {manifest_path} --stop")
        return 0
    except Exception:
        print("Startup failed. Restoring now.")
        _stop_live(manifest, state_dir)
        raise


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
