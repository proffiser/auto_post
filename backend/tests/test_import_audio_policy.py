"""Offline importer boundary tests; no SQL server, media fetch, or real codecs.

Compile the production functions from the partial source snapshot. Stub modules
are restored after every test; the real importer control flow is exercised.
"""
import ast
import asyncio
import os
import tempfile
import threading
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, patch


SOURCE = Path(__file__).parents[1] / "app/services/studio_import.py"


class ImportDownloadError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Field:
    def __init__(self, name):
        self.name = name

    def __eq__(self, value):
        return self.name, value


class ImportJob:
    id = Field("id")


class CreativeFlow:
    id = Field("id")
    user_id = Field("user_id")


class MediaAsset:
    def __init__(self, **values):
        self.id = uuid.uuid4()
        self.__dict__.update(values)


class Query:
    def __init__(self, model):
        self.model, self.conditions = model, []

    def where(self, *conditions):
        self.conditions.extend(conditions)
        return self

    def with_for_update(self):
        return self


class Session:
    def __init__(self, fixture):
        self.fixture = fixture

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def scalar(self, query):
        row = self.fixture.job if query.model is ImportJob else self.fixture.flow
        if query.model is CreativeFlow:
            self.fixture.flow_queries.append(query.conditions)
        return row if row and all(getattr(row, name) == value for name, value in query.conditions) else None

    async def get(self, model, identifier):
        if model is ImportJob and identifier == self.fixture.job.id:
            return self.fixture.job
        return None

    async def commit(self):
        pass

    async def flush(self):
        pass

    def add(self, value):
        self.fixture.assets.append(value)


def module(name, **values):
    value = types.ModuleType(name)
    value.__dict__.update(values)
    return value


class ImportAudioPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.owner, flow_id = uuid.uuid4(), uuid.uuid4()
        self.flow = types.SimpleNamespace(
            id=flow_id, user_id=self.owner, autopilot_version=2,
            configuration=types.SimpleNamespace(design=types.SimpleNamespace(preserve_original_audio=False)),
            state={"campaignSnapshot": {"name": "Fixture", "design": {"preserveOriginalAudio": True}}},
        )
        self.job = types.SimpleNamespace(
            id=uuid.uuid4(), user_id=self.owner, project_id=None,
            status="queued", source_type=types.SimpleNamespace(value="external_provider"), provider="youtube",
            source_url="https://www.youtube.com/watch?v=fixture0001",
            source_metadata_json={"creativeFlowId": str(flow_id), "productionOperationId": str(uuid.uuid4()), "quarantine": True},
        )
        self.assets, self.calls, self.flow_queries = [], [], []
        self.download_error = None
        self.claim = AsyncMock(return_value=("event", True))
        self.settle, self.progress = AsyncMock(), AsyncMock()
        self.for_owner = AsyncMock(return_value=None)
        self.details = {"metadata_json": {"audioStreams": 0, "audioCodec": None, "videoStreams": 1}, "duration_ms": 1000}

        def campaign(data):
            if not data.get("name"):
                raise ValueError("Missing campaign")
            return types.SimpleNamespace(design=types.SimpleNamespace(
                preserve_original_audio=data.get("design", {}).get("preserveOriginalAudio", True)))

        modules = {name: module(name, __path__=[]) for name in ("app", "app.db", "app.schemas", "app.services")}
        modules.update({
            "app.db.auto_creative_models": module("app.db.auto_creative_models", CreativeFlow=CreativeFlow),
            "app.services.autopilot_config": module("app.services.autopilot_config",
                configuration=lambda flow: flow.configuration, is_autopilot=lambda flow: flow.autopilot_version == 2,
                state=lambda flow: flow.state),
            "app.schemas.autopilot": module("app.schemas.autopilot", CampaignProfile=types.SimpleNamespace(model_validate=campaign)),
            "app.services.resource_processing": module("app.services.resource_processing",
                operation_id=AsyncMock(return_value="production"), claim=self.claim,
                progress=self.progress, failure=AsyncMock()),
            "app.services.resource_ledger": module("app.services.resource_ledger", settle=self.settle),
            "app.services.mining_download": module("app.services.mining_download", download_youtube=self.youtube),
            "app.services.youtube_source_connection": module("app.services.youtube_source_connection", for_owner=self.for_owner),
        })
        self.module_patch = patch.dict("sys.modules", modules)
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        status = types.SimpleNamespace(**{name: name for name in ("queued", "connecting", "cancelled", "validating", "ready", "failed")})
        root = Path(self.directory.name)
        storage = types.SimpleNamespace(path=lambda key: root / key, delete=lambda key: (root / key).unlink(missing_ok=True))
        self.namespace = {
            "asyncio": asyncio, "os": os, "threading": threading, "uuid": uuid,
            "ImportJob": ImportJob, "ImportStatus": status, "ImportDownloadError": ImportDownloadError,
            "MediaAsset": MediaAsset, "StudioProject": object, "StudioAssetType": lambda family: family,
            "StudioAssetStatus": types.SimpleNamespace(ready="ready"),
            "SessionMaker": lambda: Session(self), "select": Query, "utcnow": lambda: "now",
            "_import_slot": asyncio.Semaphore(1), "TEMP_BUCKET": "temp", "IMPORT_BUCKET": "assets",
            "storage": storage, "new_key": lambda owner, filename, prefix: prefix + "/" + filename,
            "settings": types.SimpleNamespace(max_upload_mb=10, max_import_mb=10),
            "analysis_options": lambda project: {"thumbnail": False, "scenes": False, "transcription": False},
            "media_details": AsyncMock(side_effect=lambda *args: {**self.details, "metadata_json": dict(self.details["metadata_json"])}),
            "_progress": AsyncMock(return_value=True), "_attach": AsyncMock(),
            "create_thumbnail": AsyncMock(), "enqueue_auto_analysis": AsyncMock(),
            "download_url": self.direct, "logger": types.SimpleNamespace(exception=lambda *args: None),
        }
        tree = ast.parse(SOURCE.read_text())
        names = {"_video_only_import", "run_import_job", "_fail"}
        selected = [node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
        self.assertEqual({node.name for node in selected}, names)
        exec(compile(ast.Module(body=selected, type_ignores=[]), str(SOURCE), "exec"), self.namespace)

    def transfer(self, provider, url, target, cancelled, on_progress, **options):
        self.calls.append((provider, options))
        self.assertTrue(self.claim.await_count, "Budget must be claimed before media transport")
        if self.download_error:
            raise self.download_error
        data = b"offline-boundary-fixture"
        target.write_bytes(data)
        on_progress(len(data), len(data))
        return {"filename": "fixture.mp4", "family": "video", "bytesDownloaded": len(data),
                "bytesTotal": len(data), "host": "example.invalid", "contentType": "video/mp4"}

    def youtube(self, *args, **options):
        return self.transfer("youtube", *args, **options)

    def direct(self, *args, **options):
        return self.transfer("direct", *args, **options)

    async def run_job(self):
        await self.namespace["run_import_job"](str(self.job.id))

    async def test_flow_design_reaches_transport_and_preserves_connection_and_budget(self):
        connection = object()
        self.for_owner.return_value = connection
        await self.run_job()
        self.assertEqual(self.calls, [("youtube", {"video_only": True, "connection": connection})])
        self.assertEqual(self.for_owner.await_args.args[1], self.owner)
        self.assertEqual(self.claim.await_args.args[1:3], ("SOURCE_DOWNLOAD", {"downloads": 1, "download_bytes": 10 * 1024 * 1024}))
        self.assertEqual(self.job.status, "ready")
        self.assertEqual(self.job.source_metadata_json["acquisitionMode"], "VIDEO_ONLY")
        self.assertIs(self.job.source_metadata_json["originalAudioAcquired"], False)
        self.assertEqual(self.assets[0].metadata_json["acquisitionMode"], "VIDEO_ONLY")
        self.assertIs(self.assets[0].metadata_json["originalAudioAcquired"], False)
        self.assertEqual(self.assets[0].metadata_json["audioStreams"], 0)
        self.assertFalse(any("music" in key.lower() for key in self.assets[0].metadata_json))

    async def test_campaign_design_is_used_when_flow_has_no_override(self):
        self.flow.configuration.design = None
        self.flow.state["campaignSnapshot"]["design"]["preserveOriginalAudio"] = False
        await self.run_job()
        self.assertEqual(self.calls, [("youtube", {"video_only": True})])
        self.assertEqual(self.job.status, "ready")

    async def test_explicit_flow_design_overrides_campaign(self):
        self.flow.configuration.design.preserve_original_audio = True
        self.flow.state["campaignSnapshot"]["design"]["preserveOriginalAudio"] = False
        await self.run_job()
        self.assertEqual(self.calls, [("youtube", {})])
        self.assertNotIn("acquisitionMode", self.job.source_metadata_json)

    async def test_retry_rechecks_current_flow_instead_of_old_job_snapshot(self):
        self.flow.configuration.design.preserve_original_audio = True
        self.download_error = ImportDownloadError("TEST_FAILURE", "Offline fixture")
        await self.run_job()
        self.assertEqual(self.job.status, "failed")
        self.flow.configuration.design.preserve_original_audio = False
        self.download_error = None
        self.job.status = "queued"
        await self.run_job()
        self.assertEqual(self.calls, [("youtube", {}), ("youtube", {"video_only": True})])
        self.assertEqual(self.job.status, "ready")

    async def test_direct_url_fails_before_download_or_budget_claim(self):
        self.job.source_type.value = "direct_url"
        self.job.provider = None
        await self.run_job()
        self.assertEqual(self.job.error_code, "VIDEO_ONLY_SOURCE_UNSUPPORTED")
        self.assertEqual(self.calls, [])
        self.claim.assert_not_awaited()

    async def test_budget_refusal_blocks_transport_and_source_connection(self):
        self.claim.side_effect = ImportDownloadError("RESOURCE_BUDGET_EXHAUSTED", "Offline budget fixture")
        await self.run_job()
        self.assertEqual(self.job.error_code, "RESOURCE_BUDGET_EXHAUSTED")
        self.assertEqual(self.calls, [])
        self.for_owner.assert_not_awaited()

    async def test_foreign_flow_fails_closed_and_lookup_is_owner_scoped(self):
        self.flow.user_id = uuid.uuid4()
        await self.run_job()
        self.assertEqual(self.job.error_code, "SOURCE_FLOW_UNAVAILABLE")
        self.assertIn(("user_id", self.owner), self.flow_queries[0])
        self.assertEqual(self.calls, [])
        self.claim.assert_not_awaited()

    async def test_invalid_campaign_policy_fails_before_transport(self):
        self.flow.configuration.design = None
        self.flow.state["campaignSnapshot"] = {}
        await self.run_job()
        self.assertEqual(self.job.error_code, "SOURCE_AUDIO_POLICY_INVALID")
        self.assertEqual(self.calls, [])
        self.claim.assert_not_awaited()

    async def test_audio_in_downloaded_fixture_is_not_certified_or_saved_as_ready(self):
        self.details["metadata_json"].update(audioStreams=1, audioCodec="aac")
        await self.run_job()
        self.assertEqual(self.job.error_code, "VIDEO_ONLY_VALIDATION_FAILED")
        self.assertEqual(self.job.status, "failed")
        self.assertEqual(self.assets, [])
        self.assertNotIn("originalAudioAcquired", self.job.source_metadata_json)

    async def test_missing_audio_probe_result_fails_closed(self):
        self.details["metadata_json"].pop("audioStreams")
        await self.run_job()
        self.assertEqual(self.job.error_code, "VIDEO_ONLY_VALIDATION_FAILED")
        self.assertEqual(self.assets, [])

    async def test_ordinary_studio_import_keeps_existing_transport_behavior(self):
        self.job.source_metadata_json = {}
        self.job.source_type.value = "direct_url"
        self.job.provider = None
        await self.run_job()
        self.assertEqual(self.calls, [("direct", {})])
        self.assertEqual(self.job.status, "ready")

    async def test_legacy_flow_does_not_inherit_v2_audio_policy(self):
        self.flow.autopilot_version = 1
        await self.run_job()
        self.assertEqual(self.calls, [("youtube", {})])
        self.assertEqual(self.job.status, "ready")

    async def test_persisted_video_only_intent_survives_retry(self):
        self.job.source_metadata_json["acquisitionMode"] = "VIDEO_ONLY"
        self.flow.configuration.design.preserve_original_audio = True
        await self.run_job()
        self.assertEqual(self.calls, [("youtube", {"video_only": True})])


if __name__ == "__main__":
    unittest.main()
