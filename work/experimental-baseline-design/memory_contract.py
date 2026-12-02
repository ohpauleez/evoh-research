"""Deterministic pilot memory packaging/retrieval, independent of any model or runtime."""
import hashlib
import json
import math
import re

ATTACHMENT_BYTES = 8192
TEXT_BUDGETS = {'brief': 512, 'patch': 3072, 'visible_verification': 1024,
                'actions': 768, 'observations': 1536}
STOP_WORDS = frozenset('a an and are as at be been both by can could do does for from has have in into is it '
    'its may no of on or our should some than that the their these this those to was were when which with '
    'without would your reproduce restore preserve preserving symptoms unexpectedly ordinary'.split())


def wire(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))+'\n').encode('utf-8')


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def prefix(text, limit, tail=False):
    """Bound the encoded JSON string, rather than its unescaped character count."""
    if limit < 2:
        return ''
    if len(wire(text).rstrip(b'\n')) <= limit:
        return text
    marker = '[truncated]'
    if len(wire(marker).rstrip(b'\n')) > limit:
        return ''
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo+hi+1)//2
        candidate = marker+text[-mid:] if tail and mid else text[:mid]+marker
        if len(wire(candidate).rstrip(b'\n')) <= limit:
            lo = mid
        else:
            hi = mid-1
    return marker+text[-lo:] if tail and lo else text[:lo]+marker


def patch_excerpt(text, limit):
    if len(wire(text).rstrip(b'\n')) <= limit:
        return text, 'complete' if text else 'absent'
    if 'diff --git ' not in text and sum(line.startswith('--- ') for line in text.splitlines()) > 1:
        return '', 'omitted-unsupported-multifile-format'
    # Keep whole unified-diff hunks only. An excerpt is never labelled an applicable full patch.
    headers, current, chunks = [], None, []
    for line in text.splitlines(keepends=True):
        if line.startswith('diff --git '):
            if current is not None:
                chunks.append(''.join(headers+current))
            headers, current = [line], None
        elif line.startswith('@@ '):
            if current is not None:
                chunks.append(''.join(headers+current))
            current = [line]
        elif current is None:
            headers.append(line)
        else:
            current.append(line)
    if current is not None:
        chunks.append(''.join(headers+current))
    selected = ''
    for chunk in chunks:
        if len(wire(selected+chunk).rstrip(b'\n')) <= limit:
            selected += chunk
    return selected, 'complete-hunks-excerpt-not-applicable' if selected else 'omitted-oversize'


def text_receipt(original, kept, status=None):
    return {'text': kept, 'sha256': digest(original), 'original_bytes': len(original.encode('utf-8')),
            'retained_bytes': len(kept.encode('utf-8')),
            'status': status or ('complete' if original == kept else 'truncated')}


def package_record(record):
    result = {'format': 'pilot-memory-v1', 'source_sha256': hashlib.sha256(wire(record)).hexdigest()}
    for field in ['record_id', 'task_id', 'pin', 'presentation', 'raw_trace_id', 'outcome']:
        value = record[field]
        if not isinstance(value, str) or not value or len(value.encode('utf-8')) > (64 if field == 'outcome' else 256):
            raise ValueError('invalid mandatory memory field: '+field)
        result[field] = value
    for field, cap in TEXT_BUDGETS.items():
        original = record.get(field, '')
        if not isinstance(original, str):
            raise ValueError('memory text must be normalized in raw event order: '+field)
        kept, status = patch_excerpt(original, cap) if field == 'patch' else (
            prefix(original, cap, tail=field in ['actions', 'observations']), None)
        result[field] = text_receipt(original, kept, status)
    # Metadata/escaping are charged too; remove lower-priority text before touching mandatory facts.
    for field in ['observations', 'actions', 'brief', 'visible_verification']:
        excess = len(wire(result))-ATTACHMENT_BYTES
        if excess <= 0:
            break
        current = result[field]['text']
        cap = max(2, len(wire(current).rstrip(b'\n'))-excess-16)
        kept = prefix(record.get(field, ''), cap, tail=field in ['actions', 'observations'])
        result[field] = text_receipt(record.get(field, ''), kept)
    if len(wire(result)) > ATTACHMENT_BYTES:
        raise ValueError('mandatory memory envelope cannot fit; never truncate whole JSON')
    return wire(result)


def tokens(text):
    return [t for t in re.findall(r'[a-z0-9_]+', text.lower()) if t not in STOP_WORDS]


def rank_records(query, records):
    """Brief-to-brief BM25. Tool output and outcome cannot affect ranking."""
    ids = [r['record_id'] for r in records]
    if len(ids) != len(set(ids)):
        raise ValueError('duplicate record ID')
    documents = [tokens(r['brief']) for r in records]
    terms = set(tokens(query))
    mean_length = sum(map(len, documents))/len(documents) if documents else 0
    ranked = []
    for record, document in zip(records, documents):
        score = 0.0
        for term in sorted(terms):
            frequency = document.count(term)
            if frequency == 0:
                continue
            df = sum(term in d for d in documents)
            idf = math.log(1+(len(documents)-df+0.5)/(df+0.5))
            score += idf*frequency*2.2/(frequency+1.2*(0.25+0.75*len(document)/mean_length))
        ranked.append({'record_id': record['record_id'], 'score': score})
    ranked.sort(key=lambda r: (-r['score'], r['record_id']))
    return {'candidates': ranked, 'selected_record_id': ranked[0]['record_id'] if ranked and ranked[0]['score'] > 0 else None,
            'query_tokens': sorted(terms), 'method': 'brief-bm25-k1=1.2-b=0.75-stopwords-v1'}
