"""allow_overnight_availability_rules

Revision ID: 90e423cda221
Revises: 970e1c0a9236
Create Date: 2026-12-31 20:45:25.286308

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '90e423cda221'
down_revision: Union[str, Sequence[str], None] = '970e1c0a9236'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_availability_rules_time_order",
        "availability_rules",
        type_="check",
    )
    op.create_check_constraint(
        "ck_availability_rules_time_order",
        "availability_rules",
        "end_time <> start_time",
    )


def downgrade() -> None:
    # Note: fails if overnight rows (end_time < start_time) exist
    op.drop_constraint(
        "ck_availability_rules_time_order",
        "availability_rules",
        type_="check",
    )
    op.create_check_constraint(
        "ck_availability_rules_time_order",
        "availability_rules",
        "end_time > start_time",
    )
