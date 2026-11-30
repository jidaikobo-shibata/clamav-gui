import datetime
from pathlib import Path
import tempfile
import unittest
from clam_gui.notifications import definition_status, scan_notification, scheduled_definition_status


class NotificationTests(unittest.TestCase):
    def test_scheduled_age_uses_daily_build_time_at_three_day_boundary(self):
        stamp = 1760000000
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)/'daily.cld'
            path.write_bytes(f'ClamAV-VDB:date:12:1:1:hash:signature:builder:{stamp}'.encode().ljust(512))
            boundary = datetime.datetime.fromtimestamp(stamp + 3 * 86400).astimezone()
            self.assertIn('正常', scheduled_definition_status(root, boundary))
            warning = scheduled_definition_status(root, boundary + datetime.timedelta(seconds=1))
            self.assertIn('現在の定義で検査を続けます', warning)
            self.assertIn('FreshClam', warning)
            path.write_bytes(b'invalid')
            self.assertIn('確認できません', scheduled_definition_status(root, boundary))

    def test_home_completion_has_existing_script_information(self):
        started = datetime.datetime(2026, 11, 16, 2, 0, 0)
        finished = started + datetime.timedelta(hours=1, minutes=23, seconds=4)
        title, body, urgency = scan_notification('ホーム全体', '検査完了：168ファイル\n定義ファイル：正常',
            'Scanned files: 168\nEngine version: 1.5.4', started, finished)
        self.assertIn('完了', title)
        for expected in ['ホーム全体', '2026/11/16 03:23:04', '168', '1時間23分4秒', '正常', '1.5.4']:
            self.assertIn(expected, body)
        self.assertEqual(urgency, 'normal')

    def test_errors_and_detection_are_critical(self):
        now = datetime.datetime.now()
        for status in ['検出あり', '検出あり・検査不完了', '検査不完了']:
            title, body, urgency = scan_notification('対象', status, '', now, now)
            self.assertEqual(urgency, 'critical')
            self.assertIn('ログを確認', body)

    def test_definition_age(self):
        import os
        now = datetime.datetime.now().astimezone()
        with tempfile.TemporaryDirectory() as root:
            self.assertIn('確認できません', definition_status(root, now))
            path = Path(root)/'daily.cld'
            path.touch()
            self.assertIn('正常', definition_status(root, now))
            old = now.timestamp() - 5*86400
            os.utime(path, (old, old))
            self.assertIn('古い可能性', definition_status(root, now))

    def test_mailbox_notification_explains_unit_without_private_details(self):
        from clam_gui.mailboxes import MAILBOX_NOTE
        now = datetime.datetime.now()
        title, body, urgency = scan_notification('home', '検出あり\n' + MAILBOX_NOTE +
            '（保存ファイル：1件）\n保存ファイル自体は削除せず、メールアプリで確認してください。',
            '', now, now)
        self.assertIn('メール保存ファイル', title)
        self.assertIn('メールアプリで確認', body)
        self.assertEqual(urgency, 'critical')
