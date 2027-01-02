"""Show the remarks that something is not there under one heading, so a long list of issues reads as a few.

Reviewers write many remarks of this kind about one file: no material, no revision, a hole without a position, a
requirement that did not reach the parts list. Each stays as it is, with its own evidence and its own Agree and
Dismiss. The page and the report only put them together, with every title still in sight.

A contradiction (this says A, that says B), anything critical or about safety, and everything from the rule checker
always stands alone. The wording decides, with no model call, and a remark in doubt stands alone.

Stdlib only.
"""

from __future__ import annotations

import re

HEADING = "Missing details"
_GAP = re.compile(
    r"\b(no(?! longer\b)|without|lack(s|ing)?|omit(s|ted)?|missing|absent|incomplete|undimensioned|untoleranced|unspecified"
    r"|not (\w+ly )?(given|stated|specified|dimensioned|located|shown|referenced|reflected|mentioned|included|listed|defined"
    r"|indicated|carried|recorded|documented|provided|present|cited|called out))\b", re.I)
_CLASH = re.compile(
    r"\b(vs|versus|conflict\w*|mismatch\w*|contradict\w*|differ\w*|disagree\w*|wrong|instead|whereas|inconsisten\w*|exceed\w*"
    r"|violat\w*|fail\w*|unsafe|danger\w*|risk\w*|destroy\w*"
    r"|not (the|match\w*|agree\w*|equal|same|allowed|permitted|safe|enough|sufficient|suitable))\b", re.I)


def is_gap(finding: dict) -> bool:
    """Does this finding, as the agent wrote it, say that something is not there?"""
    t = finding.get("title") or ""
    return finding.get("category") not in {"safety", "security"} and bool(_GAP.search(t)) and not _CLASH.search(t)


def in_group(finding: dict) -> bool:
    """A major remark from the agent, that nobody edited, about something missing. Smaller ones are already under
    "Also noticed". The page has the same rule (isGap in studio.js)."""
    return (bool(finding.get("gap")) and finding.get("origin") == "agent" and finding.get("severity") == "major"
            and not finding.get("user_edit"))


def together(findings: list[dict]) -> list[list[dict]]:
    """The findings in the given order, one list each, with the group (two or more) where its first remark was."""
    group = [f for f in findings if in_group(f)]
    if len(group) < 2:
        return [[f] for f in findings]
    return [group if f is group[0] else [f] for f in findings if f is group[0] or not in_group(f)]
