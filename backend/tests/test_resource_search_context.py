"""Offline boundary tests runnable with stdlib unittest in a source snapshot."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


SERVICES = Path(__file__).resolve().parents[1] / 'app' / 'services'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def module(name, **members):
    value = ModuleType(name)
    value.__dict__.update(members)
    return value


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SERVICES / filename)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def example(url=None, *, comment='', asset_id=None, item_id=None):
    return SimpleNamespace(url=url, comment=comment, asset_id=asset_id, item_id=item_id)


def flow(positive=None, negative=None):
    strategy = SimpleNamespace(positive_examples=positive or [], negative_examples=negative or [])
    return SimpleNamespace(id='flow', user_id='owner',
        config=SimpleNamespace(strategy=strategy, fingerprint='current-strategy'),
        settings_json={'autopilot': {'confirmedStrategyHash': 'current-strategy'}})


class ContextFixture:
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        modules = {
            'app': module('app', __path__=[]),
            'app.services': module('app.services', __path__=[]),
            'app.services.autopilot_config': module('app.services.autopilot_config',
                configuration=lambda value: value.config,
                state=lambda value: dict(value.settings_json['autopilot']),
                strategy_hash=lambda value: value.fingerprint),
        }
        self.stack.enter_context(patch.dict(sys.modules, modules))
        self.context = load('test_search_context', 'resource_search_context.py')

    def current_evidence(self, value, items):
        value.settings_json['autopilot']['exampleEvidence'] = {
            'strategyHash': value.config.fingerprint, 'items': items,
        }


class ContextTests(ContextFixture, unittest.TestCase):
    def test_metadata_examples_preserve_basis_and_both_labels(self):
        value = flow([example('https://www.youtube.com/watch?v=positive001')],
                     [example('https://www.youtube.com/watch?v=negative001')])
        self.current_evidence(value, [
            {'type': 'POSITIVE_EXAMPLE', 'basis': 'METADATA_ONLY', 'title': 'Demo title', 'description': 'A description'},
            {'type': 'NEGATIVE_EXAMPLE', 'basis': 'METADATA_ONLY', 'title': 'Football simulator'},
        ])
        result = self.context.saved_search_feedback(value)
        self.assertEqual([row['type'] for row in result], ['POSITIVE_EXAMPLE', 'NEGATIVE_EXAMPLE'])
        self.assertEqual(result[0]['title'], 'Demo title')
        self.assertEqual(result[0]['basis'], 'METADATA_ONLY')
        self.assertEqual(result[0]['url'], value.config.strategy.positive_examples[0].url)
        self.assertNotIn('video_analyzed', result[0])
        self.assertNotIn('audioAnalysed', result[0])
        result[0]['title'] = 'Caller mutation'
        self.assertEqual(value.settings_json['autopilot']['exampleEvidence']['items'][0]['title'], 'Demo title')

    def test_stale_evidence_uses_only_current_unanalysed_preferences(self):
        value = flow([example('https://www.youtube.com/watch?v=positive001', comment='Current comment')],
                     [example(comment='Avoid sports broadcasts')])
        self.current_evidence(value, [{'type': 'POSITIVE_EXAMPLE', 'basis': 'ANALYZED_VIDEO',
                                       'title': 'Stale game', 'summary': 'Stale observed scene'}])
        value.settings_json['autopilot']['exampleEvidence']['strategyHash'] = 'old-strategy'
        result = self.context.saved_search_feedback(value)
        self.assertEqual(result[0], {'type': 'POSITIVE_EXAMPLE', 'basis': 'LINK_NOT_ANALYZED',
            'url': 'https://www.youtube.com/watch?v=positive001', 'comment': 'Current comment'})
        self.assertEqual(result[1]['basis'], 'USER_PREFERENCE')
        self.assertNotIn('Stale', json.dumps(result))

    def test_missing_or_unrecognized_evidence_does_not_claim_analysis(self):
        value = flow([example(asset_id='asset', comment='My supplied example')])
        self.current_evidence(value, [{'type': 'POSITIVE_EXAMPLE', 'basis': 'UNRECOGNIZED',
                                       'summary': 'Not a supported observation'}])
        result = self.context.saved_search_feedback(value)
        self.assertEqual(result, [{'type': 'POSITIVE_EXAMPLE', 'comment': 'My supplied example',
                                  'basis': 'USER_PREFERENCE', 'assetId': 'asset'}])

    def test_feedback_limit_keeps_all_twenty_examples_and_recent_comments(self):
        value = flow([example(comment=f'positive-{i}') for i in range(10)],
                     [example(comment=f'negative-{i}') for i in range(10)])
        value.settings_json['autopilot']['contentFeedback'] = [{'comment': i} for i in range(30)]
        result = self.context.saved_search_feedback(value)
        self.assertEqual(len(result), 30)
        self.assertEqual([row['comment'] for row in result[:10]], list(range(20, 30)))
        self.assertEqual(sum(row.get('type') == 'POSITIVE_EXAMPLE' for row in result), 10)
        self.assertEqual(sum(row.get('type') == 'NEGATIVE_EXAMPLE' for row in result), 10)
        self.assertEqual(result[-30:], result)

    def test_fingerprint_is_deterministic_and_tracks_evidence_changes(self):
        value = flow([example('https://www.youtube.com/watch?v=positive001')])
        self.current_evidence(value, [{'type': 'POSITIVE_EXAMPLE', 'basis': 'METADATA_ONLY', 'title': 'First title'}])
        first = self.context.search_context_fingerprint(value)
        reordered = deepcopy(value)
        original = reordered.settings_json['autopilot']['exampleEvidence']['items'][0]
        reordered.settings_json['autopilot']['exampleEvidence']['items'][0] = dict(reversed(list(original.items())))
        reordered.settings_json['autopilot']['unrelatedProgress'] = 99
        self.assertEqual(first, self.context.search_context_fingerprint(reordered))
        value.settings_json['autopilot']['exampleEvidence']['items'][0]['title'] = 'Changed title'
        self.assertNotEqual(first, self.context.search_context_fingerprint(value))


class CacheTests(ContextFixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        calls = self.calls = []
        entries = self.entries = {}
        namespaces = self.namespaces = []

        class Plan:
            def __init__(self, value=None):
                self.value = value or {'queries': [{'kind': 'DIRECT', 'query': 'exact game demo'}], 'negative_keywords': []}

            def model_dump(self):
                return deepcopy(self.value)

            @classmethod
            def model_validate(cls, value):
                return cls(deepcopy(value))

        class Planner:
            async def plan(self, brief, **kwargs):
                calls.append(deepcopy(kwargs))
                return Plan()

        class Cache:
            def __init__(self, kind, version, *, owner):
                self.prefix = (kind, version, owner)
                namespaces.append(version)

            async def get(self, key, *, validate):
                value = entries.get((*self.prefix, digest(key)))
                return validate(value) if value is not None else None

            async def put(self, key, value, **kwargs):
                entries[(*self.prefix, digest(key))] = deepcopy(value)

        self.stack.enter_context(patch.dict(sys.modules, {
            'sqlalchemy': module('sqlalchemy', select=lambda *args: None),
            'app.db': module('app.db', __path__=[]),
            'app.schemas': module('app.schemas', __path__=[]),
            'app.db.models': module('app.db.models', utcnow=lambda: datetime(2026, 12, 25, tzinfo=timezone.utc)),
            'app.db.resource_models': module('app.db.resource_models', ProviderSearchCache=object),
            'app.services.ai_policy': module('app.services.ai_policy', digest=digest),
            'app.services.resource_policy': module('app.services.resource_policy', normalize_query=lambda s: ' '.join(s.split()).casefold()),
            'app.services.resource_ledger': module('app.services.resource_ledger', utc=lambda value: value),
            'app.services.ai_cache': module('app.services.ai_cache', AnalysisCache=Cache),
            'app.services.creative_search': module('app.services.creative_search', SearchQueryPlanner=Planner),
            'app.schemas.creative_search': module('app.schemas.creative_search', SearchQueryPlan=Plan),
            'app.services.resource_search_context': self.context,
        }))
        self.cache = load('test_search_cache', 'resource_search_cache.py')

    def test_provider_result_cache_separates_global_and_channels(self):
        kwargs = {'language': 'any', 'region': 'US', 'freshness_hours': None, 'license_policy': 'creativeCommon'}
        keys = [self.cache.query_cache_key('Exact Game', **kwargs, channel_id=channel)[0]
                for channel in (None, 'UCfirst', 'UCsecond')]
        self.assertEqual(len(set(keys)), 3)
        self.assertEqual(keys[0], self.cache.query_cache_key(' exact  game ', **kwargs)[0])

    async def test_v2_plan_reuses_current_evidence_and_never_imports_legacy_runs(self):
        class Session:
            async def scalars(self, *args, **kwargs):
                raise AssertionError('Legacy plans without context proof must not be imported')

        value = flow([example('https://www.youtube.com/watch?v=positive001')])
        self.current_evidence(value, [{'type': 'POSITIVE_EXAMPLE', 'basis': 'METADATA_ONLY', 'title': 'First title'}])
        brief = SimpleNamespace(language='any')
        _, cached = await self.cache.query_plan(Session(), value, brief)
        self.assertFalse(cached)
        self.assertEqual(self.calls[0]['feedback'][0]['title'], 'First title')
        self.assertEqual(self.calls[0]['feedback'][0]['basis'], 'METADATA_ONLY')
        _, cached = await self.cache.query_plan(Session(), value, brief)
        self.assertTrue(cached)
        self.assertEqual(len(self.calls), 1)
        value.settings_json['autopilot']['exampleEvidence']['items'][0]['title'] = 'Updated evidence'
        _, cached = await self.cache.query_plan(Session(), value, brief)
        self.assertFalse(cached)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(set(self.namespaces), {'operation-query-plan-v2'})


if __name__ == '__main__':
    unittest.main()
