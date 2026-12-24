"""Allow an imported Outlook IMAP OAuth token to keep its client ID.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("account_mailboxes", sa.Column("oauth_client_id", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("account_mailboxes", "oauth_client_id")
