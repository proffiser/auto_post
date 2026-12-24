"""Flow-scoped search history, quarantined video checks and operator feedback."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
revision='0043'
down_revision='0042'
branch_labels=None
depends_on=None
JSON=sa.JSON().with_variant(JSONB(),'postgresql')
def fk(name,table,nullable=False):
    return sa.Column(name,sa.Uuid(),sa.ForeignKey(table+'.id',ondelete='SET NULL' if nullable else 'CASCADE'),nullable=nullable)
def upgrade():
    op.create_table('creative_flow_search_runs',sa.Column('id',sa.Uuid(),primary_key=True),fk('creative_flow_id','creative_flows'),
        sa.Column('status',sa.String(24),nullable=False),sa.Column('brief_json',JSON,nullable=False),sa.Column('plan_json',JSON,nullable=False),
        sa.Column('result_json',JSON,nullable=False),sa.Column('error_message',sa.Text()),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('finished_at',sa.DateTime(timezone=True)))
    op.create_index('ix_creative_flow_search_runs_creative_flow_id','creative_flow_search_runs',['creative_flow_id'])
    op.create_table('creative_video_suitability',sa.Column('id',sa.Uuid(),primary_key=True),fk('creative_flow_id','creative_flows'),fk('candidate_id','creative_candidates'),
        fk('import_job_id','studio_import_jobs',True),fk('asset_id','studio_media_assets',True),sa.Column('brief_hash',sa.String(64),nullable=False),
        sa.Column('brief_json',JSON,nullable=False),sa.Column('status',sa.String(24),nullable=False),sa.Column('result_json',JSON,nullable=False),
        sa.Column('attempt',sa.Integer(),nullable=False,server_default='0'),
        sa.Column('error_code',sa.String(80)),sa.Column('error_message',sa.Text()),sa.Column('expires_at',sa.DateTime(timezone=True)),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False),sa.Column('finished_at',sa.DateTime(timezone=True)),
        sa.UniqueConstraint('creative_flow_id','candidate_id','brief_hash',name='uq_flow_candidate_gate'))
    for field in ('creative_flow_id','candidate_id','status'):op.create_index('ix_creative_video_suitability_'+field,'creative_video_suitability',[field])
    op.create_table('creative_candidate_feedback',sa.Column('id',sa.Uuid(),primary_key=True),fk('creative_flow_id','creative_flows'),fk('candidate_id','creative_candidates'),
        sa.Column('feedback_type',sa.String(32),nullable=False),sa.Column('comment',sa.Text(),nullable=False),fk('created_by','users'),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False))
    for field in ('creative_flow_id','candidate_id'):op.create_index('ix_creative_candidate_feedback_'+field,'creative_candidate_feedback',[field])
    # Add a brief to existing flows without rewriting sources, approvals,
    # schedules or publications. Missing evidence is checked on the next run.
    flows=sa.table('creative_flows',sa.column('id',sa.Uuid()),sa.column('name',sa.String()),sa.column('settings_json',JSON))
    connection=op.get_bind()
    for row in connection.execute(sa.select(flows)).mappings():
        config=dict(row['settings_json'] or {})
        if config.get('searchBrief'):continue
        discovery=config.get('discoverySettings') or {}
        config['searchBrief']={'topicDescription':config.get('topicDescription') or config.get('theme') or row['name'],
            'keywords':discovery.get('keywords',[]),'language':config.get('language','any'),
            'freshnessHours':discovery.get('freshnessHours',48),'minVelocity':discovery.get('minVelocity',0),
            'maxDurationSeconds':None,'growthMode':discovery.get('preset','BALANCED')}
        config.setdefault('executionMode','ASSISTED')
        connection.execute(flows.update().where(flows.c.id==row['id']).values(settings_json=config))
def downgrade():
    flows=sa.table('creative_flows',sa.column('id',sa.Uuid()),sa.column('settings_json',JSON))
    connection=op.get_bind()
    for row in connection.execute(sa.select(flows)).mappings():
        config=dict(row['settings_json'] or {})
        for key in ('searchBrief','executionMode','topicDescription','contentTypes','negativeDescription'):config.pop(key,None)
        publishing=dict(config.get('publishingSettings') or {})
        for key in ('caption','hashtags'):publishing.pop(key,None)
        if 'publishingSettings' in config:config['publishingSettings']=publishing
        generation=dict(config.get('generationSettings') or {})
        if 'minSeconds' in generation:generation['minSeconds']=max(15,generation['minSeconds'])
        if 'maxSeconds' in generation:generation['maxSeconds']=max(17,generation['maxSeconds'])
        if generation.get('preset')=='FAST_CUT':generation['preset']='MAX_DIVERSITY'
        if 'generationSettings' in config:config['generationSettings']=generation
        connection.execute(flows.update().where(flows.c.id==row['id']).values(settings_json=config))
    for table in ('creative_candidate_feedback','creative_video_suitability','creative_flow_search_runs'):op.drop_table(table)
