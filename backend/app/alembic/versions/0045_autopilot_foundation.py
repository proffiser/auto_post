"""Campaign profiles, content reservations and exceptions; existing media is untouched."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision='0045'
down_revision='0044'
branch_labels=None
depends_on=None
JSON=sa.JSON().with_variant(postgresql.JSONB(),'postgresql')


def upgrade():
    op.create_table('content_campaigns',
        sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('user_id',sa.Uuid(),sa.ForeignKey('users.id',ondelete='CASCADE'),nullable=False),
        sa.Column('name',sa.String(160),nullable=False),sa.Column('name_key',sa.String(160),nullable=False),
        sa.Column('settings_json',JSON,nullable=False),sa.Column('imported_from',sa.String(160)),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint('user_id','name_key',name='uq_content_campaign_owner_key'))
    op.create_index('ix_content_campaigns_user_id','content_campaigns',['user_id'])
    op.create_table('autocreative_exceptions',
        sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('flow_id',sa.Uuid(),sa.ForeignKey('creative_flows.id',ondelete='CASCADE'),nullable=False),
        sa.Column('item_id',sa.Uuid(),sa.ForeignKey('creative_flow_items.id',ondelete='SET NULL')),
        sa.Column('dedup_key',sa.String(240),nullable=False),sa.Column('category',sa.String(32),nullable=False),sa.Column('error_code',sa.String(80),nullable=False),
        sa.Column('user_message',sa.Text(),nullable=False),sa.Column('recommended_action',sa.String(500),nullable=False),
        sa.Column('retry_allowed',sa.Boolean(),nullable=False),sa.Column('severity',sa.String(16),nullable=False),sa.Column('status',sa.String(20),nullable=False),
        sa.Column('metadata_json',JSON,nullable=False),sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint('flow_id','dedup_key',name='uq_autocreative_exception_key'))
    for column in ('flow_id','item_id','status'):op.create_index('ix_autocreative_exceptions_'+column,'autocreative_exceptions',[column])
    op.create_table('autocreative_placements',
        sa.Column('id',sa.Uuid(),primary_key=True),sa.Column('flow_id',sa.Uuid(),sa.ForeignKey('creative_flows.id',ondelete='CASCADE'),nullable=False),
        sa.Column('item_id',sa.Uuid(),sa.ForeignKey('creative_flow_items.id',ondelete='CASCADE'),nullable=False),
        sa.Column('account_id',sa.Uuid(),sa.ForeignKey('accounts.id',ondelete='CASCADE'),nullable=False),
        sa.Column('post_id',sa.BigInteger().with_variant(sa.Integer(),'sqlite'),sa.ForeignKey('posts.id',ondelete='SET NULL')),
        sa.Column('platform',sa.String(24),nullable=False),sa.Column('scheduled_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('status',sa.String(24),nullable=False),sa.Column('version',sa.Integer(),nullable=False),sa.Column('metadata_json',JSON,nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('updated_at',sa.DateTime(timezone=True),nullable=False),
        sa.UniqueConstraint('item_id','account_id',name='uq_autocreative_placement_item_account'),
        sa.UniqueConstraint('post_id',name='uq_autocreative_placements_post_id'))
    for column in ('flow_id','item_id','account_id','scheduled_at','status'):op.create_index('ix_autocreative_placements_'+column,'autocreative_placements',[column])


def downgrade():
    # Explicit downgrade only; upgrading never deletes legacy records or media.
    op.drop_table('autocreative_placements')
    op.drop_table('autocreative_exceptions')
    op.drop_table('content_campaigns')
