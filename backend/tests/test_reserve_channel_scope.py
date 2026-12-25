"""Offline reserve/admission boundaries using production function bodies.

No SQL server, provider request, AI request, or media I/O is performed. The
partial snapshot fallback is unnecessary when these tests run in the full repo.
"""
import ast
import types
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch


SERVICES = Path(__file__).parents[1] / "app/services"
SNAPSHOT = Path(__file__).parents[3] / "nerra-code-snapshot/backend/app/services"
CHANNEL = "UC14e8mgpt2xlNa9Sh9NHSmQ"
OTHER_CHANNEL = "UC" + "B" * 22


class Field:
    def __init__(self, name): self.name = name
    def __eq__(self, value): return (self.name, "eq", value)
    def in_(self, values): return (self.name, "in", values)
    def desc(self): return self
    def nullslast(self): return self


class ModelMeta(type):
    def __getattr__(cls, name): return Field(name)


class Model(metaclass=ModelMeta):
    def __init__(self, **values):
        self.id = uuid.uuid4()
        self.__dict__.update(values)


class CandidateReserve(Model): pass
class CreativeCandidate(Model): pass
class FlowItem(Model): pass
class Budget(Model): pass
class CreativeSearchRun(Model): pass


class Query:
    def __init__(self, model): self.model, self.conditions, self.count = model, [], None
    def where(self, *conditions): self.conditions.extend(conditions); return self
    def order_by(self, *args): return self
    def limit(self, count): self.count = count; return self


class Session:
    def __init__(self): self.rows, self.added = {}, []
    def seed(self, row): self.rows.setdefault(type(row), []).append(row)
    def add(self, row): self.seed(row); self.added.append(row)
    async def get(self, model, identifier):
        return next((row for row in self.rows.get(model, []) if row.id == identifier), None)
    async def scalars(self, query):
        def matches(row):
            return all(getattr(row, name) == value if op == "eq" else getattr(row, name) in value
                       for name, op, value in query.conditions)
        return [row for row in self.rows.get(query.model, []) if matches(row)][:query.count]
    async def scalar(self, query):
        rows = await self.scalars(query)
        return rows[0] if rows else None
    async def flush(self): pass
    async def commit(self): pass


class FreshSearchReached(Exception): pass


def module(name, **values):
    value = types.ModuleType(name)
    value.__dict__.update(values)
    return value


def load(name, functions, namespace):
    path = SERVICES / name
    if not path.exists(): path = SNAPSHOT / name
    nodes = [node for node in ast.parse(path.read_text()).body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in functions]
    if {node.name for node in nodes} != set(functions): raise AssertionError("Missing production function")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)


class ReserveChannelScopeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime.now(timezone.utc)
        self.flow = types.SimpleNamespace(id=uuid.uuid4(), user_id=uuid.uuid4())
        self.cfg = types.SimpleNamespace(strategy=types.SimpleNamespace(source_channel_ids=[CHANNEL]))
        self.session = Session()
        self.budget = Budget(limits_json={"max_search_cycles": 2}, used_json={})
        self.session.seed(self.budget)
        self.operation = types.SimpleNamespace(id=uuid.uuid4(), status="CREATED", metadata_json={}, progress_json={},
            expires_at=self.now + timedelta(minutes=30), next_action_at=None, started_at=None,
            youtube_budget_id=self.budget.id)
        self.stopped, self.charges = [], []

        async def stop(session, flow, operation, status, reason):
            operation.status = status
            self.stopped.append((status, reason))

        async def reserve(*args, **kwargs):
            self.charges.append((args, kwargs))
            return "event", True

        common = {"select": Query, "CandidateReserve": CandidateReserve, "CreativeCandidate": CreativeCandidate,
            "FlowItem": FlowItem, "Budget": Budget, "CreativeSearchRun": CreativeSearchRun,
            "configuration": lambda flow: self.cfg, "strategy_hash": lambda cfg: "current-strategy",
            "utcnow": lambda: self.now, "utc": lambda value: value}
        self.reserve_namespace = dict(common)
        load("resource_reserve.py", {"_channel_matches", "available"}, self.reserve_namespace)
        self.admission = {**common, "start": AsyncMock(return_value=(self.operation, False)),
            "RUNNING": {"CREATED", "PREFLIGHT", "SEARCHING"}, "stop_and_report": stop}
        load("production_operations.py", {"admit_discovery"}, self.admission)
        self.consume = AsyncMock()
        self.discovery = {**common, "reserve": reserve, "process_candidates": self.consume}
        load("resource_discovery.py", {"execute"}, self.discovery)
        self.health = AsyncMock(return_value={"passed": True})
        self.plan = AsyncMock(side_effect=FreshSearchReached)
        modules = {name: module(name, __path__=[]) for name in ("app", "app.services")}
        modules.update({
            "app.services.resource_reserve": module("app.services.resource_reserve", available=self.reserve_namespace["available"]),
            "app.services.resource_preflight": module("app.services.resource_preflight", check=self.health, blocked_status=lambda code: code),
            "app.services.resource_search_context": module("app.services.resource_search_context", search_context_fingerprint=lambda flow: "current-context"),
            "app.services.creative_search": module("app.services.creative_search", brief_for=lambda flow: types.SimpleNamespace(model_dump=lambda **kwargs: {})),
            "app.services.resource_search_cache": module("app.services.resource_search_cache", query_plan=self.plan),
        })
        self.modules = patch.dict("sys.modules", modules)
        self.modules.start()
        self.addCleanup(self.modules.stop)

    def candidate(self, channel, *, provider="youtube", reserve=True, superseded=False):
        candidate = CreativeCandidate(user_id=self.flow.user_id, provider=provider, channel_id=channel)
        item = FlowItem(creative_flow_id=self.flow.id, candidate_id=candidate.id, kind="IDEA", stage="IDEAS",
            source_id=None, analysis_job_id=None, data_json={"configurationSuperseded": superseded})
        self.session.seed(candidate); self.session.seed(item)
        row = None
        if reserve:
            row = CandidateReserve(flow_id=self.flow.id, candidate_id=candidate.id, status="AVAILABLE", expires_at=None,
                metadata_json={"strategyVersion": "current-strategy"}, video_gate_status=None, semantic_score=None, used_at=None)
            self.session.seed(row)
        return item, candidate, row

    async def test_current_strategy_stamp_does_not_make_foreign_channel_reserve_usable(self):
        item, candidate, row = self.candidate(OTHER_CHANNEL)
        result = await self.reserve_namespace["available"](self.session, self.flow)
        self.assertEqual(result, [])
        self.assertEqual(row.status, "INVALIDATED")
        self.assertEqual(row.metadata_json["reason"], "SOURCE_CHANNEL_MISMATCH")
        self.assertEqual(item.stage, "IDEAS", "Historical item decisions must remain unchanged")

    async def test_backfill_does_not_stamp_wrong_or_unknown_channels_with_current_strategy(self):
        self.candidate(OTHER_CHANNEL, reserve=False)
        self.candidate(None, reserve=False)
        item, candidate, _ = self.candidate(CHANNEL, reserve=False)
        result = await self.reserve_namespace["available"](self.session, self.flow)
        self.assertEqual([(i.id, c.id) for i, c, _ in result], [(item.id, candidate.id)])
        self.assertEqual(len(self.session.added), 1)
        self.assertEqual(self.session.added[0].candidate_id, candidate.id)

    async def test_two_incompatible_reserves_reach_bounded_fresh_search_without_collapse(self):
        first = self.candidate(OTHER_CHANNEL)
        second = self.candidate(None)
        admitted = await self.admission["admit_discovery"](self.session, self.flow)
        self.assertIs(admitted, self.operation)
        self.assertEqual(self.health.await_args.kwargs["stage"], "DISCOVERY")
        with self.assertRaises(FreshSearchReached):
            await self.discovery["execute"](self.session, self.flow, self.operation)
        self.plan.assert_awaited_once()
        self.consume.assert_not_awaited()
        self.assertEqual(self.stopped, [])
        self.assertEqual(self.operation.status, "SEARCHING")
        self.assertEqual([args[3] for args, _ in self.charges], [{"search_cycles": 1}])
        self.assertEqual(self.budget.limits_json, {"max_search_cycles": 2})
        self.assertEqual([first[2].status, second[2].status], ["INVALIDATED", "INVALIDATED"])

    async def test_mixed_reserve_passes_only_current_channel_to_filter_denominator(self):
        self.candidate(OTHER_CHANNEL)
        item, candidate, row = self.candidate(CHANNEL)
        await self.admission["admit_discovery"](self.session, self.flow)
        self.assertEqual(self.health.await_args.kwargs["stage"], "PROCESSING")
        await self.discovery["execute"](self.session, self.flow, self.operation)
        self.assertEqual(self.consume.await_args.args[3], [(item, candidate)])
        self.assertTrue(self.consume.await_args.kwargs["from_reserve"])
        self.assertEqual(row.status, "RESERVED")
        self.plan.assert_not_awaited()
        self.assertEqual(self.charges, [])

    async def test_existing_superseded_item_is_excluded_like_backfilled_items(self):
        item, candidate, row = self.candidate(CHANNEL, superseded=True)
        self.assertEqual(await self.reserve_namespace["available"](self.session, self.flow), [])
        self.assertEqual(row.status, "INVALIDATED")

    async def test_empty_compatible_reserve_does_not_bypass_exhausted_cycle_budget(self):
        self.candidate(OTHER_CHANNEL)
        self.budget.used_json = {"used_search_cycles": 2}
        result = await self.admission["admit_discovery"](self.session, self.flow)
        self.assertIsNone(result)
        self.assertEqual(self.stopped, [("NO_PROGRESS", "STOP_NO_OUTPUT")])
        self.plan.assert_not_awaited()
        self.assertEqual(self.charges, [])
        self.assertEqual(self.budget.used_json, {"used_search_cycles": 2})

    async def test_unrestricted_channels_and_owned_assets_keep_existing_behavior(self):
        self.cfg.strategy.source_channel_ids = []
        expected = self.candidate(OTHER_CHANNEL)
        self.assertEqual(await self.reserve_namespace["available"](self.session, self.flow), [expected])
        self.cfg.strategy.source_channel_ids = [CHANNEL]
        owned = self.candidate(None, provider="own_storage")
        self.assertEqual(await self.reserve_namespace["available"](self.session, self.flow), [owned])


if __name__ == "__main__":
    unittest.main()
