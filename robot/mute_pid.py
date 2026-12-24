"""Mute (or unmute) all Windows WASAPI render audio sessions for a given PID.

Zero external dependencies (pure ctypes + Windows Core Audio COM). Silences both
PoE's own FMOD engine and native audio hooks so robot clients never play into
the user's speakers or headset.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import re
import sys
import threading
import time
import uuid


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        u = uuid.UUID(s)
        d4 = (ctypes.c_ubyte * 8)(*u.bytes[8:])
        return cls(u.time_low, u.time_mid, u.time_hi_version, d4)


CLSID_MMDeviceEnumerator = GUID.from_str("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDeviceEnumerator = GUID.from_str("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_IAudioSessionManager2 = GUID.from_str("{77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F}")
IID_IAudioSessionControl2 = GUID.from_str("{BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D}")
IID_ISimpleAudioVolume = GUID.from_str("{87CE5498-68D6-44E5-9215-6DA47EF883D8}")

CLSCTX_ALL = 23
ERENDER = 0
DEVICE_STATE_ACTIVE = 1
_DEFAULT_AGENT_RE = r"LocalExile Client [A-Z0-9_-]+\\PathOfExile"
_VIRTUAL_CABLE_SUBSTR = "cable input"
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wt.DWORD)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wt.WORD),
        ("r1", wt.WORD),
        ("r2", wt.WORD),
        ("r3", wt.WORD),
        ("pwszVal", ctypes.c_wchar_p),
        ("pad", ctypes.c_uint64),
    ]


_PKEY_FRIENDLY_NAME = _PROPERTYKEY(GUID.from_str("{A45C254E-DF1C-4EFD-8020-67D146A850E0}"), 14)


def _device_friendly_name(dev_ptr: ctypes.c_void_p) -> str:
    ps = ctypes.c_void_p()
    try:
        # IMMDevice::OpenPropertyStore (vtbl[4], STGM_READ=0)
        if _vtbl_call(dev_ptr, 4, ctypes.c_long, (wt.DWORD, ctypes.POINTER(ctypes.c_void_p)), 0, ctypes.byref(ps)) != 0 or not ps.value:
            return ""
        pv = _PROPVARIANT()
        # IPropertyStore::GetValue (vtbl[5])
        if _vtbl_call(ps, 5, ctypes.c_long, (ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT)), ctypes.byref(_PKEY_FRIENDLY_NAME), ctypes.byref(pv)) != 0:
            return ""
        name = pv.pwszVal or ""
        try:
            ctypes.OleDLL("ole32").PropVariantClear(ctypes.byref(pv))
        except Exception:
            pass
        return name
    finally:
        _release(ps)


def _vtbl_call(ptr: ctypes.c_void_p, idx: int, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
    return fn(ptr, *args)


def _release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        _vtbl_call(ptr, 2, wt.ULONG, ())


def _pid_alive(pid: int) -> bool:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return False
    try:
        code = wt.DWORD(0)
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == _STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _mute_matching(match_fn, mute: bool = True) -> int:
    """Set mute state on every active render audio session where match_fn(pid, sid) is True."""
    ole32 = ctypes.OleDLL("ole32")
    hr_init = ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    need_uninit = hr_init in (0, 1)
    updated = 0
    enum_ptr = ctypes.c_void_p()
    coll_ptr = ctypes.c_void_p()
    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(CLSID_MMDeviceEnumerator),
            None,
            CLSCTX_ALL,
            ctypes.byref(IID_IMMDeviceEnumerator),
            ctypes.byref(enum_ptr),
        )
        if hr != 0 or not enum_ptr.value:
            return 0
        # IMMDeviceEnumerator::EnumAudioEndpoints (vtbl[3])
        hr = _vtbl_call(
            enum_ptr, 3, ctypes.c_long,
            (wt.UINT, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)),
            ERENDER, DEVICE_STATE_ACTIVE, ctypes.byref(coll_ptr),
        )
        if hr != 0 or not coll_ptr.value:
            return 0
        dev_count = wt.UINT(0)
        _vtbl_call(coll_ptr, 3, ctypes.c_long, (ctypes.POINTER(wt.UINT),), ctypes.byref(dev_count))
        for di in range(dev_count.value):
            dev_ptr = ctypes.c_void_p()
            mgr_ptr = ctypes.c_void_p()
            sess_enum = ctypes.c_void_p()
            try:
                if _vtbl_call(coll_ptr, 4, ctypes.c_long, (wt.UINT, ctypes.POINTER(ctypes.c_void_p)), di, ctypes.byref(dev_ptr)) != 0:
                    continue
                # Never mute virtual cable (CABLE Input): robot audio checks capture from it silently.
                if _VIRTUAL_CABLE_SUBSTR in _device_friendly_name(dev_ptr).lower():
                    continue
                # IMMDevice::Activate (vtbl[3])
                if _vtbl_call(
                    dev_ptr, 3, ctypes.c_long,
                    (ctypes.POINTER(GUID), wt.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                    ctypes.byref(IID_IAudioSessionManager2), CLSCTX_ALL, None, ctypes.byref(mgr_ptr),
                ) != 0 or not mgr_ptr.value:
                    continue
                # IAudioSessionManager2::GetSessionEnumerator (vtbl[5])
                if _vtbl_call(mgr_ptr, 5, ctypes.c_long, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(sess_enum)) != 0 or not sess_enum.value:
                    continue
                scount = ctypes.c_int(0)
                _vtbl_call(sess_enum, 3, ctypes.c_long, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(scount))
                for si in range(scount.value):
                    ctrl = ctypes.c_void_p()
                    ctrl2 = ctypes.c_void_p()
                    vol = ctypes.c_void_p()
                    try:
                        if _vtbl_call(sess_enum, 4, ctypes.c_long, (ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)), si, ctypes.byref(ctrl)) != 0 or not ctrl.value:
                            continue
                        # QueryInterface for IAudioSessionControl2 (vtbl[0])
                        if _vtbl_call(ctrl, 0, ctypes.c_long, (ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)), ctypes.byref(IID_IAudioSessionControl2), ctypes.byref(ctrl2)) != 0 or not ctrl2.value:
                            continue
                        spid = wt.DWORD(0)
                        # IAudioSessionControl2::GetProcessId (vtbl[14])
                        if _vtbl_call(ctrl2, 14, ctypes.c_long, (ctypes.POINTER(wt.DWORD),), ctypes.byref(spid)) != 0:
                            continue
                        sid_ptr = ctypes.c_wchar_p()
                        sid = ""
                        if _vtbl_call(ctrl2, 12, ctypes.c_long, (ctypes.POINTER(ctypes.c_wchar_p),), ctypes.byref(sid_ptr)) == 0 and sid_ptr.value:
                            sid = sid_ptr.value
                            ole32.CoTaskMemFree(sid_ptr)
                        if not match_fn(spid.value, sid):
                            continue
                        # QueryInterface for ISimpleAudioVolume (vtbl[0])
                        if _vtbl_call(ctrl, 0, ctypes.c_long, (ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)), ctypes.byref(IID_ISimpleAudioVolume), ctypes.byref(vol)) != 0 or not vol.value:
                            continue
                        cur_mute = wt.BOOL(0)
                        if _vtbl_call(vol, 6, ctypes.c_long, (ctypes.POINTER(wt.BOOL),), ctypes.byref(cur_mute)) == 0 and bool(cur_mute.value) == bool(mute):
                            continue
                        # ISimpleAudioVolume::SetMute (vtbl[5])
                        if _vtbl_call(vol, 5, ctypes.c_long, (wt.BOOL, ctypes.c_void_p), int(bool(mute)), None) == 0:
                            updated += 1
                    finally:
                        _release(vol)
                        _release(ctrl2)
                        _release(ctrl)
            finally:
                _release(sess_enum)
                _release(mgr_ptr)
                _release(dev_ptr)
    finally:
        _release(coll_ptr)
        _release(enum_ptr)
        if need_uninit:
            ole32.CoUninitialize()
    return updated


def mute_process(pid: int, mute: bool = True) -> int:
    """Set mute state on every active render audio session owned by `pid`."""
    return _mute_matching(lambda spid, _sid: spid == pid, mute=mute)


def mute_agent_clients(mute: bool = True, pattern: str | None = None) -> int:
    """Mute active WASAPI sessions matching `pattern` (or ROBOT_MUTE_PATH_REGEX / default agent pattern)."""
    rx = re.compile(pattern or os.environ.get("ROBOT_MUTE_PATH_REGEX") or _DEFAULT_AGENT_RE, re.IGNORECASE)
    return _mute_matching(lambda _spid, sid: bool(rx.search(sid)), mute=mute)


def start_mute_guard(pid: int, interval: float = 0.25) -> threading.Thread:
    """Daemon thread that mutes any WASAPI session created by `pid` (startup + late audio init)."""
    def _loop() -> None:
        while _pid_alive(pid):
            try:
                mute_process(pid, True)
            except Exception:
                pass
            time.sleep(interval)

    t = threading.Thread(target=_loop, name=f"mute-guard-{pid}", daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--watch-agents":
        interval = float(sys.argv[2]) if len(sys.argv) > 2 else 0.25
        while True:
            try:
                n = mute_agent_clients(True)
                if n:
                    print(f"[mute-watch] muted {n} agent client audio session(s)", flush=True)
            except Exception as exc:
                print(f"[mute-watch] error: {exc}", file=sys.stderr, flush=True)
            time.sleep(interval)
    if len(sys.argv) < 2:
        print("usage: mute_pid.py <pid> [0|1] | mute_pid.py --watch-agents [interval]", file=sys.stderr)
        sys.exit(2)
    target_pid = int(sys.argv[1])
    do_mute = bool(int(sys.argv[2])) if len(sys.argv) > 2 else True
    n = mute_process(target_pid, do_mute)
    print(f"pid={target_pid} mute={do_mute} sessions_updated={n}")
