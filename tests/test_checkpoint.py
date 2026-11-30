import tempfile
import unittest
from pathlib import Path

from astrbot_plugin_memory_branches.checkpoint import (
    read_host, read_records, sequence_items, store_host, store_records, store_sequence,
)
from astrbot_plugin_memory_branches.engine import Engine, dumps, store_snapshot, unpack_snapshot


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = Engine(Path(self.tmp.name) / 'memory.db')
        self.source = 'qq_bot:FriendMessage:1'
        self.bank = self.engine.create_bank('private', [self.source])

    def test_history_append_edit_and_truncate_keep_independent_roots(self):
        history = [f'entry {i}' for i in range(70)]
        variants = [history, history + ['new'], ['edit', *history[1:]], history[:37], []]
        with self.engine.transaction() as db:
            stored = [store_sequence(db, self.bank, store_records(db, self.bank, series)) for series in variants]
            for root, expected in zip(stored, variants):
                self.assertEqual(read_records(db, self.bank, sequence_items(db, self.bank, root)), expected)
            paths = []
            for root in stored[:2]:
                retained = set()
                sequence_items(db, self.bank, root, retained)
                paths.append(retained)
            self.assertGreaterEqual(len(paths[0] & paths[1]), 2)

    def test_metadata_reuses_unchanged_fields_and_preserves_serialization(self):
        large = 'a' * 2000
        rows = [
            {'content': 'text', 'metadata': dumps({'scene': large, 'turn': turn}), 'vector': '[]'}
            for turn in range(2)
        ]
        rows.append({'content': 'text', 'metadata': '{"key": "' + large + '"}', 'vector': '[]'})
        with self.engine.transaction() as db:
            state = {'memories': rows, 'datasets': [], 'retained_end': 9}
            packed = store_snapshot(db, self.bank, state)
            self.assertEqual(unpack_snapshot(packed, db, self.bank), state)
            count, = db.execute('select count(*) from checkpoint_records where bank=? and payload=?',
                               (self.bank, dumps(large))).fetchone()
            self.assertEqual(count, 1)

    def test_pruning_retains_history_blocks_and_their_contents(self):
        history = [{'role': 'assistant', 'content': f'entry {i}'} for i in range(70)]
        host = {self.source: {'conversations': [{'history': history}]}}
        self.engine.append(self.bank, self.source, 'turn', 'assistant', 'text', host=host)
        with self.engine.transaction() as db:
            unused, = store_records(db, self.bank, ['unused'])
            self.engine._prune_checkpoint_records(db, self.bank)
            raw, = db.execute('select host from messages').fetchone()
            self.assertEqual(read_host(db, self.bank, raw, source_only=True), host)
            self.assertIsNone(db.execute('select 1 from checkpoint_records where digest=?', (unused,)).fetchone())
