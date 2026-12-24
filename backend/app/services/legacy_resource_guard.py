"""Do not let unmigrated producers bypass operation accounting and hard caps."""
from app.core.errors import Invalid

CODE='LEGACY_RESOURCE_CONTROL_REQUIRED'
MESSAGE=('Старый поток остановлен: поиск и создание роликов должны выполняться '
    'через управляемый автопилот с бюджетом. Перенесите настройки потока; сохранённые материалы доступны.')
PRODUCTION_STAGES=frozenset({'DISCOVERY','STUDIO_REPEAT','VARIANT_PLANNING','WINNER_MUTATION',
    'VIDEO_ACQUISITION','VIDEO_ANALYSIS','SOURCE_DOWNLOAD','ADVANCE','PUBLICATION_CAPTION','FINAL_CAPTION'})


def uncontrolled(flow):
    from app.services.production_operations import enabled
    from app.services.autopilot_config import is_autopilot
    return enabled() and not is_autopilot(flow)


def require_controlled(flow,stage='DISCOVERY'):
    if stage in PRODUCTION_STAGES and uncontrolled(flow):raise Invalid(MESSAGE,CODE)


def hold_uncontrolled(flow):
    if not uncontrolled(flow):return False
    flow.status='NEEDS_ATTENTION';flow.last_error=MESSAGE;flow.next_run_at=None
    return True
