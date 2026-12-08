"""Pure helpers for the v1 end-to-end script (tests/live/e2e_v1.py, ticket 09)."""
import json
import os
from collections import Counter

# The user's side of the v1 done-criteria, as (criterion, item): 2, the phone half of 1, and 6
# from the app. The close-the-app step has no verdict of its own (None): it only says the app is
# closed, and the script then checks criterion 3's laptop size itself.
PHONE_CHECKLIST = (
    ("1", "Inbox lists one entry per throwaway agent (one per session), named "
          "<session>.test-e2e-....claude, each with the status the script reported (needs you)"),
    ("2", "Opening one and typing a word + Enter: the word appears as 'got: <word>' in its output"),
    (None, "The app is fully closed (swiped away); the script then checks the laptop size came back"),
    ("6", "'Close terminal' on one throwaway mirror in the app: it disappears, and nothing else on "
          "the phone changes (not 'Stop': that presses the agent's stop key, which reaches the "
          "real agent)"),
)


class Report:
    """Checks grouped by done-criterion ("1".."6"), each with its evidence. A criterion passes
    only if none of its checks failed; info lines are evidence that never fail anything."""

    def __init__(self):
        self.lines = []  # (criterion, kind PASS|FAIL|INFO, what, evidence)

    def check(self, criterion: str, what: str, passed: bool, evidence: str = "") -> bool:
        self.lines.append((criterion, "PASS" if passed else "FAIL", what, evidence))
        return passed

    def info(self, criterion: str, what: str, evidence: str = "") -> None:
        self.lines.append((criterion, "INFO", what, evidence))

    def verdicts(self) -> dict:
        out = {}
        for criterion, kind, _, _ in self.lines:
            if kind == "FAIL":
                out[criterion] = "FAIL"
            elif kind == "PASS":
                out.setdefault(criterion, "PASS")
        return out

    @property
    def ok(self) -> bool:
        return "FAIL" not in self.verdicts().values()

    def render(self) -> str:
        rows = [f"  [{kind}] ({c}) {what}" + (f": {ev}" if ev else "")
                for c, kind, what, ev in self.lines]
        verdicts = ", ".join(f"{c} {v}" for c, v in sorted(self.verdicts().items()))
        return "\n".join(rows + [f"criteria: {verdicts}", "RESULT: " + ("PASS" if self.ok else "FAIL")])


def duplicates(mirrors) -> list:
    """Pane ids that have more than one live mirror (MirrorInfo items), sorted."""
    counts = Counter(m.pane_id for m in mirrors if m.live)
    return sorted(p for p, n in counts.items() if n > 1)


def parse_answers(text: str) -> list:
    """One y/n per PHONE_CHECKLIST item, e.g. "yyny" -> [True, True, False, True]."""
    text = text.strip().lower()
    if len(text) != len(PHONE_CHECKLIST) or set(text) - {"y", "n"}:
        raise ValueError(f"expected {len(PHONE_CHECKLIST)} answers of y/n, got {text!r}")
    return [c == "y" for c in text]


def save_state(path: str, state: dict) -> None:
    """What `run` left behind for `phone` and `cleanup` (throwaway workspaces, per session)."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(state, f, indent=1)


def load_state(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"workspaces": []}
