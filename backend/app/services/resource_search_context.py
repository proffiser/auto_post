"""Reuse current example evidence without new provider or AI requests."""
from copy import deepcopy
import hashlib
import json


CONTEXT_VERSION = 1
MAX_CONTEXT_ITEMS = 30
EXAMPLE_TYPES = ('POSITIVE_EXAMPLE', 'NEGATIVE_EXAMPLE')
EVIDENCE_BASES = {
    'USER_PREFERENCE', 'OWN_PUBLICATION', 'OWN_VARIANT', 'ANALYZED_VIDEO',
    'FILE_METADATA_ONLY', 'SAMPLED_VIDEO_FRAMES', 'METADATA_ONLY', 'LINK_NOT_ANALYZED',
}


def _unanalysed_example(example, label):
    row = {'type': label, 'comment': example.comment, 'basis': 'USER_PREFERENCE'}
    if example.url:
        row.update(url=example.url, basis='LINK_NOT_ANALYZED')
    if example.asset_id:
        row['assetId'] = str(example.asset_id)
    if example.item_id:
        row['itemId'] = str(example.item_id)
    return row


def saved_search_feedback(flow) -> list:
    """Return current saved examples and recent feedback, within one 30-row budget.

    Strategy confirmation is checked by operation admission. Here a saved
    observation is usable only for exactly the current strategy. Raw URLs and
    comments remain preferences, never evidence that a video was watched.
    """
    from app.services.autopilot_config import configuration, state, strategy_hash

    cfg = configuration(flow)
    current = state(flow)
    record = current.get('exampleEvidence') or {}
    saved = record.get('items') if isinstance(record, dict) and record.get('strategyHash') == strategy_hash(cfg) else None
    groups = {label: [] for label in EXAMPLE_TYPES}
    for row in saved if isinstance(saved, list) else []:
        if isinstance(row, dict) and row.get('type') in groups:
            groups[row['type']].append(row)

    examples = []
    for label, configured in (
        ('POSITIVE_EXAMPLE', cfg.strategy.positive_examples),
        ('NEGATIVE_EXAMPLE', cfg.strategy.negative_examples),
    ):
        # The product contract permits at most ten examples of each type.
        # Keep their order so each saved row retains its configured provenance.
        for index, example in enumerate(configured[:10]):
            row = _unanalysed_example(example, label)
            if index < len(groups[label]):
                evidence = groups[label][index]
                if evidence.get('basis') in EVIDENCE_BASES:
                    row.update(deepcopy(evidence))
            examples.append(row)

    recent = current.get('contentFeedback') or []
    recent = recent if isinstance(recent, list) else []
    remaining = MAX_CONTEXT_ITEMS - len(examples)
    # Both planner and reranker truncate feedback[-30:]. Reserve room for all
    # configured examples before admitting the most recent operator feedback.
    return deepcopy(recent[-remaining:] if remaining else []) + examples


def search_context_fingerprint(flow) -> str:
    """Stable identity for the exact saved evidence supplied to search/ranking."""
    from app.services.autopilot_config import configuration, strategy_hash

    value = {
        'version': CONTEXT_VERSION,
        'strategyHash': strategy_hash(configuration(flow)),
        'feedback': saved_search_feedback(flow),
    }
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(encoded.encode()).hexdigest()
