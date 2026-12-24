"""Keep the TikTok login email on the account before mailbox authorization.

Revision ID: 0024
Revises: 0023
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("mailbox_email", sa.String(255), nullable=True))
    op.execute("UPDATE accounts SET mailbox_email = "
               "(SELECT recipient_email FROM account_mailboxes "
               "WHERE account_mailboxes.account_id = accounts.id) "
               "WHERE EXISTS (SELECT 1 FROM account_mailboxes "
               "WHERE account_mailboxes.account_id = accounts.id)")


def downgrade() -> None:
    op.drop_column("accounts", "mailbox_email")
