"""Offline boundary coverage of actual acquisition/retry function bodies.

SQL and external services are stubs; no source media is fetched. Module patches
are restored per test so these tests can also run beside the application suite.
"""
import ast
import math
import tempfile
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from unittest.mock import AsyncMock, patch


SERVICES = Path(__file__).parents[1] / "app/services"


class Field:
    def __init__(self, name): self.name = name
    def __eq__(self, value): return (self.name, "eq", value)
    def __ne__(self, value): return (self.name, "ne", value)
    def in_(self, values): return (self.name, "in", values)
    def not_in(self, values): return (self.name, "not_in", values)
    def desc(self): return self


class ModelMeta(type):
    def __getattr__(cls, name): return Field(cls.__name__ + "." + name)


class Model(metaclass=ModelMeta):
    def __init__(self, **values):
        self.id = uuid.uuid4()
        self.source_metadata_json = {}
        self.media_asset_id = None
        self.provider = None
        self.__dict__.update(values)


class ImportJob(Model): pass
class CreativeFlow(Model): pass
class CreativeCandidate(Model): pass
class FlowItem(Model): pass
class FlowSource(Model): pass
class DownloadSourceJob(Model): pass
class VideoSuitabilityAnalysis(Model): pass
class MediaAsset(Model): pass
class StudioMediaJob(Model): pass


class ImportStatus(str, Enum):
    queued = "queued"
    ready = "ready"
    failed = "failed"
    cancelled = "cancelled"


class ImportSourceType(str, Enum):
    external_provider = "external_provider"
    direct_url = "direct_url"


class Invalid(Exception):
    def __init__(self, detail, code="INVALID"):
        super().__init__(detail)
        self.detail, self.code = detail, code


class Query:
    def __init__(self, *models): self.models, self.conditions = models, []
    def where(self, *conditions): self.conditions.extend(conditions); return self
    def with_for_update(self): return self
    def order_by(self, *args): return self
    def limit(self, *args): return self


class Session:
    def __init__(self):
        self.rows, self.scalar_results, self.added = {}, [], []

    def remember(self, row): self.rows[type(row), row.id] = row
    async def get(self, model, identifier): return self.rows.get((model, identifier))
    async def scalar(self, query):
        if not self.scalar_results: raise AssertionError("Unexpected SQL boundary")
        return self.scalar_results.pop(0)
    async def execute(self, query): return None
    async def refresh(self, row): pass
    async def flush(self): pass
    async def commit(self): pass
    def add(self, row): self.added.append(row); self.remember(row)


def module(name, **values):
    value = types.ModuleType(name)
    value.__dict__.update(values)
    return value


def load_functions(path, names, namespace):
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    if {node.name for node in nodes} != set(names): raise AssertionError("Missing production function")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)


class ImportReusePolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.owner, self.other_flow = uuid.uuid4(), uuid.uuid4()
        self.flow = CreativeFlow(user_id=self.owner, status="ACTIVE", autopilot_version=2,
            settings_json={"autopilot": {"productionOperationId": str(uuid.uuid4())}},
            configuration=types.SimpleNamespace(design=types.SimpleNamespace(preserve_original_audio=False)))
        self.candidate = CreativeCandidate(user_id=self.owner, provider="youtube", url="https://www.youtube.com/watch?v=fixture0001",
            title="Fixture", metadata_json={"rightsStatus": "OWNED"}, usage_type="OWNED")
        self.gate = VideoSuitabilityAnalysis(status="QUEUED", asset_id=None, import_job_id=None,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        self.item = FlowItem(creative_flow_id=self.flow.id, candidate_id=self.candidate.id, kind="IDEA", stage="CHECKING",
            data_json={"videoGateId": str(self.gate.id)}, analysis_job_id=None, source_id=None, error_message=None)
        self.op = DownloadSourceJob(status="QUEUED", import_job_id=None, error_code=None, attempt=1)
        self.payload = types.SimpleNamespace(usage_mode="DIRECT_SOURCE", retry=True, rights_confirmed=False)
        self.session = Session()
        for row in (self.flow, self.candidate, self.gate, self.item, self.op): self.session.remember(row)
        self.cached = AsyncMock(return_value=None)
        self.advance, self.queue, self.report = AsyncMock(), AsyncMock(), AsyncMock()
        self.search_brief = None
        self.current_gate = AsyncMock(side_effect=lambda *args: self.gate)
        self.service = module("app.services.auto_creatives", config=lambda flow: types.SimpleNamespace(search_brief=self.search_brief),
            validate_generation=lambda flow: None, queue_job=self.queue)
        root = Path(self.directory.name)
        common = {
            "uuid": uuid, "select": Query, "ImportJob": ImportJob, "ImportStatus": ImportStatus,
            "ImportSourceType": ImportSourceType, "CreativeFlow": CreativeFlow, "CreativeCandidate": CreativeCandidate,
            "FlowItem": FlowItem, "FlowSource": FlowSource, "DownloadSourceJob": DownloadSourceJob,
            "VideoSuitabilityAnalysis": VideoSuitabilityAnalysis, "MediaAsset": MediaAsset, "StudioMediaJob": StudioMediaJob,
            "StudioAssetStatus": types.SimpleNamespace(ready="ready"), "Invalid": Invalid, "Conflict": Invalid, "NotFound": Invalid,
            "ImportDownloadError": Invalid, "storage": types.SimpleNamespace(path=lambda key: root / key),
            "utcnow": lambda: datetime.now(timezone.utc), "DIRECT_RIGHTS": {"OWNED"}, "advance_download": self.advance,
            "operation_data": AsyncMock(return_value={"status": "QUEUED"}),
        }
        self.sources = dict(common)
        load_functions(SERVICES / "auto_creative_sources.py", {"rights", "import_matches_flow", "request_creation", "prepare_download", "fail_download"}, self.sources)
        self.search = dict(common)
        load_functions(SERVICES / "auto_creative_search.py", {"acquire_for_gate"}, self.search)
        self.importer = dict(common)
        load_functions(SERVICES / "studio_import.py", {"_video_only_import"}, self.importer)
        orchestrator = {**common, "math": math, "timedelta": timedelta, "report": self.report,
            "resolve": AsyncMock(), "event": lambda *args, **kwargs: None, "state": lambda flow: {},
            "update_state": lambda *args, **kwargs: None, "_time": lambda value: None}
        load_functions(SERVICES / "autopilot_orchestrator.py", {"job_failed"}, orchestrator)
        modules = {name: module(name, __path__=[]) for name in ("app", "app.db", "app.services", "app.schemas")}
        modules.update({
            "app.db.auto_creative_models": module("app.db.auto_creative_models", CreativeFlow=CreativeFlow),
            "app.services.auto_creative_sources": module("app.services.auto_creative_sources",
                cached_import_asset=self.cached, import_matches_flow=self.sources["import_matches_flow"]),
            "app.services.auto_creative_search": module("app.services.auto_creative_search", current_gate=self.current_gate,
                stale_ocr_failure=lambda gate: False, request_video_check=AsyncMock()),
            "app.services.auto_creatives": self.service,
            "app.services.autopilot_optimization": module("app.services.autopilot_optimization", require_deficit=AsyncMock()),
            "app.services.autopilot_source_rights": module("app.services.autopilot_source_rights", require_selected_file=AsyncMock()),
            "app.services.production_operations": module("app.services.production_operations", enabled=lambda: True),
            "app.services.creative_mining_provider": module("app.services.creative_mining_provider", youtube_id_from_url=lambda url: "fixture0001"),
            "app.services.autopilot_config": module("app.services.autopilot_config", is_autopilot=lambda flow: flow.autopilot_version == 2,
                configuration=lambda flow: flow.configuration, state=lambda flow: flow.settings_json["autopilot"]),
            "app.services.autopilot_orchestrator": module("app.services.autopilot_orchestrator", job_failed=orchestrator["job_failed"]),
        })
        self.modules = patch.dict("sys.modules", modules)
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def old_import(self, *, status=ImportStatus.queued, flow_id="other", source_type=ImportSourceType.external_provider, metadata=None):
        if metadata is None:
            origin = self.other_flow if flow_id == "other" else flow_id
            metadata = {"creativeFlowId": str(origin)} if origin is not None else {}
        job = ImportJob(user_id=self.owner, source_url=self.candidate.url, source_type=source_type,
            provider="youtube" if source_type == ImportSourceType.external_provider else None, status=status,
            source_metadata_json=dict(metadata), progress=50, finished_at="old", error_code="OLD", error_message="old")
        self.session.remember(job)
        return job

    async def acquire(self, previous):
        self.session.scalar_results = [previous]
        await self.search["acquire_for_gate"](self.session, self.flow, self.item)

    async def prepare(self, previous):
        self.session.scalar_results = [self.op, self.candidate, previous]
        await self.sources["prepare_download"](self.session, self.flow, self.item)

    async def request_retry(self):
        self.session.scalar_results = [self.candidate, self.op]
        return await self.sources["request_creation"](self.session, self.flow, self.item, self.payload, self.owner)

    async def assert_new_current_flow_import(self, old):
        job = self.session.added[-1]
        self.assertIsInstance(job, ImportJob)
        self.assertNotEqual(job.id, old.id)
        self.assertEqual(job.source_metadata_json["creativeFlowId"], str(self.flow.id))
        self.assertEqual(job.source_type, ImportSourceType.external_provider)
        self.assertEqual(job.provider, "youtube")
        self.session.scalar_results = [self.flow]
        self.assertTrue(await self.importer["_video_only_import"](self.session, job))
        return job

    async def test_acquisition_does_not_take_over_foreign_queued_import(self):
        old = self.old_import()
        metadata = dict(old.source_metadata_json)
        await self.acquire(old)
        new = await self.assert_new_current_flow_import(old)
        self.assertEqual(self.gate.import_job_id, new.id)
        self.assertEqual(old.source_metadata_json, metadata)
        self.assertEqual(old.status, ImportStatus.queued)

    async def test_acquisition_does_not_inherit_studio_import_without_flow(self):
        old = self.old_import(flow_id=None)
        await self.acquire(old)
        await self.assert_new_current_flow_import(old)
        self.assertEqual(old.source_metadata_json, {})

    async def test_acquisition_reuses_actual_same_flow_import(self):
        old = self.old_import(flow_id=self.flow.id)
        await self.acquire(old)
        self.assertEqual(self.gate.import_job_id, old.id)
        self.assertEqual(self.session.added, [])
        self.assertEqual(old.source_metadata_json["creativeFlowId"], str(self.flow.id))

    async def test_wrong_provider_pending_import_is_not_reused(self):
        old = self.old_import(flow_id=self.flow.id, source_type=ImportSourceType.direct_url)
        await self.acquire(old)
        await self.assert_new_current_flow_import(old)
        self.assertEqual(old.source_type, ImportSourceType.direct_url)

    async def test_ready_library_asset_remains_reusable_without_metadata_rebinding(self):
        old = self.old_import(status=ImportStatus.ready)
        asset = MediaAsset(user_id=self.owner, status="ready", source_path="cached.mp4")
        (Path(self.directory.name) / asset.source_path).write_bytes(b"local fixture")
        self.cached.return_value = old, asset
        metadata = dict(old.source_metadata_json)
        await self.acquire(None)
        self.assertEqual(self.gate.status, "ACQUIRED")
        self.assertEqual(self.gate.asset_id, asset.id)
        self.assertEqual(old.source_metadata_json, metadata)
        self.assertEqual(self.session.added, [])

    async def test_foreign_failed_provider_import_is_not_requeued_by_source_creation(self):
        old = self.old_import(status=ImportStatus.failed)
        await self.prepare(old)
        new = await self.assert_new_current_flow_import(old)
        self.assertEqual(self.op.import_job_id, new.id)
        self.assertEqual(old.status, ImportStatus.failed)
        self.assertEqual(old.error_code, "OLD")

    async def test_studio_failed_import_is_not_requeued_by_source_creation(self):
        old = self.old_import(status=ImportStatus.failed, flow_id=None)
        await self.prepare(old)
        await self.assert_new_current_flow_import(old)
        self.assertEqual(old.status, ImportStatus.failed)

    async def test_same_flow_failed_provider_import_keeps_existing_retry_path(self):
        old = self.old_import(status=ImportStatus.failed, flow_id=self.flow.id)
        await self.prepare(old)
        self.assertEqual(self.op.import_job_id, old.id)
        self.assertEqual(old.status, ImportStatus.queued)
        self.assertIsNone(old.error_code)
        self.assertEqual(self.session.added, [])

    async def test_real_same_flow_ready_retry_stays_bound_through_prepare(self):
        old = self.old_import(status=ImportStatus.ready, flow_id=self.flow.id)
        old.media_asset_id = uuid.uuid4()
        self.op.status, self.op.error_code, self.op.import_job_id = "FAILED", "SOURCE_FILE_INVALID", old.id
        await self.request_retry()
        self.assertEqual(old.status, ImportStatus.queued)
        self.assertIsNone(old.media_asset_id)
        await self.prepare(old)
        self.assertEqual(self.op.import_job_id, old.id)
        self.assertEqual(self.session.added, [])

    async def test_old_synthetic_ready_import_cannot_become_direct_url_fetch(self):
        old = self.old_import(status=ImportStatus.ready, source_type=ImportSourceType.direct_url,
            metadata={"videoGateId": str(self.gate.id)})
        retained = old.media_asset_id = uuid.uuid4()
        self.op.status, self.op.error_code, self.op.import_job_id = "FAILED", "SOURCE_VALIDATION_TIMEOUT", old.id
        with self.assertRaises(Invalid) as caught: await self.request_retry()
        self.assertEqual(caught.exception.code, "SOURCE_FILE_INVALID")
        self.assertEqual(old.status, ImportStatus.ready)
        self.assertEqual(old.media_asset_id, retained)
        self.assertEqual(self.op.status, "FAILED")
        self.queue.assert_not_awaited()
        self.assertEqual(self.session.added, [])

    async def test_new_synthetic_import_keeps_ready_file_for_matching_gate_local_retry(self):
        self.search_brief = object()
        self.gate.status, self.gate.asset_id = "PASS", uuid.uuid4()
        self.session.scalar_results = [self.op, self.candidate]
        await self.sources["prepare_download"](self.session, self.flow, self.item)
        retained = self.session.added[-1]
        self.assertEqual(retained.source_metadata_json["creativeFlowId"], str(self.flow.id))
        self.assertIs(retained.source_metadata_json["retainedAssetOnly"], True)
        self.assertEqual(self.gate.import_job_id, retained.id)
        self.assertEqual(self.op.import_job_id, retained.id)
        retained_asset = retained.media_asset_id
        self.op.status, self.op.error_code = "FAILED", "SOURCE_VALIDATION_TIMEOUT"
        await self.request_retry()
        self.session.scalar_results = [self.op, self.candidate]
        await self.sources["prepare_download"](self.session, self.flow, self.item)
        self.assertEqual(len(self.session.added), 1)
        self.assertEqual(retained.status, ImportStatus.ready)
        self.assertEqual(retained.media_asset_id, retained_asset)
        self.assertEqual(self.gate.import_job_id, retained.id)
        self.assertEqual(self.op.import_job_id, retained.id)
        self.assertFalse(any(job.status == ImportStatus.queued for job in self.session.added))

    async def test_foreign_ready_import_is_not_mutated_for_network_retry(self):
        old = self.old_import(status=ImportStatus.ready)
        self.op.status, self.op.error_code, self.op.import_job_id = "FAILED", "SOURCE_FILE_INVALID", old.id
        with self.assertRaises(Invalid): await self.request_retry()
        self.assertEqual(old.status, ImportStatus.ready)
        self.assertEqual(old.source_metadata_json["creativeFlowId"], str(self.other_flow))
        self.queue.assert_not_awaited()

    async def test_fail_download_reports_video_only_error_with_resource_control_enabled(self):
        await self.sources["fail_download"](self.session, self.item, self.op,
            "VIDEO_ONLY_VALIDATION_FAILED", "Offline fixture", blocked=True)
        self.assertEqual(self.op.error_code, "VIDEO_ONLY_VALIDATION_FAILED")
        self.assertEqual(self.op.status, "BLOCKED")
        self.assertEqual(self.item.stage, "SKIPPED")
        self.assertEqual(self.report.await_args.args[2], "VIDEO_ONLY_VALIDATION_FAILED")
        self.assertFalse(self.report.await_args.kwargs["retry"])
        self.assertEqual(self.session.added, [])


if __name__ == "__main__":
    unittest.main()
