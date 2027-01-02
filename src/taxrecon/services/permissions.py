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
DIAGNOSE = "exceptions.diagnose"

# Doc 04 §6: "View dashboard, exceptions, diagnoses, exports" is every role;
# "Configure AI provider and model" is owner/admin; "Edit exception state,
# request re-diagnosis" is owner/admin/preparer. P6a-03 fills in the remaining
# capabilities from doc 04 §6 and the security matrix test.
CAN: dict[str, frozenset[str]] = {
    "owner": frozenset({SETTINGS_AI, SETTINGS_AI_VIEW, DIAGNOSE}),
    "admin": frozenset({SETTINGS_AI, SETTINGS_AI_VIEW, DIAGNOSE}),
    "preparer": frozenset({DIAGNOSE}),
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
