"""Settings shared by every tool in this repo.

Read from devtools.toml at the repo root (copy devtools.example.toml), or from the file named by env
LOCALEXILE_DEVTOOLS_CONFIG. Missing keys take the defaults below; relative paths are relative to the config file.
  python devtools_config.py           print the effective settings
  python devtools_config.py --json    the same as JSON (used by the PowerShell scripts; the password is masked)
  python devtools_config.py --check   check your settings: checkout, client, account, agent clients
  python devtools_config.py --self-check   offline test of this module
"""
import copy, json, os, sys, tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV = "LOCALEXILE_DEVTOOLS_CONFIG"
DEFAULTS = {
    "core": {"checkout": "", "extra_checkouts": []},
    "game": {"account": "", "password": "", "password_env": "LOCALEXILE_PASSWORD", "character": ""},
    "robot": {"checkout": "", "fps": 30, "max_agent_stacks": 6, "runs_dir": "robot/runs",
              "backend": "auto", "lece_port_offset": 50, "lece_overlay_in_shots": True},
    "clients": {"lock": False, "user": "", "agents": {}, "lock_dir": "robot/locks"},
    "monitor": {"port": 8765, "presentmon": ""},
    "loadtest": {"max": 6, "worktree_root": "", "out_dir": "stacks/loadtest-results"},
    "tracker": {"github_user": "", "org": "LocalExile", "main_repo": "LocalExile/LocalExile", "fork": "",
                "extra_repos": [], "watch_repos": [],
                "filter": {"enabled": True, "ignore_self": True, "ignore_bots": True, "ignore_label_only": True,
                           "ignore_pending_checks": True, "ignore_checks_on_others": True,
                           "ignore_updated_without_review_request": True, "drop_patterns": []}},
}
PATHS = [("core", "checkout"), ("core", "extra_checkouts"), ("robot", "checkout"), ("robot", "runs_dir"),
         ("clients", "user"), ("clients", "agents"), ("clients", "lock_dir"), ("monitor", "presentmon"),
         ("loadtest", "worktree_root"), ("loadtest", "out_dir")]


def config_file():
    return Path(os.environ[ENV]) if os.environ.get(ENV) else ROOT / "devtools.toml"


def merge(base, over):
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) and out[k] else v
    return out


def resolve(cfg, base):
    """Path-valued keys become Path objects (None when empty), relative ones taken from `base`."""
    p = lambda s: (base / Path(os.path.expandvars(os.path.expanduser(s)))).resolve() if s else None
    for sec, key in PATHS:
        v = cfg[sec][key]
        cfg[sec][key] = [p(x) for x in v] if isinstance(v, list) else {k: p(x) for k, x in v.items()} if isinstance(v, dict) else p(v)
    cfg["robot"]["checkout"] = cfg["robot"]["checkout"] or cfg["core"]["checkout"]
    return cfg


def load(file=None):
    f = Path(file) if file else config_file()
    data = tomllib.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    cfg = resolve(merge(DEFAULTS, data), f.parent if f.exists() else ROOT)
    cfg["file"] = f if f.exists() else None
    return cfg


def need(value, what):
    """A setting a tool cannot run without."""
    if not value:
        raise SystemExit(f"{what} is not set: edit {config_file()} (see devtools.example.toml)")
    return value


def password(cfg):
    return cfg["game"]["password"] or os.environ.get(cfg["game"]["password_env"] or "", "")


def to_json(cfg):
    out = copy.deepcopy(cfg)
    out["game"]["password"] = "***" if out["game"]["password"] else ""  # never print the password
    return json.dumps(out, default=str, indent=1)


def check(cfg):
    """Problems with the user's settings, as a list of strings (empty = looks usable for a single-client robot run)."""
    bad = []
    co = cfg["robot"]["checkout"]
    if not co:
        bad.append("[core] checkout is not set")
    elif not (co / "scripts" / "dev" / "live.ps1").exists():
        bad.append(f"{co} has no scripts/dev/live.ps1: not a LocalExile checkout")
    elif not (co / "Client").exists():
        bad.append(f"{co / 'Client'} does not exist (the game client folder or junction)")
    for key in ("account", "character"):
        if not cfg["game"][key]:
            bad.append(f"[game] {key} is not set")
    if not password(cfg):
        bad.append(f"no password: set [game] password or env {cfg['game']['password_env']}")
    if cfg["robot"]["backend"] not in ("auto", "lece", "window"):
        bad.append(f"[robot] backend = {cfg['robot']['backend']!r}: use auto, lece or window")
    off = cfg["robot"]["lece_port_offset"]
    if isinstance(off, bool) or not isinstance(off, int) or not 5 <= off <= 99:  # base..base+4 are the stack's own
        bad.append(f"[robot] lece_port_offset = {off!r}: use a whole number 5..99 (inside the stack's block of 100)")
    if not isinstance(cfg["robot"]["lece_overlay_in_shots"], bool):
        bad.append(f"[robot] lece_overlay_in_shots = {cfg['robot']['lece_overlay_in_shots']!r}: use true or false")
    if cfg["clients"]["lock"]:
        if not cfg["clients"]["agents"]:
            bad.append("[clients] lock = true but [clients.agents] is empty")
        bad += [f"agent client {k} = {p} does not exist" for k, p in cfg["clients"]["agents"].items() if not p.exists()]
    return bad


def self_check():
    m = merge(DEFAULTS, {"robot": {"fps": 0}, "clients": {"agents": {"A": "a"}}})
    assert m["robot"] == {**DEFAULTS["robot"], "fps": 0} and m["clients"]["agents"] == {"A": "a"}
    assert DEFAULTS["clients"]["agents"] == {}, "merge must not touch the defaults"
    base = Path.cwd()
    c = resolve(merge(DEFAULTS, {"core": {"checkout": "co"}, "clients": {"agents": {"A": "x"}}}), base)
    assert c["robot"]["checkout"] == (base / "co").resolve() and c["clients"]["agents"]["A"] == (base / "x").resolve()
    assert c["clients"]["user"] is None and c["robot"]["runs_dir"] == (base / "robot/runs").resolve()
    assert '"password": "***"' in to_json(merge(c, {"game": {"password": "secret"}}))
    print("devtools_config self-check ok")


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        self_check()
    elif "--check" in sys.argv:
        cfg = load()
        bad = check(cfg)
        print(f"settings: {cfg['file'] or 'none found, using defaults'}")
        print("\n".join(f"  problem: {b}" for b in bad) or "  ok")
        sys.exit(1 if bad else 0)
    elif sys.argv[1:] in ([], ["--json"]):
        print(to_json(load()))
    else:
        sys.exit(__doc__)
