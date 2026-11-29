"""Per-file JSON locking and incremental event-log reads.

The event cache must never serve stale data across appends or log recreation.
digest() is deliberately uncached: the review flow detects same-stat content
mutation by comparing a freshly computed hash, which a (mtime, size) cache would weaken."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.app.drama.library import Library, path_lock
from backend.app.drama.runner import WorkflowRunner


class LibraryCacheCase(unittest.TestCase):
    def setUp(self):
        temporary_root = Path(__file__).resolve().parents[2] / 'tmp'
        temporary_root.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix='library-cache-test-', dir=temporary_root)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def test_path_lock_is_per_file(self):
        one = self.base / 'one.json'
        two = self.base / 'two.json'
        self.assertIs(path_lock(one), path_lock(one))
        self.assertIsNot(path_lock(one), path_lock(two))

    def test_events_reads_incrementally_with_stable_cursors(self):
        runner = WorkflowRunner(Library(self.base / 'data'))
        task_id = 'b' * 32
        task_dir = runner.directory / task_id
        task_dir.mkdir(parents=True)
        (task_dir / 'task.json').write_text(json.dumps({'id': task_id}), encoding='utf-8')
        events = task_dir / 'events.jsonl'
        events.write_text(json.dumps({'text': '一'}) + '\n' + json.dumps({'text': '二'}) + '\n', encoding='utf-8')

        first = runner.events(task_id, 0)
        self.assertEqual([e['text'] for e in first['events']], ['一', '二'])
        self.assertEqual(first['cursor'], 2)

        # A trailing partial line is invisible until its newline arrives.
        full_line = json.dumps({'text': '三'})
        with events.open('a', encoding='utf-8') as stream:
            stream.write(full_line[:-1])
        partial = runner.events(task_id, 2)
        self.assertEqual(partial['events'], [])
        self.assertEqual(partial['cursor'], 2)
        with events.open('a', encoding='utf-8') as stream:
            stream.write(full_line[-1:] + '\n')
        completed = runner.events(task_id, 2)
        self.assertEqual([e['text'] for e in completed['events']], ['三'])
        self.assertEqual(completed['cursor'], 3)

        # Recreated (truncated) log resets the cursor space instead of drifting.
        events.write_text(json.dumps({'text': '新'}) + '\n', encoding='utf-8')
        reset = runner.events(task_id, 0)
        self.assertEqual([e['text'] for e in reset['events']], ['新'])
        self.assertEqual(reset['cursor'], 1)
        self.assertEqual(runner.events(task_id, 1)['events'], [])


if __name__ == '__main__':
    unittest.main()
