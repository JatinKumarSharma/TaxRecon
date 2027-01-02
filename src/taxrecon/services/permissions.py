"""Role capability matrix (doc 04 §6, plan 05 §11.1).

The matrix is data, not scattered route checks: ``CAN[role]`` is the set of
capabilities a role holds and routes depend on :func:`require`. P2-06 seeds the
matrix with the AI-settings capability it needs; P6a-03 fills in the remaining
capabilities from doc 04 §6 and the security matrix test.
"""

from __future__ import annotations

from collections.abc import Callable

from taxrecon.api.errors import ForbiddenError

ROLES: tuple[str, ...] = ("owner", "admin", "preparer", "approver", "viewer")

SETTINGS_AI = "settings.ai"
SETTINGS_AI_VIEW = "settings.ai.view"

# Doc 04 §6: "View dashboard, exceptions, diagnoses, exports" is every role;
# "Configure AI provider and model" is owner/admin. Reading the AI settings is
# part of configuring them (plan 05 §6.7: GET /settings/ai is owner/admin).
CAN: dict[str, frozenset[str]] = {
    "owner": frozenset({SETTINGS_AI, SETTINGS_AI_VIEW}),
    "admin": frozenset({SETTINGS_AI, SETTINGS_AI_VIEW}),
    "preparer": frozenset(),
    "approver": frozenset(),
    "viewer": frozenset(),
}


def has_capability(role: str, capability: str) -> bool:
    """True when ``role`` holds ``capability`` in the matrix."""
    return capability in CAN.get(role, frozenset())


def check_capability(role: str, capability: str) -> None:
    """Raise :class:`ForbiddenError` when the role lacks the capability."""
    if role not in ROLES:
        raise ForbiddenError(
            f"unknown role {role!r}",
            details={"role": role, "capability": capability},
        )
    if not has_capability(role, capability):
        raise ForbiddenError(
            f"role {role!r} cannot {capability}",
            details={"role": role, "capability": capability},
        )


CapabilityCheck = Callable[[str], None]
