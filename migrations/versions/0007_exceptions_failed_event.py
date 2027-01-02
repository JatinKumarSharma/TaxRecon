"""Exception events: allow the ``failed`` event (plan 05 P4-04).

Revision ID: 0007_exceptions_failed_event
Revises: 0006_exceptions
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_exceptions_failed_event"
down_revision: str | None = "0006_exceptions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EVENTS_OLD = "event IN ('opened', 'updated', 'diagnosed', 'overridden', 'actioned', 'closed')"
_EVENTS_NEW = (
    "event IN ('opened', 'updated', 'diagnosed', 'overridden', 'actioned', 'closed', 'failed')"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_constraint("ck_exception_events_event", "exception_events", type_="check")
        op.create_check_constraint("ck_exception_events_event", "exception_events", _EVENTS_NEW)
    else:
        with op.batch_alter_table("exception_events") as batch:
            batch.drop_constraint("ck_exception_events_event", type_="check")
            batch.create_check_constraint("ck_exception_events_event", _EVENTS_NEW)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_constraint("ck_exception_events_event", "exception_events", type_="check")
        op.create_check_constraint("ck_exception_events_event", "exception_events", _EVENTS_OLD)
    else:
        with op.batch_alter_table("exception_events") as batch:
            batch.drop_constraint("ck_exception_events_event", type_="check")
            batch.create_check_constraint("ck_exception_events_event", _EVENTS_OLD)
