"""Store checkpoint state through shared, immutable records."""
import hashlib
import json
import re


INLINE_IMAGE = re.compile(
    r'data:image/[\w.+-]+;base64,[A-Za-z0-9+/=\r\n]+', re.IGNORECASE
)
IMAGE_PARTS = {'image', 'image_url', 'input_image', 'output_image'}


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def text_history(history):
    """Preserve textual analysis and persona/system messages in conversation history."""
    def clean(value):
        if isinstance(value, str):
            return INLINE_IMAGE.sub('', value)
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [clean(item) for item in value
                    if not (isinstance(item, dict) and item.get('type') in IMAGE_PARTS)]
        return value

    return [entry if not isinstance(entry, dict) or entry.get('role') in {'system', 'developer'}
            else clean(entry) for entry in history]


def store_records(db, bank, records):
    entries = []
    for record in records:
        payload = compact_json(record)
        entries.append((hashlib.sha256(payload.encode()).hexdigest(), payload))
    db.executemany(
        'INSERT OR IGNORE INTO checkpoint_records(bank,digest,payload) VALUES(?,?,?)',
        ((bank, digest, payload) for digest, payload in entries),
    )
    return [digest for digest, _ in entries]


def read_records(db, bank, digests):
    values = {}
    keys = list(dict.fromkeys(digests))
    for offset in range(0, len(keys), 500):
        batch = keys[offset:offset + 500]
        marks = ','.join('?' for _ in batch)
        values.update(db.execute(
            f'SELECT digest,payload FROM checkpoint_records WHERE bank=? AND digest IN ({marks})',
            [bank, *batch],
        ))
    return [json.loads(values[digest]) for digest in digests]


def store_host(db, bank, value, *, source_only=False):
    sources = {'': value} if source_only else value
    encoded = {}
    for source, origins in sources.items():
        encoded[source] = {}
        if not isinstance(origins, dict):
            encoded[source] = origins
            continue
        for origin, state in origins.items():
            if not isinstance(state, dict) or 'conversations' not in state:
                encoded[source][origin] = state
                continue
            encoded[source][origin] = {
                **state,
                'conversations': [
                    {**record, 'history': store_records(db, bank, text_history(record['history']))}
                    for record in state['conversations']
                ],
            }
    return 'r:' + compact_json(encoded[''] if source_only else encoded)


def read_host(db, bank, raw, *, source_only=False):
    if not raw.startswith('r:'):
        return json.loads(raw)
    value = json.loads(raw[2:])
    sources = {'': value} if source_only else value
    for origins in sources.values():
        if isinstance(origins, dict):
            for state in origins.values():
                if isinstance(state, dict):
                    for record in state.get('conversations', []):
                        record['history'] = read_records(db, bank, record['history'])
    return value

def host_record_digests(raw, *, source_only=False):
    if not raw.startswith('r:'):
        return
    value = json.loads(raw[2:])
    for origins in ([value] if source_only else value.values()):
        if isinstance(origins, dict):
            for state in origins.values():
                if isinstance(state, dict):
                    for record in state.get('conversations', []):
                        yield from record['history']
