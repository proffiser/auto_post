"""Exercise the actual job_failed coroutine with offline dependency doubles.

No SQL, providers, media or AI calls run. The whole production module is loaded
unchanged; assertions observe item state, retry scheduling and report calls.
"""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


SERVICES = Path(__file__).resolve().parents[1] / 'app' / 'services'
NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
TERMINAL_CODES = (
    'YOUTUBE_VIDEO_ONLY_UNAVAILABLE', 'VIDEO_ONLY_SOURCE_UNSUPPORTED',
    'VIDEO_ONLY_VALIDATION_FAILED', 'SOURCE_FLOW_UNAVAILABLE', 'SOURCE_AUDIO_POLICY_INVALID',
)


def module(name, **members):
    value = ModuleType(name)
    value.__dict__.update(members)
    return value


class VideoOnlyFailurePolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.resource_enabled = False
        self.report = AsyncMock()
        self.resolve = AsyncMock()
        self.stop_and_report = AsyncMock()
        self.session = SimpleNamespace(get=AsyncMock())
        self.operation_type = type('Operation', (), {})
        self.flow_source_type = type('FlowSource', (), {})

        def update_state(flow, **changes):
            flow.saved_state = {**flow.saved_state, **changes}

        def unused(*args, **kwargs):
            raise AssertionError('Unexpected dependency outside job_failed source handling')

        imports = {
            'sqlalchemy': module('sqlalchemy', select=unused),
            'app': module('app', __path__=[]),
            'app.core': module('app.core', __path__=[]),
            'app.db': module('app.db', __path__=[]),
            'app.services': module('app.services', __path__=[]),
            'app.core.config': module('app.core.config', settings=SimpleNamespace()),
            'app.core.errors': module('app.core.errors', Invalid=type('Invalid', (Exception,), {}),
                                      Conflict=type('Conflict', (Exception,), {})),
            'app.db.models': module('app.db.models', CreativeCandidate=object, MediaAsset=object,
                                    StudioMediaJob=object, StudioOutput=object, utcnow=lambda: NOW),
            'app.db.auto_creative_models': module('app.db.auto_creative_models', CreativeFlow=object,
                CreativeFlowJob=object, FlowItem=object, FlowSource=self.flow_source_type, DownloadSourceJob=object),
            'app.db.autopilot_models': module('app.db.autopilot_models', AutoCreativePlacement=object),
            'app.db.resource_models': module('app.db.resource_models', AutoCreativeProductionOperation=self.operation_type),
            'app.services.autopilot_config': module('app.services.autopilot_config', configuration=unused,
                state=lambda flow: dict(flow.saved_state), update_state=update_state,
                strategy_hash=unused, calibrated=unused, effective_approval_mode=unused),
            'app.services.autopilot_exceptions': module('app.services.autopilot_exceptions',
                report=self.report, resolve=self.resolve),
            'app.services.auto_creatives': module('app.services.auto_creatives', utc=lambda value: value),
            'app.services.production_operations': module('app.services.production_operations',
                enabled=lambda: self.resource_enabled, stop_and_report=self.stop_and_report),
        }
        self.stack.enter_context(patch.dict(sys.modules, imports))
        name = '_nerra_video_only_failure_policy_under_test'
        spec = importlib.util.spec_from_file_location(name, SERVICES / 'autopilot_orchestrator.py')
        self.orchestrator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.orchestrator)

    def fixture(self, code, *, stage='SOURCE_DOWNLOAD', attempts=0, operation_id=None, missing_operation_id=False):
        self.report.reset_mock()
        self.resolve.reset_mock()
        self.stop_and_report.reset_mock()
        self.session.get.reset_mock()
        flow = SimpleNamespace(id='flow', saved_state={}, last_error='previous item failure', next_run_at=None)
        item = SimpleNamespace(id='item', kind='IDEA', stage='DOWNLOADING', source_id=None,
            approved_at=None, data_json={'autopilotSourceAttempts': attempts,
                                        'autopilotRetryAt': (NOW + timedelta(minutes=5)).isoformat()})
        values = {'stage': stage, 'error_code': code}
        if not missing_operation_id:
            values['operation_id'] = operation_id
        return flow, item, SimpleNamespace(**values)

    async def fail(self, flow, item, job, **kwargs):
        await self.orchestrator.job_failed(self.session, flow, job, item, 'Source cannot be acquired', **kwargs)

    def assert_terminal(self, flow, item, code):
        self.assertEqual(item.stage, 'SKIPPED')
        self.assertIsNone(item.data_json['autopilotRetryAt'])
        self.assertEqual(item.data_json['autopilotSourceAttempts'], 1)
        self.report.assert_awaited_once()
        self.assertEqual(self.report.await_args.args[2], code)
        self.assertEqual(self.report.await_args.kwargs['category'], 'SOURCE')
        self.assertIs(self.report.await_args.kwargs['retry'], False)
        self.assertIs(self.report.await_args.kwargs['automatic_retry'], False)
        self.assertEqual(self.report.await_args.kwargs['metadata'], {'nextRetryAt': None})
        self.resolve.assert_awaited_once_with(self.session, flow, item=item)
        self.session.get.assert_not_awaited()
        self.assertIsNone(flow.last_error)
        # Reconciliation can continue with other candidates; this is not a
        # scheduled repeat of the rejected source.
        self.assertEqual(flow.next_run_at, NOW + timedelta(minutes=2))

    async def test_video_only_policy_failures_are_terminal_in_all_source_stages(self):
        for code in TERMINAL_CODES:
            for stage in ('SOURCE_DOWNLOAD', 'VIDEO_ACQUISITION', 'VIDEO_ANALYSIS'):
                with self.subTest(code=code, stage=stage):
                    flow, item, job = self.fixture(code, stage=stage)
                    await self.fail(flow, item, job)
                    self.assert_terminal(flow, item, code)

    async def test_transient_source_failure_preserves_existing_exponential_backoff(self):
        for previous_attempts, delay in ((0, 120), (1, 240)):
            with self.subTest(previous_attempts=previous_attempts):
                flow, item, job = self.fixture('YOUTUBE_DOWNLOAD_FAILED', attempts=previous_attempts)
                await self.fail(flow, item, job)
                expected_retry = NOW + timedelta(seconds=delay)
                self.assertEqual(item.stage, 'NEEDS_ATTENTION')
                self.assertEqual(item.data_json['autopilotSourceAttempts'], previous_attempts + 1)
                self.assertEqual(datetime.fromisoformat(item.data_json['autopilotRetryAt']), expected_retry)
                self.assertIs(self.report.await_args.kwargs['retry'], True)
                self.assertIs(self.report.await_args.kwargs['automatic_retry'], True)
                self.assertEqual(self.report.await_args.kwargs['metadata'], {'nextRetryAt': expected_retry.isoformat()})
                self.resolve.assert_not_awaited()

    async def test_transient_source_failure_keeps_the_three_attempt_ceiling(self):
        flow, item, job = self.fixture('YOUTUBE_DOWNLOAD_FAILED', attempts=2)
        await self.fail(flow, item, job)
        self.assertEqual(item.stage, 'SKIPPED')
        self.assertEqual(item.data_json['autopilotSourceAttempts'], 3)
        self.assertIsNone(item.data_json['autopilotRetryAt'])
        self.assertIs(self.report.await_args.kwargs['automatic_retry'], False)

    async def test_transient_failure_respects_a_longer_explicit_retry_delay(self):
        flow, item, job = self.fixture('YOUTUBE_DOWNLOAD_FAILED')
        await self.fail(flow, item, job, retry_after=600)
        self.assertEqual(datetime.fromisoformat(item.data_json['autopilotRetryAt']), NOW + timedelta(minutes=10))
        self.assertIs(self.report.await_args.kwargs['automatic_retry'], True)

    async def test_resource_control_accepts_synthetic_jobs_without_operation_id(self):
        self.resource_enabled = True
        for code in TERMINAL_CODES:
            with self.subTest(code=code):
                flow, item, job = self.fixture(code, missing_operation_id=True)
                await self.fail(flow, item, job)
                self.assert_terminal(flow, item, code)
                self.stop_and_report.assert_not_awaited()

    async def test_resource_control_without_operation_id_keeps_transient_retry(self):
        self.resource_enabled = True
        flow, item, job = self.fixture('YOUTUBE_DOWNLOAD_FAILED', missing_operation_id=True)
        await self.fail(flow, item, job)
        self.assertEqual(item.stage, 'NEEDS_ATTENTION')
        self.assertEqual(datetime.fromisoformat(item.data_json['autopilotRetryAt']), NOW + timedelta(seconds=120))
        self.assertIs(self.report.await_args.kwargs['automatic_retry'], True)
        self.stop_and_report.assert_not_awaited()

    async def test_existing_operation_infrastructure_stop_is_preserved(self):
        self.resource_enabled = True
        operation = SimpleNamespace(id='operation')
        self.session.get.return_value = operation
        flow, item, job = self.fixture('INSUFFICIENT_SPACE', operation_id=operation.id)
        await self.fail(flow, item, job)
        self.session.get.assert_awaited_once_with(self.operation_type, operation.id)
        self.stop_and_report.assert_awaited_once_with(
            self.session, flow, operation, 'INFRASTRUCTURE_BLOCKED', 'INSUFFICIENT_SPACE', 'Source cannot be acquired')
        self.report.assert_not_awaited()
        self.assertEqual(item.data_json['autopilotSourceAttempts'], 0)


if __name__ == '__main__':
    unittest.main()
