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


# Persistent ordered references share complete blocks across nearby checkpoints.
# Edits and truncations produce their own root and leave earlier roots intact.
REF_BLOCK_SIZE = 32
CHECKPOINT_PREFIX = 'r2:'


def store_sequence(db, bank, digests):
    children = digests
    nested = False
    while len(children) > REF_BLOCK_SIZE:
        children = store_records(db, bank, [
            [nested, children[offset:offset + REF_BLOCK_SIZE]]
            for offset in range(0, len(children), REF_BLOCK_SIZE)
        ])
        nested = True
    return {'root': store_records(db, bank, [[nested, children]])[0]}


def sequence_items(db, bank, sequence, retained=None, cache=None):
    if isinstance(sequence, list):  # v1 references
        return sequence
    if cache is None:
        cache = {}
    root = sequence['root']
    if retained is not None:
        retained.add(root)
    if root not in cache:
        cache[root] = read_records(db, bank, [root])[0]
    nested, items = cache[root]
    if not nested:
        return items
    missing = list(dict.fromkeys(item for item in items if item not in cache))
    cache.update(zip(missing, read_records(db, bank, missing)))
    return [digest for item in items
            for digest in sequence_items(db, bank, {'root': item}, retained, cache)]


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
                    {**record, 'history': store_sequence(db, bank, store_records(db, bank, text_history(record['history'])))}
                    for record in state['conversations']
                ],
            }
    return CHECKPOINT_PREFIX + compact_json(encoded[''] if source_only else encoded)


def host_state(raw):
    prefix, separator, data = raw.partition(':')
    if separator and prefix in {'r', 'r2'}:
        return json.loads(data), True
    return json.loads(raw), False


def iter_history_records(value, source_only):
    for origins in ([value] if source_only else value.values()):
        if isinstance(origins, dict):
            for state in origins.values():
                if isinstance(state, dict):
                    yield from state.get('conversations', [])


def read_host(db, bank, raw, *, source_only=False):
    value, referenced = host_state(raw)
    if referenced:
        for record in iter_history_records(value, source_only):
            digests = sequence_items(db, bank, record['history'])
            record['history'] = read_records(db, bank, digests)
    return value


def host_record_digests(db, bank, raw, retained, cache, *, source_only=False):
    value, referenced = host_state(raw)
    if referenced:
        for record in iter_history_records(value, source_only):
            retained.update(sequence_items(db, bank, record['history'], retained, cache))
