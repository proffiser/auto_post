"""Offline provider and discovery-boundary regressions; no API, SQL or AI calls.

The provider is loaded intact. SQL-bound discovery functions are executed from
their real source AST with explicit boundary doubles, so this module also runs
against a partial source snapshot without SQLAlchemy or database credentials.
It does not replace the application's database/integration test suite.
"""
import ast
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import ModuleType, SimpleNamespace
import unicodedata
import unittest
from unittest.mock import patch
from datetime import datetime, UTC
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode


SERVICES = Path(__file__).resolve().parents[1] / 'app' / 'services'
CHANNEL_A = 'UC' + 'a' * 22
CHANNEL_B = 'UC' + 'b' * 22


def load_functions(filename, names, namespace):
    tree = ast.parse((SERVICES / filename).read_text(encoding='utf-8'))
    nodes = [node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    if len(nodes) != len(names):
        raise AssertionError('Missing source function in ' + filename)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SERVICES / filename), 'exec'), namespace)


def load_provider():
    name = '_nerra_provider_constraints_under_test'
    spec = importlib.util.spec_from_file_location(name, SERVICES / 'creative_mining_provider.py')
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: module}):
        spec.loader.exec_module(module)
    return module


PROVIDER = load_provider()


class BoundaryError(Exception):
    def __init__(self, code, message=None, *, status=None):
        super().__init__(message or code)
        self.code = code
        self.operation_status = status


class Brief(SimpleNamespace):
    def model_copy(self, *, update):
        return Brief(**{**vars(self), **update})


def brief(**updates):
    return Brief(**{
        'negative_keywords': [], 'seed_channels': [CHANNEL_A],
        'excluded_channels': [], 'min_duration_seconds': 0, 'max_duration_seconds': 300,
        'min_views': 0, 'min_velocity': 0, 'freshness_hours': None, 'language': 'any',
        'topic_description': 'Penalty Shoot-out Street Evoplay', 'keywords': [],
        'desired_content_types': ['GAMEPLAY'], 'relevance_threshold': 70, **updates,
    })


def item_and_candidate(identifier, channel, title='Penalty Shoot-out Street gameplay', constraints=None):
    item = SimpleNamespace(id=identifier, stage='IDEAS',
                           data_json={'searchConstraints': constraints} if constraints else {})
    candidate = SimpleNamespace(
        id=identifier, provider='youtube', provider_reference_id=str(identifier),
        url='https://www.youtube.com/watch?v=' + str(identifier),
        channel_id=channel, channel_name='Channel', title=title,
        duration_seconds=20, views=100, views_velocity=0, published_at=None,
        metadata_json={'category': '20'},
    )
    return item, candidate


def discovery_namespace():
    scope = {
        're': re, 'unicodedata': unicodedata, 'datetime': datetime, 'UTC': UTC,
        'ResourceControlError': BoundaryError,
        'digest': lambda value: hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest(),
        'urlsplit': urlsplit, 'urlunsplit': urlunsplit, 'parse_qsl': parse_qsl, 'urlencode': urlencode,
    }
    load_functions('resource_policy.py', {'normalize_query', 'query_terms', 'filter_yield', 'enforce_search_budget'}, scope)
    load_functions('creative_search.py', {'metadata_rejection'}, scope)
    load_functions('discovery_local_filter.py', {'canonical_url', 'filter_and_rank'}, scope)
    load_functions('resource_discovery.py', {
        'search_negatives', 'search_constraints', 'search_request', 'planned_requests',
        'resume_requests', 'execute', 'process_candidates',
    }, scope)
    return scope


class ProviderChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        calls = self.calls

        class RecordedProvider(PROVIDER.YouTubeProvider):
            async def _get(self, resource, params):
                calls.append((resource, params))
                return {'items': [{'id': {'videoId': 'abcdefghijk'}}]}

        self.provider = RecordedProvider('test-key-unused')

    async def test_canonical_channel_reaches_provider_without_resolution_call(self):
        ids = await self.provider.search_ids('Penalty Shoot-out Street Evoplay', channel_id=CHANNEL_A,
                                            video_license='creativeCommon', language='any')
        self.assertEqual(ids, ['abcdefghijk'])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], 'search')
        self.assertEqual(self.calls[0][1]['channelId'], CHANNEL_A)
        self.assertEqual(self.calls[0][1]['videoLicense'], 'creativeCommon')
        self.assertNotIn('relevanceLanguage', self.calls[0][1])

    async def test_invalid_channel_never_falls_back_to_unrestricted_search(self):
        for value in ('', '@EvoplayOfficial', 'https://www.youtube.com/@EvoplayOfficial', CHANNEL_A + ' ', 7):
            with self.subTest(value=value), self.assertRaises(PROVIDER.MiningProviderError):
                await self.provider.search_ids('demo game', channel_id=value)
        self.assertEqual(self.calls, [])

    async def test_no_channel_remains_unrestricted(self):
        await self.provider.search_ids('demo game')
        self.assertNotIn('channelId', self.calls[0][1])


class QueryConstraintTests(unittest.TestCase):
    def setUp(self):
        self.ns = discovery_namespace()
        self.constraints = self.ns['search_constraints'](brief(), 'current-context', ['FIFA', 'real football'])

    def test_round_robin_keeps_existing_query_budget_and_tracks_real_query(self):
        proposed = [SimpleNamespace(query=value) for value in (
            'Penalty Shoot-out Street', 'Evoplay demo gameplay', 'Casino football demo',
        )]
        selected = self.ns['enforce_search_budget'](proposed, {'max_search_queries': 2})
        constraints = {**self.constraints, 'channelIds': [CHANNEL_A, CHANNEL_B]}
        requests = self.ns['planned_requests'](selected, constraints)
        self.assertEqual(len(requests), 2)
        self.assertEqual([row['channelId'] for row in requests], [CHANNEL_A, CHANNEL_B])
        self.assertEqual(requests[0]['baseQuery'], 'penalty shoot-out street')
        self.assertIn('-"fifa"', requests[0]['query'])
        self.assertIn('-"real football"', requests[0]['query'])

    def test_same_query_in_different_channel_has_distinct_operation_identity(self):
        first = self.ns['search_request']('game demo', CHANNEL_A, self.constraints)
        second = self.ns['search_request']('game demo', CHANNEL_B, self.constraints)
        self.assertNotEqual(first['queryHash'], second['queryHash'])

    def test_long_exclusions_are_not_cut_into_partial_provider_clauses(self):
        constraints = {**self.constraints, 'negativeKeywords': ['x' * 500, 'FIFA']}
        request = self.ns['search_request']('game demo', CHANNEL_A, constraints)
        self.assertLessEqual(len(request['query']), 500)
        self.assertEqual(request['query'], 'game demo -"fifa"')
        self.assertEqual(request['negativeKeywords'], constraints['negativeKeywords'])

    def test_resume_uses_saved_channel_not_new_round_robin_position(self):
        request = self.ns['search_request']('game demo', CHANNEL_B,
            {**self.constraints, 'channelIds': [CHANNEL_A, CHANNEL_B]})
        row = SimpleNamespace(normalized_query=request['baseQuery'], query_hash=request['queryHash'],
                              metadata_json={'request': request})
        resumed = self.ns['resume_requests']([row], {**self.constraints, 'channelIds': [CHANNEL_A, CHANNEL_B]})
        self.assertEqual(resumed, [request])
        self.assertEqual(resumed[0]['channelId'], CHANNEL_B)

    def test_resume_preserves_old_request_after_repair_adds_exclusions(self):
        request = self.ns['search_request']('game demo', CHANNEL_A, {**self.constraints, 'negativeKeywords': ['FIFA']})
        row = SimpleNamespace(normalized_query=request['baseQuery'], query_hash=request['queryHash'],
                              metadata_json={'request': request})
        self.assertEqual(self.ns['resume_requests']([row], self.constraints), [request])

    def test_legacy_or_changed_context_resume_is_stopped(self):
        request = self.ns['search_request']('game demo', CHANNEL_A, self.constraints)
        legacy = SimpleNamespace(normalized_query='game demo', query_hash='old-hash', metadata_json={'ids': ['abcdefghijk']})
        changed = SimpleNamespace(normalized_query=request['baseQuery'], query_hash=request['queryHash'],
                                  metadata_json={'request': request})
        for row, constraints in ((legacy, self.constraints), (changed, {**self.constraints, 'contextFingerprint': 'new'})):
            with self.assertRaises(BoundaryError) as raised:
                self.ns['resume_requests']([row], constraints)
            self.assertEqual(raised.exception.code, 'SEARCH_CONTEXT_CHANGED')

    def test_saved_negatives_are_reused_only_for_current_context(self):
        op = SimpleNamespace(metadata_json={})
        current = {'contextFingerprint': 'current-context', 'negativeKeywords': ['FIFA']}
        stale = {'contextFingerprint': 'old-context', 'negativeKeywords': ['Evoplay']}
        rows = [item_and_candidate(1, CHANNEL_A, constraints=current), item_and_candidate(2, CHANNEL_A, constraints=stale)]
        negatives = self.ns['search_negatives'](brief(negative_keywords=['slots']), op, 'current-context', candidates=rows)
        self.assertEqual(negatives, ['slots', 'FIFA'])

    def test_cached_metadata_cannot_pass_wrong_or_unknown_channel(self):
        rows = [item_and_candidate(1, CHANNEL_B), item_and_candidate(2, None), item_and_candidate(3, CHANNEL_A)]
        accepted, rejected = self.ns['filter_and_rank'](rows, brief())
        self.assertEqual([item.id for item, _ in accepted], [3])
        self.assertEqual(len(rejected), 2)


class ReserveBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_cache_requires_current_context_and_rerank_receives_examples(self):
        for saved_context in (None, 'stale-context', 'current-context'):
            with self.subTest(saved_context=saved_context):
                ns = discovery_namespace()
                op = SimpleNamespace(id='operation', metadata_json={}, progress_json={},
                                     processing_budget_id='processing', goal_pass_sources=1)
                item, candidate = item_and_candidate(1, CHANNEL_A)
                item.data_json['semanticAnalysis'] = {
                    'status': 'COMPLETED', 'briefHash': 'same-brief',
                    'contextFingerprint': saved_context, 'overall_relevance_score': 0,
                }
                feedback = [{'type': 'POSITIVE_EXAMPLE', 'basis': 'METADATA_ONLY', 'title': 'Evoplay demo'}]
                reranks = []

                class Analysis:
                    model_fields = {'overall_relevance_score': None}
                    @classmethod
                    def model_validate(cls, value): return cls()
                    def model_dump(self): return {'overall_relevance_score': 0}

                async def no_gate(*args): return None
                async def remember(*args, **kwargs): pass
                async def stop_search(*args): pass
                async def rank_batch(flow, current_brief, rows, saved_feedback):
                    reranks.append(saved_feedback)
                    return {str(candidate.id): Analysis()}

                class Session:
                    async def commit(self): pass
                    async def get(self, *args):
                        return SimpleNamespace(limits_json={'max_semantic_checks': 5})

                def module(name, **values):
                    value = ModuleType(name); value.__dict__.update(values); return value

                modules = {
                    'app': module('app', __path__=[]), 'app.services': module('app.services', __path__=[]),
                    'app.db': module('app.db', __path__=[]), 'app.schemas': module('app.schemas', __path__=[]),
                    'app.db.models': module('app.db.models', MediaAsset=object),
                    'app.services.creative_search': module('app.services.creative_search', brief_hash=lambda value: 'same-brief'),
                    'app.services.resource_reserve': module('app.services.resource_reserve', remember=remember),
                    'app.services.discovery_local_filter': module('app.services.discovery_local_filter', filter_and_rank=ns['filter_and_rank']),
                    'app.services.resource_search_context': module('app.services.resource_search_context',
                        search_context_fingerprint=lambda flow: 'current-context', saved_search_feedback=lambda flow: feedback),
                    'app.services.auto_creative_search': module('app.services.auto_creative_search', current_gate=no_gate, create_when_allowed=no_gate),
                    'app.services.storage': module('app.services.storage', storage=SimpleNamespace()),
                    'app.services.autopilot_discovery': module('app.services.autopilot_discovery', rank_batch=rank_batch, semantic_passes=lambda *args: False),
                    'app.schemas.creative_search': module('app.schemas.creative_search', CandidateSemanticAnalysis=Analysis),
                }
                ns.update(stop_search=stop_search, Budget=object)
                with patch.dict(sys.modules, modules):
                    await ns['process_candidates'](Session(), SimpleNamespace(id='flow'), op, [(item, candidate)], brief())
                self.assertEqual(reranks, [] if saved_context == 'current-context' else [feedback])
                self.assertEqual(item.data_json['semanticAnalysis']['contextFingerprint'], 'current-context')

    async def test_early_reserve_path_applies_channel_and_saved_plan_negatives_before_reuse(self):
        ns = discovery_namespace()
        current_brief = brief()
        op = SimpleNamespace(id='operation', metadata_json={}, progress_json={})
        constraints = ns['search_constraints'](current_brief, 'current-context', ['FIFA'])
        candidates = [item_and_candidate(1, CHANNEL_B, constraints=constraints),
                      item_and_candidate(2, CHANNEL_A, 'FIFA 27 gameplay', constraints)]
        rows = [(item, candidate, SimpleNamespace(status='AVAILABLE')) for item, candidate in candidates]
        remembered = []
        stopped = []

        async def available(*args): return rows
        async def remember(session, flow, candidate, **kwargs): remembered.append((candidate.id, kwargs))
        async def stop_search(*args): stopped.append(args[-2:])

        class Session:
            async def commit(self): pass
            async def get(self, *args): raise AssertionError('Reserve filtering must precede budget/provider work')

        def module(name, **values):
            result = ModuleType(name)
            result.__dict__.update(values)
            return result

        modules = {
            'app': module('app', __path__=[]), 'app.services': module('app.services', __path__=[]),
            'app.services.creative_search': module('app.services.creative_search', brief_for=lambda flow: current_brief),
            'app.services.resource_reserve': module('app.services.resource_reserve', available=available, remember=remember),
            'app.services.discovery_local_filter': module('app.services.discovery_local_filter', filter_and_rank=ns['filter_and_rank']),
            'app.services.resource_search_context': module('app.services.resource_search_context',
                search_context_fingerprint=lambda flow: 'current-context', saved_search_feedback=lambda flow: []),
        }
        ns.update(configuration=lambda flow: SimpleNamespace(), utcnow=lambda: datetime.now(UTC), stop_search=stop_search)
        with patch.dict(sys.modules, modules):
            await ns['execute'](Session(), SimpleNamespace(id='flow'), op)
        self.assertEqual(stopped, [('FILTER_COLLAPSE', 'STOP_FILTER_COLLAPSE')])
        self.assertEqual(len(remembered), 2)
        self.assertEqual(op.metadata_json['searchConstraints']['negativeKeywords'], ['FIFA'])
        self.assertTrue(all(item.stage == 'REJECTED' for item, _ in candidates))


if __name__ == '__main__':
    unittest.main()
