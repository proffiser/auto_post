"""Evaluate a human-labeled search export. No generated labels or model calls.

Usage: python evaluate_creative_search.py labels.jsonl ranked.json
labels: {candidate_id, source_url, suitable, reasons: [WATERMARK, ...]}
ranked: [{search_run_id, candidate_ids: [id, ...]}]
"""
import argparse,json
from pathlib import Path


def evaluate(labels,runs):
    if len(labels)<100:raise ValueError('Acceptance needs at least 100 labeled videos')
    by_id={str(row['candidate_id']):row for row in labels}
    if len(by_id)!=len(labels):raise ValueError('Duplicate candidate labels')
    for row in labels:
        if type(row.get('suitable')) is not bool or not row.get('source_url'):raise ValueError('Missing human label or video URL')
    results=[]
    for run in runs:
        ids=[str(v) for v in run['candidate_ids'][:20]]
        if len(ids)!=20 or len(set(ids))!=20:raise ValueError('Every run needs 20 distinct ranked candidates')
        if set(ids)-by_id.keys():raise ValueError('Every top-20 candidate needs an independent label')
        correct=sum(by_id[c]['suitable'] for c in ids)
        results.append({'search_run_id':run['search_run_id'],'precision_at_20':correct/20,'passed':correct>=15})
    if not results:raise ValueError('No evaluated search runs')
    return {'labeled_videos':len(labels),'runs':results,'passed':all(r['passed'] for r in results)}


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument('labels',type=Path);cli.add_argument('ranked',type=Path)
    args=cli.parse_args()
    try:
        report=evaluate([json.loads(line) for line in args.labels.read_text(encoding='utf-8').splitlines() if line.strip()],json.loads(args.ranked.read_text(encoding='utf-8')))
    except (ValueError,KeyError) as exc:cli.error(str(exc))
    print(json.dumps(report,ensure_ascii=False,indent=2))
    raise SystemExit(0 if report['passed'] else 1)
