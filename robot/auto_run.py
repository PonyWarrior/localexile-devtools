"""Run a robot scenario: start servers + background client, log in, run STEPS, stop everything.
usage: auto_run.py -h | <scenario> [--owner <task>] [--variant on|off] [--only N[,M...]] [--keep-going]
       --owner (or env ROBOT_LOCK_OWNER), multi-client mode only: the -Owner that holds the client-lock.ps1 lock of
       <checkout>\\Client; without it nothing runs. stop() only ever stops what this run started.
       auto_run.py <scenario> --ab [--serial] (variant on and off at once when each has its own checkout, else one
                                               after another; compares the two reports)
Exit 0 all passed, 1 a step failed, 3 the client crashed, 2 setup failed or bad arguments.
A scenario is scenarios/<name>.py with:
  STEPS = [dict(name=..., do=f(r, v) | None, check=f(r, v) -> truthy (may raise), timeout=s, shot=bool, optional=bool,
                expect_off=bool)]   check runs again until it passes or timeout; a variant V other than "on"
                                    expects steps with expect_V=False to FAIL (e.g. "off": the feature is disabled)
  VARIANTS = ["off", ...]           optional, what --ab runs after "on"
  PARALLEL = False                  optional: --ab never overlaps variants (e.g. prepare edits shared client files)
  prepare(r, v)                     optional, before the stack starts (r.checkout is set)
  setup(r, v), teardown(r, v)       optional, around the steps (teardown restores the character)
  finish(r, v)                      optional, after the stack stopped (also after a failed setup)
  CHARACTER = "Name"                optional (default [game] character in devtools.toml)
  CHECKOUT = path | {"on": path, "off": path}   optional (default robot.DEFAULT_CHECKOUT); for a core fix "off" is
                                                 a worktree of origin/main; env ROBOT_CHECKOUT_ON / ROBOT_CHECKOUT_OFF
                                                 (ROBOT_CHECKOUT_<VARIANT>) overrides it without editing the scenario
Reports and screenshots go to [robot] runs_dir/<time>-<scenario>-<variant>/ (report.json, run.log, NN-step.png/.jpg).
"""
import importlib.util, json, os, subprocess, sys, time
from datetime import datetime
from pathlib import Path
from robot import HERE, LOCK_DIR, RUNS, Robot, RobotError, Crash


def load(name):
    p = HERE / "scenarios" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def run(name, variant="on", only=None, keep_going=False):
    sc = load(name)
    run_dir = RUNS / f"{datetime.now():%Y%m%d-%H%M%S}-{name}-{variant}"
    run_dir.mkdir(parents=True)
    lines = []

    def log(*a):
        s = " ".join(str(x) for x in a)
        print(s, flush=True)
        lines.append(s)

    checkout = getattr(sc, "CHECKOUT", {}).get(variant) if isinstance(getattr(sc, "CHECKOUT", None), dict) else getattr(sc, "CHECKOUT", None)
    checkout = os.environ.get(f"ROBOT_CHECKOUT_{variant.upper()}") or checkout
    try:
        r = Robot(**({"checkout": checkout} if checkout else {}), run_dir=run_dir, log=log)
    except Exception as e:  # still write report.json, or the monitor shows this run as in progress
        log("SETUP FAILED", repr(e))
        (run_dir / "report.json").write_text(json.dumps({"scenario": name, "variant": variant,
                                                         "result": "setup failed: " + repr(e)}, indent=1))
        return 2, {"result": "setup failed: " + repr(e)}, run_dir
    # Record which code ran, so a report can prove a passing run of a given commit.
    head = subprocess.run(["git", "-C", str(r.checkout), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = bool(subprocess.run(["git", "-C", str(r.checkout), "status", "--porcelain", "--untracked-files=no"],
                                capture_output=True, text=True).stdout.strip())
    report = {"scenario": name, "variant": variant, "checkout": str(r.checkout), "commit": head, "dirty": dirty,
              "steps": [], "result": None}
    code = 0
    owned = False  # finish() only after this run passed the lock and stack checks (it restores client/checkout files)
    try:
        try:
            t_setup = time.monotonic()
            r.preflight()  # lock owner + no stack on the checkout, before prepare() edits anything
            owned = True
            if hasattr(sc, "prepare"):  # before the stack starts, e.g. a mod off from login on
                sc.prepare(r, variant)
            r.full_render = getattr(sc, "FULL_RENDER", False)
            r.start()
            report["render_ms"] = r.render_ms
            r.login(getattr(sc, "CHARACTER", None))
            if hasattr(sc, "setup"):
                sc.setup(r, variant)
            report["setup_s"] = round(time.monotonic() - t_setup, 1)
        except Exception as e:
            log("SETUP FAILED", repr(e))
            report["result"] = "setup failed: " + repr(e)
            if not isinstance(e, Crash):
                r.overlay_diagnostics()
            return 3 if isinstance(e, Crash) else 2, report, run_dir
        for i, st in enumerate(sc.STEPS, 1):
            if only and i not in only:
                continue
            t0 = time.time()
            rec = {"n": i, "name": st["name"], "ok": False, "ms": 0, "detail": ""}
            try:
                r.mark()
                if st.get("do"):
                    st["do"](r, variant)
                end = t0 + st.get("timeout", 15)
                last = None
                while True:
                    try:
                        res = st["check"](r, variant) if st.get("check") else True
                        if res:
                            rec["detail"] = str(res)[:300]
                            break
                        last = "check returned " + repr(res)
                    except Crash:
                        raise
                    except Exception as e:
                        last = repr(e)
                    if time.time() > end:
                        raise RobotError(last or "timeout")
                    time.sleep(0.5)
                rec["ok"] = True
            except Crash as e:
                rec["detail"] = repr(e)
                code = 3
            except Exception as e:
                rec["detail"] = repr(e)[:500]
            rec["ms"] = round((time.time() - t0) * 1000)
            want = not (variant != "on" and st.get(f"expect_{variant}") is False)
            rec["pass"] = rec["ok"] == want
            if st.get("shot") or not rec["pass"]:
                try:
                    rec["shot"] = str(r.save(r.shot(), f"{i:02d}-{st['name'].replace(' ', '_')[:40]}"))
                except Exception as e:
                    rec["shot"] = "shot failed: " + repr(e)
            report["steps"].append(rec)
            log(f"{'PASS' if rec['pass'] else 'FAIL'} {i:2d} {st['name']} ({rec['ms']} ms) {rec['detail'][:160]}")
            if code == 3:
                break
            if not rec["pass"]:
                code = 1
                if not st.get("optional") and not keep_going:
                    break
        if code == 1:
            r.overlay_diagnostics()  # overlay mod only: its results/drift/packets, next to the shots (never proof)
        if hasattr(sc, "teardown") and code != 3:
            try:
                sc.teardown(r, variant)
            except Exception as e:
                log("teardown failed", repr(e))
    finally:
        try:
            r.stop()  # a no-op unless r.start() launched something
        except Exception as e:
            owned = False
            code = max(code, 1)
            report["result"] = "shutdown failed: " + repr(e)
            log(report["result"], "restoration skipped, keep the lock for recovery")
        if owned and hasattr(sc, "finish"):  # after the stack stopped, e.g. put back a seeded database
            try:
                sc.finish(r, variant)
            except Exception as e:
                log("FINISH FAILED", repr(e))
                code = max(code, 1)
        report["result"] = report["result"] or {0: "pass", 1: "fail", 3: "crash"}[code]
        (run_dir / "report.json").write_text(json.dumps(report, indent=1))
        (run_dir / "run.log").write_text("\n".join(lines))
        log("result:", report["result"], "->", run_dir)
    return code, report, run_dir


def main():
    a = sys.argv[1:]
    if {"-h", "--help"} & set(a):
        print(__doc__)
        return
    flags, valued, i = {"--keep-going", "--ab", "--serial"}, {"--owner", "--only", "--variant"}, 1
    while i < len(a) and (a[i] in flags or a[i] in valued and i + 1 < len(a) and not a[i + 1].startswith("-")):
        i += 2 if a[i] in valued else 1
    if not a or a[0].startswith("-") or i < len(a) or (  # a typo such as --keepgoing must not run
            "--only" in a and not all(x.strip().isdigit() for x in a[a.index("--only") + 1].split(","))):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    name = a[0]
    paused = LOCK_DIR / "robots-paused.flag"  # the same flag client-lock.ps1 honours: no robot run starts meanwhile
    if paused.exists():
        print(f"robots paused ({paused}): {paused.read_text(errors='replace').strip()}", file=sys.stderr)
        sys.exit(2)
    if "--owner" in a:  # the -Owner of the client lock; --ab child runs inherit it through the environment
        os.environ["ROBOT_LOCK_OWNER"] = a[a.index("--owner") + 1]
    only = set(map(int, a[a.index("--only") + 1].split(","))) if "--only" in a else None
    keep = "--keep-going" in a
    if "--ab" in a:  # "on" and each of the scenario's VARIANTS (default ["off"])
        sc = load(name)
        variants = ["on"] + list(getattr(sc, "VARIANTS", ["off"]))
        co = getattr(sc, "CHECKOUT", None)
        where = lambda v: str(co.get(v) if isinstance(co, dict) else co).lower()
        serial = "--serial" in a or not getattr(sc, "PARALLEL", True) or len({where(v) for v in variants}) < len(variants)
        # every variant gets its own process: Robot imports client_control from its checkout, and one Python
        # process would reuse the first variant's copy for the next variant's checkout
        extra = [x for x in a[1:] if x not in ("--ab", "--serial")]
        # UTF-8 both ways: a pipe would otherwise use the ANSI code page on Windows before Python 3.15 (OCR, game text)
        start = lambda v: subprocess.Popen([sys.executable, __file__, name, "--variant", v, *extra], cwd=HERE,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8",
                                           errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        sys.stdout.reconfigure(errors="replace")  # the children's lines may hold text the parent's code page lacks
        # serial: a checkout has one data folder and one robot session, so variants sharing it run one after another
        procs = {} if serial else {v: start(v) for v in variants}
        codes, results = [], []
        try:
            for v in variants:
                p = procs[v] = procs.get(v) or start(v)
                res = []
                for l in p.stdout:  # live for serial; parallel ones print as each is read
                    print(f"[{v}] {l.rstrip()}", flush=True)
                    if l.startswith("result:"):
                        res.append(l.rstrip())
                p.wait()
                codes.append(p.returncode); results.append(f"{v} {res[-1][8:] if res else 'exit ' + str(p.returncode)}")
                if serial and (not res or res[-1].startswith("result: shutdown failed:")):
                    print("Stopping serial A/B because shutdown was not confirmed.", flush=True)
                    codes.append(1)
                    break
        except BaseException:  # Ctrl+C reached the children too: keep their pipes open until their cleanup is done
            for v, p in procs.items():
                for l in p.stdout:
                    try:
                        print(f"[{v}] {l.rstrip()}", flush=True)
                    except OSError:  # our own stdout may be what failed: keep draining regardless
                        pass
                p.wait()
            raise
        print("A/B:", " / ".join(results))
        sys.exit(max(codes))
    variant = a[a.index("--variant") + 1] if "--variant" in a else "on"
    sys.exit(run(name, variant, only, keep)[0])


if __name__ == "__main__":
    main()
