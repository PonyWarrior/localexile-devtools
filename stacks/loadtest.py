r"""How many full stacks (servers + drawn robot client logged in as the [game] character) this machine runs at once.

python loadtest.py [--max N] [--settle 60] [--fps-floor 20]      (start stacks/monitor.py first)
Instance i runs in git worktree <[loadtest] worktree_root>/lt-<i> (default: <checkout>-loadtest next to [core] checkout;
made on first use: detached at origin/main, a Client junction to the checkout's client, Mods/data/Config copied).
Adds one instance at a time (hold.py), lets it settle, then samples monitor.py's /api/state for --settle s. Stops at
the first failed start, crash, client below --fps-floor (mean of its samples), commit charge above 90 %, RAM or VRAM
above 92 %, or --max. Then stops every instance it started. Robot clients run at [robot] fps (env ROBOT_FPS).
Every instance shares the one client folder, so this refuses to run in multi-client mode ([clients] lock = true).
Results: <[loadtest] out_dir>/<time>/result.json and log.txt. Size [robot] max_agent_stacks from the verdict (the
instances themselves ignore that cap: ROBOT_MAX_AGENT_STACKS=0). The fps floor needs [monitor] presentmon; without it
fps is unknown and only crashes, commit charge, RAM and VRAM end the run.
Needs an `origin` remote with a `main` branch. The lt-NN worktrees stay for the next run; remove one only with
worktree/remove.ps1 -Path <wt> (it unlinks the Client junction first; never git worktree remove / Remove-Item -Recurse).
"""
import argparse, json, os, subprocess, sys, time, urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import devtools_config

CFG = devtools_config.load()
MAIN = CFG["core"]["checkout"]
WT_ROOT = CFG["loadtest"]["worktree_root"] or (MAIN.parent / f"{MAIN.name}-loadtest" if MAIN else None)
OUT = CFG["loadtest"]["out_dir"] / datetime.now().strftime("%Y%m%d-%H%M%S")
HOLD = Path(__file__).resolve().parent / "hold.py"
MONITOR = f"http://127.0.0.1:{CFG['monitor']['port']}/api/state"


def log(*a):
    line = datetime.now().strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    with open(OUT / "log.txt", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def sh(*cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace")
    if r.returncode >= 8 or (r.returncode and cmd[0] != "robocopy"):
        raise RuntimeError(f"{cmd[:4]} -> {r.returncode}: {(r.stdout + r.stderr)[-400:]}")
    return r.stdout


def worktree(i):
    wt = WT_ROOT / f"lt-{i:02d}"
    if (wt / "scripts" / "dev" / "live.ps1").exists():
        return wt
    log(f"creating {wt}")
    sh("git", "-C", str(MAIN), "worktree", "add", "--detach", str(wt), "origin/main")
    sh("cmd", "/c", "mklink", "/J", str(wt / "Client"), str(MAIN / "Client"))
    quiet = ("/NFL", "/NDL", "/NJH", "/NJS", "/NP")
    if (MAIN / "Mods").exists():
        sh("robocopy", str(MAIN / "Mods"), str(wt / "Mods"), "/E", "/XJ", *quiet)
    # /XJ: never follow junctions (data\clients\* link into the client: copying through them copies the game)
    sh("robocopy", str(MAIN / "data"), str(wt / "data"), "/E", "/XJ", "/XD", str(MAIN / "data" / "clients"),
       str(MAIN / "data" / "walkability"), str(MAIN / "data" / "schema"), "/XF", "stack.json", *quiet)
    if (MAIN / "Config").exists():
        sh("robocopy", str(MAIN / "Config"), str(wt / "Config"), "/E", "/XJ", *quiet)
    return wt


def state():
    return json.load(urllib.request.urlopen(MONITOR, timeout=10))


def snapshot(s, pids):
    m = s["machine"]
    clients = {p["pid"]: p for c in s["checkouts"] for p in c["processes"] if p["kind"] == "client"}
    servers = [p for c in s["checkouts"] for p in c["processes"] if p["kind"] == "server"]
    return {"cpu": m["cpu"], "ramUsedMb": m["ramUsedMb"], "ramTotalMb": m["ramTotalMb"],
            "commitUsedMb": m["commitUsedMb"], "commitLimitMb": m["commitLimitMb"],
            "vramUsedMb": (m["gpu"] or {}).get("usedMb"), "vramTotalMb": (m["gpu"] or {}).get("totalMb"),
            "gpuUtil": (m["gpu"] or {}).get("util"),
            "fps": {pid: clients[pid]["fps"] if pid in clients else None for pid in pids},
            "clientWsMb": sum(clients[p]["wsMb"] for p in pids if p in clients),
            "serverWsMb": sum(p["wsMb"] for p in servers), "serverCpu": sum(p["cpu"] for p in servers)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max", type=int, default=int(CFG["loadtest"]["max"]))
    ap.add_argument("--settle", type=int, default=60)
    ap.add_argument("--fps-floor", type=float, default=20)
    a = ap.parse_args()
    devtools_config.need(MAIN, "[core] checkout")
    if CFG["clients"]["lock"]:
        sys.exit("loadtest runs every instance on the one client of [core] checkout: not in multi-client mode")
    OUT.mkdir(parents=True, exist_ok=True)
    s0 = state()  # the monitor must be running
    if not CFG["monitor"]["presentmon"]:
        print("warning: [monitor] presentmon is not set: client fps is unknown, the --fps-floor check is skipped", flush=True)
    already = sum(1 for c in s0["checkouts"] if any(p["kind"] == "server" for p in c["processes"]))
    if already:
        print(f"note: {already} stack(s) already run; they count in the load but not in the instance numbers", flush=True)
    holds, pids, steps, verdict = [], [], [], None
    try:
        for i in range(1, a.max + 1):
            wt = worktree(i)
            t0 = time.time()
            with open(OUT / f"hold-{i:02d}.log", "w", encoding="utf-8") as errf:
                h = subprocess.Popen([sys.executable, str(HOLD), str(wt)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=errf, text=True, env=dict(os.environ, ROBOT_MAX_AGENT_STACKS="0"))
            holds.append((wt, h))
            line = h.stdout.readline().strip()
            if not line.startswith("READY"):
                verdict = f"instance {i} did not start: {line or 'hold.py exited'}"
                break
            pids.append(int(line.split()[1]))
            log(f"instance {i} ready in {time.time() - t0:.0f} s (client {pids[-1]})")
            time.sleep(10)
            samples = []
            for _ in range(max(1, a.settle // 2)):
                samples.append(snapshot(state(), pids))
                time.sleep(2)
            fps = {p: [s["fps"][p] for s in samples if s["fps"][p] is not None] for p in pids}
            mean = {p: round(sum(v) / len(v), 1) if v else None for p, v in fps.items()}  # None: no fps samples
            last = samples[-1]
            step = {"instances": i, "startS": round(time.time() - t0), "fpsMean": mean,
                    "cpuMean": round(sum(s["cpu"] for s in samples) / len(samples), 1),
                    "ramUsedMb": last["ramUsedMb"], "ramTotalMb": last["ramTotalMb"],
                    "commitUsedMb": max(s["commitUsedMb"] for s in samples), "commitLimitMb": last["commitLimitMb"],
                    "vramUsedMb": last["vramUsedMb"], "vramTotalMb": last["vramTotalMb"],
                    "gpuUtilMean": round(sum(s["gpuUtil"] or 0 for s in samples) / len(samples), 1),
                    "clientWsMb": last["clientWsMb"], "serverWsMb": last["serverWsMb"], "serverCpu": round(last["serverCpu"], 1)}
            steps.append(step)
            known = [v for v in mean.values() if v is not None]
            fpsline = f"fps min {min(known)} mean {sum(known) / len(known):.1f}" if known else "fps unknown"
            log(f"{i} stacks: {fpsline}, cpu {step['cpuMean']} %, "
                f"ram {step['ramUsedMb'] / 1024:.1f}/{step['ramTotalMb'] / 1024:.0f} GB, "
                f"commit {step['commitUsedMb'] / 1024:.1f}/{step['commitLimitMb'] / 1024:.0f} GB, vram {(step['vramUsedMb'] or 0) / 1024:.1f} GB, "
                f"gpu {step['gpuUtilMean']} %")
            dead = [n for n, (_, x) in enumerate(holds, 1) if x.poll() is not None]
            if dead:
                verdict = f"instance(s) {dead} ended (crash?) at {i} stacks"
            elif known and min(known) < a.fps_floor:
                verdict = f"a client fell below {a.fps_floor} fps at {i} stacks"
            elif step["commitUsedMb"] > 0.90 * step["commitLimitMb"]:
                verdict = f"commit charge above 90 % at {i} stacks"
            elif step["ramUsedMb"] > 0.92 * step["ramTotalMb"]:
                verdict = f"RAM above 92 % at {i} stacks"
            elif step["vramUsedMb"] and step["vramUsedMb"] > 0.92 * step["vramTotalMb"]:
                verdict = f"VRAM above 92 % at {i} stacks"
            if verdict:
                break
        else:
            verdict = f"reached --max {a.max} without a limit"
    except KeyboardInterrupt:
        verdict = "interrupted"
    finally:
        failures = []
        for wt, h in holds:  # each hold.py stops only what it started
            try:
                h.stdin.close()
            except OSError as e:
                failures.append(f"{wt}: could not signal hold.py: {e}")
        for wt, h in holds:
            try:
                code = h.wait(timeout=90)
                if code:
                    failures.append(f"{wt}: hold.py exit {code}, shutdown unconfirmed")
            except subprocess.TimeoutExpired:
                failures.append(f"{wt}: hold.py did not stop in 90 s, its stack may still run")
                try:
                    h.kill()
                    h.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired) as e:
                    failures.append(f"{wt}: could not confirm hold.py exit: {e}")
            except OSError as e:
                failures.append(f"{wt}: could not wait for hold.py: {e}")
        load_verdict = verdict
        if failures:
            for failure in failures:
                log(failure)
            log("load verdict before shutdown:", verdict)
            verdict = "shutdown failed"
        else:
            log("stopped", len(holds), "instance(s)")
        log("verdict:", verdict)
        (OUT / "result.json").write_text(json.dumps({"verdict": verdict, "loadVerdict": load_verdict,
                                                     "steps": steps, "args": vars(a),
                                                     "shutdownFailures": failures, "stacksAlreadyRunning": already}, indent=1))
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
