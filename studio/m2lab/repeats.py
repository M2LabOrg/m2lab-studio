"""Spot a finding that says again what is already recorded.

The reviewer, the cross-checker and the rule checker look at the same files, so the same problem used to
reach the person two or three times in other words. This compares wording and cited evidence, with no model
call. It is careful in one direction: when two findings name different things (another part number, size or
revision), they are never treated as the same.

Stdlib only.
"""

from __future__ import annotations

import re

SEVERITY_RANK = {"critical": 0, "major": 1, "minor": 2, "info": 3}

# Words that say *that* something is wrong rather than *what* it is about
_COMMON = frozenset("""
a an and any are as at be been but by can cannot does for from has have if in into is it its may more no nor not of on
only or so still than that the their there these this those to up via was were which while will with within without yet
missing miss lack lacks lacking incomplete absent omit omits omitted unclear unspecified undefined conflict conflicts
conflicting mismatch inconsistent inconsistency wrong issue problem says say said state stated states stating given
drawing file document sheet called call required requires require need needs needed
""".split())
_WORD = re.compile(r"[a-z0-9]+(?:[./-][a-z0-9]+)*")
_REVISION = re.compile(r"\brev(?:ision)?s?\.?\s+([a-z]\d?|\d{1,2})\b")


def _stem(word: str) -> str:
    for end in ("ing", "ed", "es", "s", "e"):
        if word.endswith(end) and len(word) - len(end) >= 4:
            return word[: -len(end)]
    return word


def _parts(title: str) -> tuple[set[str], set[str]]:
    """(plain words, identifiers) of a title. Identifiers are what makes two similar titles different things:
    part numbers, sizes, standards and revision letters."""
    t = (title or "").lower().replace("ø", " ").replace("×", "x")
    ids = {f"rev:{r}" for r in _REVISION.findall(t)}
    words: set[str] = set()
    for w in _WORD.findall(t):
        if any(c.isdigit() for c in w):
            ids.add(w)
        else:
            words |= {_stem(p) for p in re.split(r"[./-]", w) if len(p) > 1 and p not in _COMMON}
    return words, ids


def same_problem(a: dict, b: dict) -> bool:
    """Do two findings describe one problem? Both need ``title`` and ``evidence``."""
    (wa, ia), (wb, ib) = _parts(a["title"]), _parts(b["title"])
    if ia and ib and not (ia <= ib or ib <= ia):
        return False
    ta, tb = wa | ia, wb | ib
    if not ta or not tb:
        return False
    if ta == tb and ia == ib:
        return True
    files = [{e.split(":")[0] for e in x.get("evidence") or []} for x in (a, b)]
    if not files[0] & files[1]:
        return False
    shared = ta & tb
    if len(shared) < 3:
        return False
    if set(a.get("evidence") or []) & set(b.get("evidence") or []):
        return len(shared) / min(len(ta), len(tb)) >= 0.65  # both point at the same place in the file
    return len(shared) / len(ta | tb) >= 0.65


def find_repeat(new: dict, recorded: list[dict]) -> dict | None:
    return next((x for x in recorded if same_problem(new, x)), None)


def is_aside(finding: dict) -> bool:
    """A smaller point, shown under "Also noticed": information, or a minor point from the agent.
    Minor points from the rule checker stay in the main list: they are exact checks, not opinions.

    The page has the same rule (isAside in studio.js)."""
    sev = finding.get("severity")
    return sev == "info" or (sev == "minor" and finding.get("origin") == "agent")
