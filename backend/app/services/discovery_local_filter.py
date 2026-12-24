"""Only known metadata is filtered; an unavailable probe is never invented."""
import re
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
from app.services.creative_search import metadata_rejection


def canonical_url(value):
    parts=urlsplit(value or '')
    query=[(k,v) for k,v in parse_qsl(parts.query) if not k.startswith('utm_') and k not in {'feature','si','t'}]
    return urlunsplit((parts.scheme.lower(),parts.netloc.lower(),parts.path,urlencode(sorted(query)),''))


def filter_and_rank(rows,brief):
    seen_refs=set();seen_urls=set();seen_files=set();thumbs=set();accepted=[];rejected=[]
    topic=set(re.findall(r'\w{3,}',(brief.topic_description+' '+' '.join(brief.keywords)).casefold()))
    for order,(item,candidate) in enumerate(rows):
        meta=candidate.metadata_json or {};reason=metadata_rejection(candidate,brief)
        # Also enforce the source restriction on cached and reserved metadata,
        # before semantic checks or reuse of a previously passing file.
        if not reason and brief.seed_channels and candidate.provider=='youtube' and candidate.channel_id not in brief.seed_channels:
            reason='Канал не входит в выбранные источники'
        # A known non-gaming category needs actual videogame evidence. FIFA
        # alone also names the federation and real World Cup broadcasts.
        if not reason and set(brief.desired_content_types)=={'GAMEPLAY'} and meta.get('category') and str(meta['category'])!='20':
            text=(candidate.title+' '+str(meta.get('description',''))[:1800]).casefold()
            if not re.search(r'\b(gameplay|gaming|simulator|simulation|efootball|eafc|pes|videogame)\b'
                    r'|\bvideo\s+game\b|\bfifa\s*(?:\d{2}\b|mobile\b)|\b(?:ea\s*fc|dls)\s*\d{2}\b'
                    r'|геймплей|симулятор|видеоигр',text):
                reason='Метаданные ролика не подтверждают игровой процесс'
        ref=(candidate.provider,candidate.provider_reference_id);url=canonical_url(candidate.url)
        checksum=meta.get('source_checksum') or meta.get('sourceChecksum')
        probe=meta.get('fileProbe') or {}
        if not reason and (ref in seen_refs or url and url in seen_urls or checksum and checksum in seen_files):reason='Этот исходник уже есть в найденном пуле'
        if not reason and isinstance(probe,dict) and (probe.get('hasVideo') is False or probe.get('decodeFailed') is True):reason='Файл не содержит доступного видеопотока'
        if reason:rejected.append((item,reason));continue
        seen_refs.add(ref)
        if url:seen_urls.add(url)
        if checksum:seen_files.add(checksum)
        text=(candidate.title+' '+str(meta.get('description',''))[:1800]).casefold()
        matches=len(topic&set(re.findall(r'\w{3,}',text)))
        queries=' '.join((item.data_json or {}).get('foundByQueries') or [])
        query_matches=len(set(re.findall(r'\w{3,}',queries.casefold()))&set(re.findall(r'\w{3,}',text)))
        thumb=meta.get('thumbnail_hash') or meta.get('thumbnailHash')
        # A channel may intentionally reuse a thumbnail for different videos.
        # Prefer diversity without rejecting those videos as content duplicates.
        diversity=0 if thumb and thumb in thumbs else 1
        if thumb:thumbs.add(thumb)
        accepted.append(((matches,query_matches,diversity,-order),(item,candidate)))
    accepted.sort(key=lambda row:row[0],reverse=True)
    return [row for _,row in accepted],rejected