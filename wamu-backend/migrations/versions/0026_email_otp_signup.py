"""0026 — email OTP signup: nullable phone, email channel on otp_challenges."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from migrations.helpers import check_constraint_exists, column_exists, table_exists

revision = "0026_email_otp_signup"
down_revision = "0025_review_per_order"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if table_exists("users") and column_exists("users", "phone"):
        op.alter_column(
            "users",
            "phone",
            existing_type=sa.String(length=20),
            nullable=True,
        )

    if not table_exists("otp_challenges"):
        return

    if column_exists("otp_challenges", "phone"):
        op.alter_column(
            "otp_challenges",
            "phone",
            existing_type=sa.String(length=20),
            nullable=True,
        )

    if not column_exists("otp_challenges", "email"):
        op.add_column(
            "otp_challenges",
            sa.Column("email", sa.String(length=255), nullable=True),
        )
        op.create_index("ix_otp_challenges_email", "otp_challenges", ["email"])

    if not column_exists("otp_challenges", "channel"):
        op.add_column(
            "otp_challenges",
            sa.Column(
                "channel",
                sa.String(length=16),
                nullable=False,
                server_default="PHONE",
            ),
        )

    if not check_constraint_exists("otp_challenges", "otp_challenges_channel_target"):
        op.create_check_constraint(
            "otp_challenges_channel_target",
            "otp_challenges",
            "(channel = 'PHONE' AND phone IS NOT NULL AND email IS NULL) OR "
            "(channel = 'EMAIL' AND email IS NOT NULL AND phone IS NULL)",
        )


def downgrade() -> None:
    if table_exists("otp_challenges"):
        if check_constraint_exists("otp_challenges", "otp_challenges_channel_target"):
            op.drop_constraint(
                "otp_challenges_channel_target", "otp_challenges", type_="check"
            )
        if column_exists("otp_challenges", "channel"):
            op.drop_column("otp_challenges", "channel")
        if column_exists("otp_challenges", "email"):
            op.drop_index("ix_otp_challenges_email", table_name="otp_challenges")
            op.drop_column("otp_challenges", "email")
        if column_exists("otp_challenges", "phone"):
            # Only safe if no null phones remain.
            op.execute("UPDATE otp_challenges SET phone = '' WHERE phone IS NULL")
            op.alter_column(
                "otp_challenges",
                "phone",
                existing_type=sa.String(length=20),
                nullable=False,
            )

    if table_exists("users") and column_exists("users", "phone"):
        op.execute(
            "UPDATE users SET phone = '+256000000000' WHERE phone IS NULL"
        )
        op.alter_column(
            "users",
            "phone",
            existing_type=sa.String(length=20),
            nullable=False,
        )
