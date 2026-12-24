import importlib.util
from pathlib import Path
from sqlalchemy import create_engine,inspect,text
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_additive_migration_preserves_existing_data_and_matches_models():
    from app.db.base import Base
    path=Path(__file__).parents[1]/'app/alembic/versions/0046_ai_optimization.py'
    spec=importlib.util.spec_from_file_location('ai_migration',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    engine=create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('create table protected_media (id integer primary key, path text not null)'))
        conn.execute(text("insert into protected_media values (1,'retained-preview.mp4')"))
        module.op=Operations(MigrationContext.configure(conn));module.upgrade()
        actual=inspect(conn)
        tables=[t for t in actual.get_table_names() if t.startswith('ai_')]
        assert len(tables)==6
        for name in tables:
            # 0046 is immutable. Operation correlation is added by 0047.
            expected=set(Base.metadata.tables[name].columns.keys())-({'operation_id'} if name=='ai_usage_events' else set())
            assert {c['name'] for c in actual.get_columns(name)}==expected
        module.downgrade()
        assert conn.scalar(text('select path from protected_media where id=1'))=='retained-preview.mp4'
