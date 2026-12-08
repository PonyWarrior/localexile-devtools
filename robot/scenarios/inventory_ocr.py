"""Example: open and close the inventory like a player would, and pass only on what the screen shows.
python robot/auto_run.py inventory_ocr

Every step acts through the client's own input (a key press), then checks a screenshot with OCR. Logs and
client_control replies can help find a bug, but they are not proof that a player sees the right thing.
"""
from robot import has_text

# The panel's title. OCR of the whole window needs no coordinates; once you know where a panel draws, pass
# box=(x, y, w, h) to r.ocr() for speed and so the same word elsewhere on screen cannot match.
TITLE = "INVENTORY"


def setup(r, v):
    r.chat("/goto 1_1_town")  # a GM chat command: a known, quiet place to start from
    r.request({"command": "area:wait", "area": "1_1_town"})
    r.hover(8, 8)  # pointer to a corner (no click), so no tooltip covers what we read


def shows(r, word):
    return has_text(r.ocr(), word)


def is_open(r, v):
    return shows(r, TITLE) and f"{TITLE} on screen"


def is_closed(r, v):
    return not shows(r, TITLE) and f"no {TITLE} on screen"


STEPS = [
    dict(name="closed at start", check=is_closed, timeout=10),
    dict(name="I opens the inventory", do=lambda r, v: r.key("I"), check=is_open, timeout=10, shot=True),
    dict(name="Esc closes it", do=lambda r, v: r.key("Esc"), check=is_closed, timeout=10, shot=True),
]
