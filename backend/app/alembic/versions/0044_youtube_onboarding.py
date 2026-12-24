"""YouTube OAuth onboarding foundation, staging only. No executable publisher."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

def upgrade():
    with op.batch_alter_table("accounts") as batch:
        batch.alter_column("password_encrypted", existing_type=sa.Text(), nullable=True)
    op.create_table('youtube_quota_profiles',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('environment', sa.String(length=24), nullable=False),
        sa.Column('project_id', sa.String(length=160), nullable=False),
        sa.Column('uploads_daily_limit', sa.Integer(), nullable=True),
        sa.Column('searches_daily_limit', sa.Integer(), nullable=True),
        sa.Column('other_units_daily_limit', sa.Integer(), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_quota_profiles')),
        sa.UniqueConstraint(*['environment', 'project_id'], name=op.f('uq_youtube_quota_project')),
    )
    op.create_table('google_oauth_credentials',
        sa.Column('environment', sa.String(length=24), nullable=False),
        sa.Column('client_fingerprint', sa.String(length=64), nullable=False),
        sa.Column('bound_channel_id', sa.String(length=32), nullable=False),
        sa.Column('access_token_encrypted', sa.Text(), nullable=True),
        sa.Column('refresh_token_encrypted', sa.Text(), nullable=True),
        sa.Column('granted_scopes', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('access_token_expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('last_refresh_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('refresh_verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error_code', sa.String(length=64), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_google_oauth_credentials_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_google_oauth_credentials')),
    )
    op.create_index('ix_google_oauth_credentials_workspace_id', 'google_oauth_credentials', ['workspace_id'], unique=False)
    op.create_table('youtube_channel_profiles',
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('settings_json', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_channel_profiles_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_channel_profiles')),
        sa.UniqueConstraint(*['workspace_id', 'name'], name=op.f('uq_youtube_profile_name')),
    )
    op.create_index('ix_youtube_channel_profiles_workspace_id', 'youtube_channel_profiles', ['workspace_id'], unique=False)
    op.create_table('youtube_import_batches',
        sa.Column('file_name', sa.String(length=160), nullable=False),
        sa.Column('file_hash', sa.String(length=64), nullable=False),
        sa.Column('total_rows', sa.Integer(), nullable=False),
        sa.Column('duplicate_rows', sa.Integer(), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_import_batches_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_import_batches')),
        sa.UniqueConstraint(*['workspace_id', 'file_hash'], name=op.f('uq_youtube_import_hash')),
    )
    op.create_index('ix_youtube_import_batches_workspace_id', 'youtube_import_batches', ['workspace_id'], unique=False)
    op.create_table('youtube_channel_connections',
        sa.Column('account_id', sa.Uuid(), nullable=False),
        sa.Column('oauth_credential_id', sa.Uuid(), nullable=False),
        sa.Column('channel_id', sa.String(length=32), nullable=False),
        sa.Column('channel_title', sa.String(length=200), nullable=False),
        sa.Column('channel_handle', sa.String(length=120), nullable=True),
        sa.Column('channel_thumbnail_url', sa.String(length=500), nullable=True),
        sa.Column('profile_id', sa.Uuid(), nullable=True),
        sa.Column('connection_status', sa.String(length=24), nullable=False),
        sa.Column('capability_status', sa.String(length=32), nullable=False),
        sa.Column('required_scopes', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('missing_scopes', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('capabilities_json', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('settings_json', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('paused', sa.Boolean(), nullable=False),
        sa.Column('confirmed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('channel_verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_checked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error_code', sa.String(length=64), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['account_id'], ['accounts.id'], ondelete='CASCADE', name=op.f('fk_youtube_channel_connections_account_id_accounts')),
        sa.ForeignKeyConstraint(['oauth_credential_id'], ['google_oauth_credentials.id'], ondelete=None, name=op.f('fk_youtube_channel_connections_oauth_credential_id_google_oauth_credentials')),
        sa.ForeignKeyConstraint(['profile_id'], ['youtube_channel_profiles.id'], ondelete='SET NULL', name=op.f('fk_youtube_channel_connections_profile_id_youtube_channel_profiles')),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_channel_connections_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_channel_connections')),
        sa.UniqueConstraint(*['account_id'], name=op.f('uq_youtube_channel_connections_account_id')),
        sa.UniqueConstraint(*['oauth_credential_id'], name=op.f('uq_youtube_channel_connections_oauth_credential_id')),
        sa.UniqueConstraint(*['workspace_id', 'channel_id'], name=op.f('uq_youtube_workspace_channel')),
    )
    op.create_index('ix_youtube_channel_connections_connection_status', 'youtube_channel_connections', ['connection_status'], unique=False)
    op.create_index('ix_youtube_channel_connections_workspace_id', 'youtube_channel_connections', ['workspace_id'], unique=False)
    op.create_table('youtube_channel_drafts',
        sa.Column('batch_id', sa.Uuid(), nullable=False),
        sa.Column('row_number', sa.Integer(), nullable=False),
        sa.Column('dedup_key', sa.String(length=64), nullable=False),
        sa.Column('channel_name', sa.String(length=200), nullable=False),
        sa.Column('expected_channel_id', sa.String(length=32), nullable=True),
        sa.Column('channel_handle', sa.String(length=120), nullable=True),
        sa.Column('settings_json', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('connection_id', sa.Uuid(), nullable=True),
        sa.Column('error_code', sa.String(length=64), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['batch_id'], ['youtube_import_batches.id'], ondelete='CASCADE', name=op.f('fk_youtube_channel_drafts_batch_id_youtube_import_batches')),
        sa.ForeignKeyConstraint(['connection_id'], ['youtube_channel_connections.id'], ondelete='SET NULL', name=op.f('fk_youtube_channel_drafts_connection_id_youtube_channel_connections')),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_channel_drafts_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_channel_drafts')),
        sa.UniqueConstraint(*['workspace_id', 'dedup_key'], name=op.f('uq_youtube_draft_key')),
    )
    op.create_index('ix_youtube_channel_drafts_batch_id', 'youtube_channel_drafts', ['batch_id'], unique=False)
    op.create_index('ix_youtube_channel_drafts_status', 'youtube_channel_drafts', ['status'], unique=False)
    op.create_index('ix_youtube_channel_drafts_workspace_id', 'youtube_channel_drafts', ['workspace_id'], unique=False)
    op.create_table('youtube_upload_states',
        sa.Column('channel_connection_id', sa.Uuid(), nullable=False),
        sa.Column('platform_variant_id', sa.Uuid(), nullable=False),
        sa.Column('file_hash', sa.String(length=64), nullable=False),
        sa.Column('idempotency_key', sa.String(length=64), nullable=False),
        sa.Column('publish_slot', sa.DateTime(timezone=True), nullable=False),
        sa.Column('upload_day', sa.String(length=10), nullable=False),
        sa.Column('project_id', sa.String(length=160), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('upload_session_uri', sa.Text(), nullable=True),
        sa.Column('uploaded_bytes', sa.BigInteger(), nullable=False),
        sa.Column('total_bytes', sa.BigInteger(), nullable=False),
        sa.Column('last_confirmed_range', sa.String(length=100), nullable=True),
        sa.Column('existing_youtube_video_id', sa.String(length=32), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['channel_connection_id'], ['youtube_channel_connections.id'], ondelete='CASCADE', name=op.f('fk_youtube_upload_states_channel_connection_id_youtube_channel_connections')),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_upload_states_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_upload_states')),
        sa.UniqueConstraint(*['channel_connection_id', 'file_hash'], name=op.f('uq_youtube_upload_file')),
        sa.UniqueConstraint(*['workspace_id', 'idempotency_key'], name=op.f('uq_youtube_upload_intent')),
        sa.UniqueConstraint(*['channel_connection_id', 'platform_variant_id'], name=op.f('uq_youtube_upload_variant')),
    )
    op.create_index('ix_youtube_upload_states_upload_day', 'youtube_upload_states', ['upload_day'], unique=False)
    op.create_index('ix_youtube_upload_states_workspace_id', 'youtube_upload_states', ['workspace_id'], unique=False)
    op.create_table('youtube_oauth_attempts',
        sa.Column('state_hash', sa.String(length=64), nullable=False),
        sa.Column('browser_hash', sa.String(length=64), nullable=False),
        sa.Column('verifier_encrypted', sa.Text(), nullable=True),
        sa.Column('environment', sa.String(length=24), nullable=False),
        sa.Column('client_fingerprint', sa.String(length=64), nullable=False),
        sa.Column('draft_id', sa.Uuid(), nullable=True),
        sa.Column('connection_id', sa.Uuid(), nullable=True),
        sa.Column('expected_channel_id', sa.String(length=32), nullable=True),
        sa.Column('return_url', sa.String(length=200), nullable=False),
        sa.Column('requested_scopes', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('status', sa.String(length=24), nullable=False),
        sa.Column('channel_json', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('error_code', sa.String(length=64), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['connection_id'], ['youtube_channel_connections.id'], ondelete='SET NULL', name=op.f('fk_youtube_oauth_attempts_connection_id_youtube_channel_connections')),
        sa.ForeignKeyConstraint(['draft_id'], ['youtube_channel_drafts.id'], ondelete='SET NULL', name=op.f('fk_youtube_oauth_attempts_draft_id_youtube_channel_drafts')),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_oauth_attempts_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_oauth_attempts')),
        sa.UniqueConstraint(*['state_hash'], name=op.f('uq_youtube_oauth_attempts_state_hash')),
    )
    op.create_index('ix_youtube_oauth_attempts_status', 'youtube_oauth_attempts', ['status'], unique=False)
    op.create_index('ix_youtube_oauth_attempts_workspace_id', 'youtube_oauth_attempts', ['workspace_id'], unique=False)
    op.create_table('youtube_audit_events',
        sa.Column('event_type', sa.String(length=64), nullable=False),
        sa.Column('connection_id', sa.Uuid(), nullable=True),
        sa.Column('attempt_id', sa.Uuid(), nullable=True),
        sa.Column('details_json', sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['attempt_id'], ['youtube_oauth_attempts.id'], ondelete='SET NULL', name=op.f('fk_youtube_audit_events_attempt_id_youtube_oauth_attempts')),
        sa.ForeignKeyConstraint(['connection_id'], ['youtube_channel_connections.id'], ondelete='SET NULL', name=op.f('fk_youtube_audit_events_connection_id_youtube_channel_connections')),
        sa.ForeignKeyConstraint(['workspace_id'], ['users.id'], ondelete='CASCADE', name=op.f('fk_youtube_audit_events_workspace_id_users')),
        sa.PrimaryKeyConstraint(*['id'], name=op.f('pk_youtube_audit_events')),
    )
    op.create_index('ix_youtube_audit_events_workspace_id', 'youtube_audit_events', ['workspace_id'], unique=False)

def downgrade():
    # A downgrade cannot silently discard channel credentials/history.
    bind=op.get_bind()
    if bind.execute(sa.text("SELECT count(*) FROM youtube_channel_connections")).scalar():
        raise RuntimeError("Disconnect and export YouTube connections before downgrade")
    op.drop_table('youtube_audit_events')
    op.drop_table('youtube_oauth_attempts')
    op.drop_table('youtube_upload_states')
    op.drop_table('youtube_channel_drafts')
    op.drop_table('youtube_channel_connections')
    op.drop_table('youtube_import_batches')
    op.drop_table('youtube_channel_profiles')
    op.drop_table('google_oauth_credentials')
    op.drop_table('youtube_quota_profiles')
    with op.batch_alter_table("accounts") as batch:
        batch.alter_column("password_encrypted", existing_type=sa.Text(), nullable=False)
