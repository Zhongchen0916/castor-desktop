import sqlite3
import unittest
import uuid
import native_sync as sync


class ContextTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(sync.transfer([], 300, 'next'), ('next', False))

    def test_skip_tools(self):
        turns = [(1, 'Claude', False, 'chosen color', ['raw-tool-output']),
                 (2, 'Claude', True, '<system-reminder>ignore-me', [])]
        text, short = sync.transfer(turns, 500, 'next')
        self.assertFalse(short)
        self.assertIn('chosen color', text)
        self.assertNotIn('raw-tool-output', text)
        self.assertNotIn('ignore-me', text)
        self.assertTrue(text.endswith('next'))

    def test_long_chat(self):
        turns = [(i, 'Claude', False, 'sample line ' + str(i), []) for i in range(1000)]
        text, short = sync.transfer(turns, 300, 'continue')
        self.assertTrue(short)
        self.assertIn('sample line 999', text)
        self.assertLess(len(text), 5000)
        self.assertEqual(len(turns), 1000)

    def test_relink(self):
        with sqlite3.connect(':memory:') as db:
            sync.ensure(db)
            for i in range(2):
                sid = str(uuid.uuid4())
                sync.link(db, 'demo', 'Codex', sid, i)
            self.assertEqual(db.execute('select sid from native_links').fetchall(), [(sid,)])


if __name__ == '__main__':
    unittest.main()
