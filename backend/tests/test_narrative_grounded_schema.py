from copy import deepcopy

import pytest
from app.services import creative_understanding as understanding
from app.services.creative_understanding import narrative_schema, SemanticAnalysisError


def grounded_response():
    return {
        'story': 'A choice leads to the observed consequence.',
        'setup_unit_ids': [2], 'action_unit_ids': [7], 'climax_unit_ids': [11],
        'climax_scene_ids': [103], 'essential_unit_ids': [2, 7, 11],
        'optional_unit_ids': [], 'dependencies': [{'unit_id': 11, 'requires': [7]}],
    }


def test_schema_keeps_noncontiguous_sentence_and_scene_identifiers_separate():
    schema = narrative_schema([{'id': i} for i in [2, 7, 11]],
                              [{'scene_id': i} for i in [101, 103]])
    for field in ('setup_unit_ids', 'action_unit_ids', 'climax_unit_ids',
                  'essential_unit_ids', 'optional_unit_ids'):
        assert schema['properties'][field]['items'] == {'$ref': '#/$defs/speechUnitId'}
    assert schema['$defs']['speechUnitId']['enum'] == [2, 7, 11]
    assert schema['$defs']['observedSceneId']['enum'] == [101, 103]
    assert schema['properties']['climax_scene_ids']['items'] == {'$ref': '#/$defs/observedSceneId'}
    dependency = schema['$defs']['NarrativeDependency']['properties']
    assert dependency['unit_id'] == {'$ref': '#/$defs/speechUnitId'}
    assert dependency['requires']['items'] == {'$ref': '#/$defs/speechUnitId'}


def test_schema_is_fresh_per_source_and_preserves_structural_requirements():
    first = narrative_schema([{'id': i} for i in [2, 7, 11]], [{'scene_id': 103}])
    original = deepcopy(first)
    second = narrative_schema([{'id': i} for i in [1, 3, 5]], [{'scene_id': 99}])
    assert first == original
    assert second['$defs']['speechUnitId']['enum'] == [1, 3, 5]
    assert first['properties']['essential_unit_ids']['minItems'] == 3


@pytest.mark.parametrize('units,scenes', [([], [{'scene_id': 1}]), ([{'id': 1}], [])])
def test_unobserved_story_is_not_submitted_to_the_model(units, scenes):
    with pytest.raises(SemanticAnalysisError):
        narrative_schema(units, scenes)


@pytest.mark.asyncio
async def test_real_narrative_path_sends_grounded_schema_and_still_repairs_invalid_ids(tmp_path, monkeypatch):
    source = tmp_path / 'source.mp4'
    source.write_bytes(b'fixture')
    units = [{'id': uid, 'start': index * 4., 'end': (index + 1) * 4.,
              'text': '', 'sceneIds': [sid]}
             for index, (uid, sid) in enumerate([(2, 101), (7, 102), (11, 103)])]
    catalog = [{'scene_id': sid, 'start': index * 4., 'end': (index + 1) * 4.,
                'classificationSource': 'manual'} for index, sid in enumerate([101, 102, 103])]
    from app.services import creative_diversity
    monkeypatch.setattr(creative_diversity, 'speech_units', lambda *_: deepcopy(units))
    monkeypatch.setattr(understanding.storage, 'path', lambda _: tmp_path / 'cache.json')
    image = tmp_path / 'frame.jpg'
    image.write_bytes(b'frame')
    async def frames(*_):
        return [(0, image), (1, image)]
    monkeypatch.setattr(understanding, '_frames', frames)
    calls = []
    async def response(name, schema, content, instructions):
        calls.append(instructions)
        assert schema['properties']['action_unit_ids']['items'] == {'$ref': '#/$defs/speechUnitId'}
        assert schema['$defs']['speechUnitId']['enum'] == [2, 7, 11]
        assert schema['$defs']['observedSceneId']['enum'] == [101, 102, 103]
        result = grounded_response()
        if len(calls) == 1:
            result['action_unit_ids'] = [102]
        return result
    monkeypatch.setattr(understanding, '_response', response)
    story = await understanding.understand_narrative(source, catalog, [], 12, 'asset', 'owner',
                                                     minimum=10, maximum=30)
    assert len(calls) == 2 and 'неизвестную фразу' in calls[1]
    assert story['action_unit_ids'] == [7] and story['outcome_scene_ids'] == [103]


def test_long_sources_reuse_identifier_definitions_instead_of_multiplying_schema_enums():
    schema = narrative_schema([{'id': i} for i in range(1, 201)],
                              [{'scene_id': i} for i in range(1, 201)])
    def enum_count(value):
        if isinstance(value, dict):
            return sum(len(v) if k == 'enum' else enum_count(v) for k, v in value.items())
        return sum(map(enum_count, value)) if isinstance(value, list) else 0
    assert enum_count(schema) == 400
