"""Offline understanding/confirmation tests; actual models/functions, no AI or SQL."""
import ast
import json
import types
import unittest
import uuid
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, patch

from pydantic import BaseModel, ConfigDict, Field, model_validator


BACKEND = Path(__file__).parents[1]


def load_definitions(path, names, namespace):
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    if {node.name for node in nodes} != set(names): raise AssertionError("Missing production definition")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)


def camel(name):
    head, *tail = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in tail)


class StrictModel(BaseModel):
    model_config = ConfigDict(alias_generator=camel, populate_by_name=True, extra="forbid")


class Conflict(Exception):
    def __init__(self, detail, code):
        super().__init__(detail)
        self.code = code


class Invalid(Conflict):
    pass


class SourceDocument:
    def __init__(self, data):
        self.data = deepcopy(data)
        self.source_asset_ids = self.data.get("sourceAssetIds", [])
        self.source_channel_ids = self.data.get("sourceChannelIds", [])
        self.source_policy = self.data.get("sourcePolicy", "EXPLICIT_SOURCES")
        self.source_rights_confirmed = self.data.get("sourceRightsConfirmed", False)
    def model_dump(self, **kwargs): return deepcopy(self.data)


def module(name, **values):
    value = types.ModuleType(name)
    value.__dict__.update(values)
    return value


class UnderstandingOutputDesignTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema_path = BACKEND / "app/schemas/autopilot.py"
        models = {"__name__": __name__, "StrictModel": StrictModel, "BaseModel": BaseModel,
            "ConfigDict": ConfigDict, "Field": Field, "model_validator": model_validator,
            "Literal": Literal, "UUID": uuid.UUID, "BannerPlacement": BaseModel, "Localization": BaseModel}
        load_definitions(schema_path, {"DesignProfile", "CampaignProfile"}, models)
        self.Design, self.Campaign = models["DesignProfile"], models["CampaignProfile"]
        campaign = self.Campaign(name="Preview campaign", description="Campaign context")
        self.source = {"topicDescription": "Penalty Shoot-out Street Evoplay DEMO gameplay",
            "negativeDescription": "FIFA and real football", "sourceChannelIds": [], "sourcePolicy": "OPEN_LICENSES"}
        self.cfg = types.SimpleNamespace(strategy=SourceDocument(self.source),
            design=self.Design(preserveOriginalAudio=False, musicAssetId=None))
        self.flow = types.SimpleNamespace(id=uuid.uuid4(), user_id=uuid.uuid4(), configuration=self.cfg,
            saved={"campaignSnapshot": campaign.model_dump(mode="json", by_alias=True),
                "interpretation": {"excluded": ["OLD_MUSIC_BAN"]},
                "contentFeedback": [{"comment": "OLD_SOUND_FEEDBACK"}]})
        self.original_campaign = deepcopy(self.flow.saved["campaignSnapshot"])
        self.session = types.SimpleNamespace(refresh=AsyncMock(), flush=AsyncMock())
        self.examples = [{"type": "POSITIVE_EXAMPLE", "title": "Penalty gameplay", "basis": "METADATA_ONLY"}]
        self.saved_updates = []

        def update_state(flow, **values):
            self.saved_updates.append(deepcopy(values))
            flow.saved.update(values)

        self.namespace = {"__name__": __name__, "BaseModel": BaseModel, "ConfigDict": ConfigDict, "Field": Field,
            "CampaignProfile": self.Campaign, "DesignProfile": self.Design, "deepcopy": deepcopy,
            "Conflict": Conflict, "Invalid": Invalid, "utcnow": lambda: datetime.now(UTC), "require_enabled": lambda: None,
            "configuration": lambda flow: flow.configuration, "state": lambda flow: flow.saved,
            "strategy_hash": lambda cfg: json.dumps(cfg.strategy.model_dump(), sort_keys=True), "update_state": update_state}
        load_definitions(BACKEND / "app/services/autopilot_service.py",
            {"StrategyInterpretation", "_interpretation_context", "understand", "confirm"}, self.namespace)
        response = self.namespace["StrategyInterpretation"](summary="Точное демо игры Penalty Shoot-out Street",
            suitable=["Демонстрационный игровой процесс"], excluded=["FIFA"], visual_style="Без исходного звука и добавленной музыки", clarification=[])
        self.ask = AsyncMock(return_value=response)
        modules = {name: module(name, __path__=[]) for name in ("app", "app.services")}
        modules.update({
            "app.services.autopilot_preferences": module("app.services.autopilot_preferences",
                example_evidence=AsyncMock(return_value=deepcopy(self.examples))),
            "app.services.creative_search": module("app.services.creative_search", ask_model=self.ask),
        })
        self.modules = patch.dict("sys.modules", modules)
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def payload(self):
        return json.loads(self.ask.await_args.args[2][0]["text"])

    async def test_flow_silent_override_replaces_campaign_defaults_without_becoming_source_filter(self):
        await self.namespace["understand"](self.session, self.flow)
        payload = self.payload()
        self.assertIs(self.original_campaign["design"]["preserveOriginalAudio"], True)
        self.assertEqual(self.original_campaign["design"]["musicVolume"], .25)
        self.assertIs(payload["outputDesign"]["preserveOriginalAudio"], False)
        self.assertIsNone(payload["outputDesign"]["musicAssetId"])
        self.assertNotIn("design", payload["campaign"])
        self.assertEqual(payload["strategy"], self.source)
        self.assertEqual(payload["examples"], self.examples)
        self.assertNotIn("OLD_MUSIC_BAN", json.dumps(payload))
        self.assertNotIn("OLD_SOUND_FEEDBACK", json.dumps(payload))
        instructions = self.ask.await_args.args[3]
        self.assertIn("Do not turn output audio choices into source exclusions", instructions)
        self.assertIn("do not suggest retaining original audio, even at low volume", instructions)
        self.assertIn("musicVolume alone does not select or authorize music", instructions)
        self.assertEqual(self.ask.await_args.kwargs, {"owner": self.flow.user_id, "flow_id": self.flow.id})
        self.assertEqual(self.flow.saved["campaignSnapshot"], self.original_campaign)
        self.assertEqual(self.cfg.strategy.model_dump(), self.source)
        self.assertIs(self.cfg.design.preserve_original_audio, False)
        self.assertEqual(self.saved_updates[0]["exampleEvidence"]["items"], self.examples)
        for snapshot in ({}, {"legacyCampaignField": {"rules": ["Keep this rule"]},
                              "design": {"obsoleteDesignField": "Ignored by the flow override"}}):
            with self.subTest(snapshot=snapshot):
                self.flow.saved["campaignSnapshot"] = deepcopy(snapshot)
                self.ask.reset_mock()
                await self.namespace["understand"](self.session, self.flow)
                payload = self.payload()
                self.assertIs(payload["outputDesign"]["preserveOriginalAudio"], False)
                self.assertEqual(payload["campaign"], {key: value for key, value in snapshot.items() if key != "design"})
                self.assertEqual(payload["strategy"], self.source)
                self.assertEqual(self.flow.saved["campaignSnapshot"], snapshot)

    async def test_campaign_design_is_the_fallback_only_without_a_flow_override(self):
        self.cfg.design = None
        await self.namespace["understand"](self.session, self.flow)
        payload = self.payload()
        self.assertEqual(payload["outputDesign"], self.original_campaign["design"])
        self.assertIs(payload["outputDesign"]["preserveOriginalAudio"], True)
        self.assertEqual(payload["strategy"]["negativeDescription"], self.source["negativeDescription"])
        self.assertNotIn("design", payload["campaign"])

    async def test_output_context_change_during_understanding_rejects_stale_result_without_changing_strategy_hash(self):
        fingerprint = self.namespace["strategy_hash"](self.cfg)

        async def change_design(flow):
            flow.configuration.design = self.Design(preserveOriginalAudio=True)

        async def change_nested_campaign_rule(flow):
            flow.saved["campaignSnapshot"]["forbiddenClaims"].append("New campaign rule")

        for edit in (change_design, change_nested_campaign_rule):
            with self.subTest(edit=edit.__name__):
                self.cfg.design = self.Design(preserveOriginalAudio=False)
                self.flow.saved["campaignSnapshot"] = deepcopy(self.original_campaign)
                self.session.refresh.side_effect = edit
                with self.assertRaises(Conflict) as caught:
                    await self.namespace["understand"](self.session, self.flow)
                self.assertEqual(caught.exception.code, "STRATEGY_STALE")
                self.assertEqual(self.namespace["strategy_hash"](self.cfg), fingerprint)
                self.assertIs(self.payload()["outputDesign"]["preserveOriginalAudio"], False)
                self.assertEqual(self.payload()["campaign"]["forbiddenClaims"], [])
                self.assertEqual(self.saved_updates, [])
                self.assertEqual(self.flow.saved["interpretation"], {"excluded": ["OLD_MUSIC_BAN"]})

    async def test_empty_clarifications_allow_confirmation_without_granting_source_rights(self):
        self.cfg.strategy = SourceDocument({**self.source, "sourcePolicy": "EXPLICIT_SOURCES",
            "sourceAssetIds": [], "sourceRightsConfirmed": False})
        result = await self.namespace["understand"](self.session, self.flow)
        self.assertEqual(result.clarification, [])
        self.assertIsNone(self.flow.saved["confirmedStrategyHash"])
        fingerprint = self.namespace["strategy_hash"](self.cfg)

        await self.namespace["confirm"](self.session, self.flow, fingerprint)

        self.assertEqual(self.flow.saved["confirmedStrategyHash"], fingerprint)
        self.assertEqual(self.flow.saved["confirmedBy"], str(self.flow.user_id))
        self.assertEqual(self.flow.saved["interpretation"]["clarification"], [])
        self.assertIs(self.cfg.strategy.source_rights_confirmed, False)
        self.assertEqual(self.cfg.strategy.source_channel_ids, [])
        self.assertEqual(self.cfg.strategy.source_asset_ids, [])
        self.session.flush.assert_awaited_once()

    async def test_nonempty_clarifications_remain_unchanged_and_block_confirmation(self):
        for clarification in (["Какую из двух разных игр нужно искать?"],
                ["Требуется законченный эпизод длительностью 15–30 секунд без звука."]):
            with self.subTest(clarification=clarification):
                self.ask.return_value = self.ask.return_value.model_copy(update={"clarification": clarification})
                result = await self.namespace["understand"](self.session, self.flow)
                self.assertEqual(result.clarification, clarification)
                self.assertEqual(self.flow.saved["interpretation"]["clarification"], clarification)
                fingerprint = self.namespace["strategy_hash"](self.cfg)
                with self.assertRaises(Invalid) as caught:
                    await self.namespace["confirm"](self.session, self.flow, fingerprint)
                self.assertEqual(caught.exception.code, "STRATEGY_CLARIFICATION_REQUIRED")
                self.assertIsNone(self.flow.saved["confirmedStrategyHash"])
                self.session.flush.assert_not_awaited()

    async def test_empty_clarifications_do_not_bypass_selected_source_rights(self):
        for selected in ({"sourceChannelIds": ["UC" + "a" * 22]},
                {"sourceAssetIds": [str(uuid.uuid4())]}):
            with self.subTest(selected=selected):
                self.cfg.strategy = SourceDocument({**self.source, "sourcePolicy": "EXPLICIT_SOURCES",
                    "sourceRightsConfirmed": False, **selected})
                await self.namespace["understand"](self.session, self.flow)
                fingerprint = self.namespace["strategy_hash"](self.cfg)
                with self.assertRaises(Invalid) as caught:
                    await self.namespace["confirm"](self.session, self.flow, fingerprint)
                self.assertEqual(caught.exception.code, "SOURCE_RIGHTS_REQUIRED")
                self.assertIsNone(self.flow.saved["confirmedStrategyHash"])
                self.session.flush.assert_not_awaited()

    async def test_empty_clarifications_do_not_allow_confirmation_of_changed_topic(self):
        await self.namespace["understand"](self.session, self.flow)
        fingerprint = self.namespace["strategy_hash"](self.cfg)
        self.cfg.strategy = SourceDocument({**self.source, "topicDescription": "A different game"})

        with self.assertRaises(Conflict) as caught:
            await self.namespace["confirm"](self.session, self.flow, fingerprint)

        self.assertEqual(caught.exception.code, "STRATEGY_STALE")
        self.assertIsNone(self.flow.saved["confirmedStrategyHash"])
        self.session.flush.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
