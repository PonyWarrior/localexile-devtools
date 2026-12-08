"""Make a background robot client believe it has the keyboard focus, so posted WM_CHAR reaches its text boxes.
The window is never really activated: GetForegroundWindow / GetActiveWindow / GetFocus answer the game's own main
window inside the game process only; then a posted WM_ACTIVATEAPP(TRUE) runs the client's "Gained focus" path.
usage: fakefocus.py <pid> <hwnd>   (the session stays attached until the process exits; run it in the background)"""
import sys, time

JS = """
const hwnd = ptr('%s');
const u = Process.getModuleByName('user32.dll');
for (const api of ['GetForegroundWindow', 'GetActiveWindow', 'GetFocus']) {
  const f = u.findExportByName(api);
  if (f) try { Interceptor.replace(f, new NativeCallback(() => hwnd, 'pointer', [])); } catch (e) { send('kept: ' + api); }
}
send('ok');
"""


def purge_stale(minutes=30):
    # frida unpacks its ~60 MB agent into %TEMP%\frida-<hash> on every attach and never removes it when the robot is
    # killed: left alone, repeated runs fill the system drive. A folder is renamed before it is deleted: Windows refuses
    # to rename a folder with an open or loaded file in it, so a folder still in use is skipped whole.
    import os, shutil, tempfile
    cut = time.time() - minutes * 60
    try:
        entries = list(os.scandir(tempfile.gettempdir()))
    except OSError:
        return
    for e in entries:
        if not e.name.startswith("frida-"):
            continue
        try:
            if not e.is_dir(follow_symlinks=False):
                continue
            path = e.path
            if not e.name.endswith(".stale"):  # a *.stale folder is left from an interrupted purge: already renamed
                if e.stat().st_mtime >= cut:
                    continue
                path += ".stale"
                os.rename(e.path, path)
        except OSError:  # in use, or another robot purged it first: cleanup must never break attach
            continue
        shutil.rmtree(path, ignore_errors=True)


def attach(pid, hwnd):
    import frida  # here, not at the top: robot.py self-test imports this module for purge_stale without frida
    purge_stale()
    s = frida.attach(int(pid))
    sc = s.create_script(JS % hex(int(hwnd)))
    got = []
    sc.on("message", lambda m, d: got.append(m))
    sc.load()
    return s, sc, got


if __name__ == "__main__":
    s, sc, got = attach(sys.argv[1], sys.argv[2])
    print("fake focus", got, flush=True)
    while True:
        time.sleep(5)
