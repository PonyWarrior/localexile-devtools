# Contributing

Issues and pull requests are welcome: bug reports, new example scenarios, monitor improvements, support for setups
these tools don't handle yet.

- **Keep it generic.** No absolute paths, account names, passwords, tokens or anything machine-specific in committed
  files: settings go in `devtools.toml` (git-ignored) with a documented default in `devtools.example.toml` and
  `devtools_config.py`.
- **No game files.** Don't commit game assets or screenshots/crops of the game (reference images for `locate()` stay
  local in `robot/refs/`). Example scenarios should use OCR or crops the user makes themselves.
- **Keep the guards.** The robot must never drive a client it was not given, must stop only processes it started, and
  the monitor stays read-only and bound to 127.0.0.1.
- **Scenarios play like a human and pass only on screen evidence** (see the README).
- **Check before a PR:**
  ```
  python -m compileall -q devtools_config.py robot stacks tracker
  python devtools_config.py --self-check
  python robot/robot.py self-test
  python robot/test_lece.py
  python robot/test_session.py
  node robot/test_client_control.cjs <your LocalExile checkout>
  python stacks/test_loadtest.py
  python stacks/monitor.py --self-check
  node --check tracker/run-watch.mjs
  node tracker/test_watch.mjs
  python robot/test_client_lock.py
  ```
  (`tracker/watch.js` is a function body run by the OpenCode automation, so `node --check` cannot check it alone;
  `test_watch.mjs` runs it offline.)
  and, if you changed robot or monitor behaviour, run a scenario and the monitor against a real stack and say so in
  the PR.
- Python 3.11+ standard library plus the packages in `requirements.txt`; don't add dependencies for a few lines.

Working on LocalExile itself? See [AGENTS.md](AGENTS.md) and the core repo's own `CONTRIBUTING.md`.
