import tempfile
import unittest

from clam_gui.core import Plan, Store
from clam_gui.results import summarize


WARNING = '/synthetic/file: Heuristics.Limits.Exceeded.MaxScanSize FOUND\nInfected files: 1\n'


class ScanReviewTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name)
        self.plan = Plan('test', [directory.name], [])
        self.key = self.store.save_profile(self.plan)

    def save(self, output=WARNING):
        self.store.save('2026-11-30T02:00:00+09:00', self.plan.describe(),
                        summarize(1, output), output, self.key)
        return self.store.history_entries(self.key, self.plan)[0]

    def test_review_is_separate_and_reversible(self):
        entry = self.save()
        self.assertIsNone(self.store.review_timestamp(entry))
        stamp = self.store.review_timestamp(entry, reviewed=True)
        self.assertTrue(stamp)
        self.assertEqual(Store(self.store.path.parent).review_timestamp(entry), stamp)
        self.assertEqual(self.store.history_entries(self.key, self.plan)[0], entry)
        self.assertIsNone(self.store.review_timestamp(entry, reviewed=False))

    def test_future_scan_is_not_reviewed(self):
        entry = self.save()
        self.store.review_timestamp(entry, reviewed=True)
        self.assertIsNone(self.store.review_timestamp(self.save()))

    def test_deleted_or_modified_record_loses_review(self):
        entry = self.save()
        self.store.review_timestamp(entry, reviewed=True)
        with self.store.connect() as db:
            db.execute('DELETE FROM scans WHERE rowid=?', (entry.id,))
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM scan_reviews').fetchone()[0], 0)
        entry = self.save()
        self.store.review_timestamp(entry, reviewed=True)
        with self.store.connect() as db:
            db.execute('UPDATE scans SET output=output || ? WHERE rowid=?', ('changed', entry.id))
        with self.assertRaises(ValueError):
            self.store.review_timestamp(entry)
        self.assertIsNone(self.store.review_timestamp(self.store.history_entries(self.key, self.plan)[0]))

    def test_threat_and_truncated_logs_cannot_be_reviewed_as_warnings(self):
        for output in (WARNING + '/synthetic/other: Test-Signature FOUND\n',
                       '出力が大きいため末尾のみ保存しています。\n' + WARNING):
            entry = self.save(output)
            self.assertFalse(entry.can_review_warnings())
            with self.assertRaises(ValueError):
                self.store.review_timestamp(entry, reviewed=True)
