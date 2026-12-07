"""Who may call what (ADR-006). One place, pure, no tool decides for itself.

The model's request is untrusted input: it may be steered by text it has read.
So the answer depends only on the run's definition and the tool's declared
risk, never on what the model says.
"""

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum

from replay.tools.registry import SideEffect


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    reason: str


# Only tools that touch nothing outside may be used without being listed. A
# "read" can carry data out (the URL of a GET), so it must be listed too.
_HARMLESS = (SideEffect.NONE,)


def evaluate(
    allowed_tools: Collection[str] | None,
    approval_risks: Collection[SideEffect],
    tool_name: str,
    risk: SideEffect | None,
) -> Verdict:
    """`risk` is None for a tool that does not exist.

    With an allow-list only the listed tools may run. Without one, only tools
    with no effect at all (risk none) may. A risk in `approval_risks` needs a
    human as well.
    """
    if risk is None:
        return Verdict(Decision.DENY, f"{tool_name} is not a registered tool")
    if allowed_tools is not None:
        if tool_name not in allowed_tools:
            return Verdict(
                Decision.DENY, f"{tool_name} is not in the agent's allow-list"
            )
    elif risk not in _HARMLESS:
        return Verdict(
            Decision.DENY,
            f"{tool_name} has risk '{risk}' and must be allowed by name",
        )
    if risk in approval_risks:
        return Verdict(
            Decision.REQUIRE_APPROVAL, f"{tool_name} has risk '{risk}'"
        )
    return Verdict(Decision.ALLOW, "allowed")
