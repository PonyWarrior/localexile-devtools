"""Example: a stability run. Change areas and go back and forth through character select a few times; every step
must leave the client alive and drawing a real frame.
python robot/auto_run.py area_cycle

Evidence per step: the client process is alive, the window shows a drawn (not black or frozen) frame, and on the
character select screen OCR finds the character's name. Server/client logs are only kept as hints in the report.
"""
import time
import numpy as np
from robot import CFG, has_text

ROUNDS = 3
AREAS = ["1_1_town", "HideoutSpace"]  # internal area ids, as /goto and area:wait take them
CHARACTER = CFG["game"]["character"]


def drawn(img):
    """A real frame has detail: not one flat colour (black loading screen, blank window)."""
    return float(np.asarray(img.convert("L"), np.float32).std()) > 12


def goto(area):
    def do(r, v):
        r.chat(f"/goto {area}")
        r.request({"command": "area:wait", "area": area})
        time.sleep(2)  # let the area finish drawing
    return do


def in_game(r, v):
    r.check_alive()
    a, b = r.shot(), (time.sleep(1), r.shot())[1]
    if not drawn(b):
        return None
    # The world animates: two shots a second apart differ unless the client froze.
    return r.changed(a, b) > 0.001 and "alive, drawing, not frozen"


def on_select(r, v):
    r.check_alive()
    return has_text(r.ocr(), CHARACTER) and f"{CHARACTER} listed on character select"


def req(*reqs, wait=3):
    """Login-flow requests (the same ones r.login() uses). What is under test here is that the client survives the
    round trips; a scenario testing the character select UI itself should click it instead (r.click_ref)."""
    def do(r, v):
        for q in reqs:
            r.request(q)
        time.sleep(wait)
    return do


STEPS = []
for i in range(1, ROUNDS + 1):
    for area in AREAS:
        STEPS.append(dict(name=f"{area} {i}", do=goto(area), check=in_game, timeout=20, shot=i == 1))
    STEPS.append(dict(name=f"character select {i}", do=req({"command": "character:select"}), check=on_select,
                      timeout=20, shot=i == 1))
    STEPS.append(dict(name=f"play again {i}", do=req({"command": "character:play", "name": CHARACTER}),
                      check=in_game, timeout=30))
