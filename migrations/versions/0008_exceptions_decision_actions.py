"""Exceptions: extend ``recommended_action`` to the §8.3 vocabulary (P4-05).

Revision ID: 0008_exceptions_decision_actions
Revises: 0007_exceptions_failed_event
Create Date: 2027-01-02
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008_exceptions_decision_actions"
down_revision: str | None = "0007_exceptions_failed_event"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD = (
    "recommended_action IS NULL OR recommended_action IN "
    "('claim', 'defer', 'chase', 'reject_or_reverse')"
)
_NEW = (
    "recommended_action IS NULL OR recommended_action IN "
    "('claim', 'defer', 'chase', 'reject_or_reverse', "
    "'manual_review', 'chase_supplier', 'do_not_claim', 'reverse_claim', 'reject_in_ims')"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_constraint("ck_exceptions_recommended_action", "exceptions", type_="check")
        op.create_check_constraint("ck_exceptions_recommended_action", "exceptions", _NEW)
    else:
        with op.batch_alter_table("exceptions") as batch:
            batch.drop_constraint("ck_exceptions_recommended_action", type_="check")
            batch.create_check_constraint("ck_exceptions_recommended_action", _NEW)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_constraint("ck_exceptions_recommended_action", "exceptions", type_="check")
        op.create_check_constraint("ck_exceptions_recommended_action", "exceptions", _OLD)
    else:
        with op.batch_alter_table("exceptions") as batch:
            batch.drop_constraint("ck_exceptions_recommended_action", type_="check")
            batch.create_check_constraint("ck_exceptions_recommended_action", _OLD)
