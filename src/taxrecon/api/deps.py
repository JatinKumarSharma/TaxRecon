"""Request principal and capability dependencies (placeholder until P6a-03).

Accounts, sessions and memberships arrive in P6a (P6a-01/P6a-02); P6a-03
replaces :func:`get_current_principal` with the active-org membership lookup and
extends the capability matrix in :mod:`taxrecon.services.permissions`. Until
then the dependency resolves to the single local Owner, and tests override it
via ``app.dependency_overrides[get_current_principal]`` to exercise other roles.
No request header or body field can change the role.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends

from taxrecon.services.permissions import check_capability


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller for the current request."""

    role: str = "owner"
    user_id: str | None = None
    org_id: str | None = None
    email: str | None = None


def get_current_principal() -> Principal:
    """Return the development default: the single local Owner account."""
    return Principal(role="owner")


def require(capability: str) -> Callable[[Principal], Principal]:
    """Build a FastAPI dependency enforcing ``capability`` for the caller."""

    def dependency(
        principal: Annotated[Principal, Depends(get_current_principal)],
    ) -> Principal:
        check_capability(principal.role, capability)
        return principal

    return dependency


__all__ = ["Principal", "get_current_principal", "require"]
