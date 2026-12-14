from dataclasses import replace
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
try:
    from gi.repository import GLib
    from clam_gui.gio_watch import Observers, removable_mount
    HAS_GIO = True
except ImportError:
    HAS_GIO = False
from clam_gui.core import Store, Plan
from clam_gui.automation import Automation, rename_digest, signature


class Volumes:
    def __init__(self):self.mounts=[]
    def get_mounts(self):return self.mounts
    def connect(self,*args):return len(args)
    def disconnect(self,*args):pass


@unittest.skipUnless(HAS_GIO, 'GIO is not installed')
class GioWatchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.folder=self.root/'watched';self.folder.mkdir()
        self.store=Store(self.root/'data')
        self.plan=Plan('watch',[str(self.folder)],[],kind='watch')
        self.engine=Automation(self.store,lambda callback:callback(),lambda *args:None)
        self.volumes=Volumes()
        self.source=Observers(self.engine,self.volumes)
        self.addCleanup(self.source.close)

    def wait(self,predicate):
        deadline=time.monotonic()+3
        while not predicate() and time.monotonic()<deadline:
            GLib.MainContext.default().iteration(False);time.sleep(.001)
        self.assertTrue(predicate())

    def mount(self,path=None,removable=True,native=True):
        path=str(path or self.folder)
        drive=SimpleNamespace(is_removable=lambda:removable,is_media_removable=lambda:removable)
        root=SimpleNamespace(is_native=lambda:native,get_path=lambda:path,get_uri=lambda:'file://'+path)
        return SimpleNamespace(get_root=lambda:root,get_name=lambda:'Synthetic USB',get_volume=lambda:SimpleNamespace(get_drive=lambda:drive))

    def test_only_removable_native_data_mounts_are_accepted(self):
        self.assertIsNotNone(removable_mount(self.mount()))
        self.assertIsNone(removable_mount(self.mount(removable=False)))
        self.assertIsNone(removable_mount(self.mount(native=False)))
        self.assertIsNone(removable_mount(self.mount(path='/')))

    def test_existing_mounts_wait_for_manual_request_and_reconnect_gets_new_identity(self):
        mount=self.mount();self.volumes.mounts=[mount]
        self.engine.configure([],True)
        self.source.remember_mount(mount,scan=False)
        self.assertFalse(self.engine.media_pending)
        self.assertEqual(self.source.scan_connected(),1)
        token=self.engine.media_pending[0]
        self.source.mount_added(None,mount)
        self.assertEqual(len(self.engine.media_pending),1)
        self.source.mount_removed(None,mount)
        self.assertFalse(self.engine.media_pending)
        self.source.mount_added(None,mount)
        self.assertNotEqual(token,self.engine.media_pending[0])

    def test_real_directory_events_ignore_partial_and_detect_final_rename(self):
        existing=self.folder/'old';existing.touch()
        self.engine.configure([('watch',self.plan)],False)
        self.source.configure([('watch',self.plan)])
        self.wait(lambda:self.source.idle is None)
        self.assertFalse(self.engine.queue.pending)
        temporary=self.folder/'new.crdownload';temporary.write_text('synthetic data')
        temporary.rename(self.folder/'new.txt')
        self.wait(lambda:('watch',str(self.folder/'new.txt')) in self.engine.queue.pending)
        self.assertFalse(any(key[1].endswith('.crdownload') for key in self.engine.queue.pending))

    def test_verified_rename_reuses_only_matching_content(self):
        import os
        from gi.repository import Gio
        if not hasattr(os, 'O_NOFOLLOW'):
            self.skipTest('Descriptor-based verification unavailable')
        self.engine.configure([('watch',self.plan)],False)
        self.source.configure([('watch',self.plan)])
        for changed in (False, True):
            old = self.folder / f'old-{changed}'
            new = self.folder / f'new-{changed}'
            old.write_bytes(b'old')
            stamp = signature(old)
            self.engine.queue.completed['watch',str(old)] = stamp
            self.engine.queue.rename_digests['watch',str(old)] = rename_digest(old, stamp)
            old.rename(new)
            if changed:
                new.write_bytes(b'new')
                os.utime(new, ns=(stamp[3], stamp[3]))
            self.source.event(None, Gio.File.new_for_path(str(old)), Gio.File.new_for_path(str(new)),
                              Gio.FileMonitorEvent.RENAMED, 'watch')
            self.assertEqual(('watch',str(new)) in self.engine.queue.pending, changed)

    def test_late_write_completion_only_reuses_verified_result(self):
        import os
        from gi.repository import Gio
        if not hasattr(os, 'O_NOFOLLOW'):
            self.skipTest('Descriptor-based verification unavailable')
        self.engine.configure([('watch', self.plan)], False)
        self.source.configure([('watch', self.plan)])
        path = self.folder / 'document'
        path.write_bytes(b'old')
        ident = 'watch', str(path)
        stamp = signature(path)
        self.engine.queue.completed[ident] = stamp
        self.engine.queue.rename_digests[ident] = rename_digest(path, stamp)
        file = Gio.File.new_for_path(str(path))
        self.source.event(None, file, None, Gio.FileMonitorEvent.CHANGES_DONE_HINT, 'watch')
        self.assertNotIn(ident, self.engine.queue.pending)
        self.source.event(None, file, None, Gio.FileMonitorEvent.CHANGED, 'watch')
        self.assertIn(ident, self.engine.queue.pending)
        self.engine.queue.pending.clear()
        self.engine.queue.completed[ident] = stamp
        self.engine.queue.rename_digests[ident] = rename_digest(path, stamp)
        path.write_bytes(b'new')
        self.source.event(None, file, None, Gio.FileMonitorEvent.CHANGES_DONE_HINT, 'watch')
        self.assertIn(ident, self.engine.queue.pending)

    def test_recursive_setup_excludes_subtree_and_does_not_follow_symlink(self):
        (self.folder/'child').mkdir();(self.folder/'excluded').mkdir()
        try:
            (self.folder/'link').symlink_to(self.root/'data',target_is_directory=True)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                self.skipTest("Windows symlink privilege unavailable")
            raise
        plan=replace(self.plan,excluded_dirs=[str(self.folder/'excluded')])
        self.engine.configure([('watch',plan)],False);self.source.configure([('watch',plan)])
        self.wait(lambda:self.source.idle is None)
        self.assertEqual(len(self.source.monitors),2)

    def test_missing_root_is_reported_and_can_be_retried(self):
        self.source.clock=lambda:0
        missing=self.folder/'missing';plan=replace(self.plan,targets=[str(missing)])
        self.engine.configure([('watch',plan)],False);self.source.configure([('watch',plan)])
        self.wait(lambda:self.source.idle is None)
        self.assertIn('watch',self.engine.errors)
        missing.mkdir()
        self.source.clock=lambda:30
        self.source.configure([('watch',plan)])
        self.wait(lambda:self.source.idle is None)
        self.assertIn(('watch',str(missing)),self.source.monitors)
        self.assertNotIn('watch',self.engine.errors)

    def test_monitor_cap_reports_incomplete_coverage(self):
        (self.folder/'child').mkdir();self.source.limit=1
        self.engine.configure([('watch',self.plan)],False);self.source.configure([('watch',self.plan)])
        self.wait(lambda:self.source.idle is None)
        self.assertEqual(len(self.source.monitors),1)
        self.assertIn('上限',self.engine.errors['watch'])

    def test_cap_reports_every_plan_with_uncovered_descendants(self):
        (self.folder/'child'/'grandchild').mkdir(parents=True)
        other=self.root/'other';(other/'child').mkdir(parents=True)
        plans=[('a',self.plan),('b',replace(self.plan,targets=[str(other)]))]
        self.source.limit=3
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertEqual(len(self.source.monitors),3)
        self.assertIn('a',self.engine.errors)
        self.assertIn('b',self.engine.errors)

    def test_inventory_exception_releases_source_and_retries_only_failed_plan(self):
        import sqlite3
        from unittest.mock import Mock
        (self.folder/'child').mkdir();(self.folder/'file').touch()
        other=self.root/'other';other.mkdir()
        plans=[('healthy',replace(self.plan,targets=[str(other)])),('failed',self.plan)]
        self.source.clock=lambda:0
        self.source.inventory=Mock(side_effect=sqlite3.OperationalError('temporary inventory failure'))
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        healthy=self.source.monitors['healthy',str(other)]
        self.assertIn('failed',self.engine.errors)
        self.assertNotIn(('failed',str(self.folder)),self.source.monitors)
        self.source.configure(plans)
        self.assertFalse(self.source.discovering)
        self.source.clock=lambda:30;self.source.inventory=Mock()
        self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIs(self.source.monitors['healthy',str(other)],healthy)
        self.assertIn(('failed',str(self.folder/'child')),self.source.monitors)
        self.assertNotIn('failed',self.engine.errors)

    def capacity_setup(self, *, extra_depth=False):
        deep=self.folder/'child'/'deep';deep.mkdir(parents=True)
        if extra_depth:(deep/'below').mkdir()
        other=self.root/'other';other.mkdir()
        healthy=self.root/'healthy';healthy.mkdir()
        (self.folder/'existing').touch()
        plans=[('a',self.plan),('b',replace(self.plan,targets=[str(other)])),
               ('c',replace(self.plan,targets=[str(healthy)]))]
        self.source.clock=lambda:0;self.source.limit=4
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIn('a',self.source.capacity_pending)
        self.assertNotIn(('a',str(deep)),self.source.monitors)
        return plans,deep,other,healthy

    def test_freed_capacity_recovers_missing_subtree_without_replacing_healthy_watches(self):
        plans,deep,other,healthy=self.capacity_setup()
        root_watch=self.source.monitors['a',str(self.folder)]
        healthy_watch=self.source.monitors['c',str(healthy)]
        gap=deep/'arrived-during-gap';gap.touch()
        plans=[item for item in plans if item[0]!='b']
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertEqual(len(self.source.monitors),4)
        self.assertIs(self.source.monitors['a',str(self.folder)],root_watch)
        self.assertIs(self.source.monitors['c',str(healthy)],healthy_watch)
        self.assertIn(('a',str(deep)),self.source.monitors)
        self.assertIn(('a',str(gap)),self.engine.queue.pending)
        self.assertNotIn(('a',str(self.folder/'existing')),self.engine.queue.pending)
        self.assertNotIn('a',self.engine.errors)
        self.assertFalse(self.source.capacity_pending)
        self.assertFalse(self.source.recovering);self.assertFalse(self.source.recovery_new)
        fresh=deep/'fresh';fresh.touch()
        self.wait(lambda:('a',str(fresh)) in self.engine.queue.pending)

    def test_full_capacity_keeps_bounded_recovery_marker_without_rescanning(self):
        plans,deep,other,healthy=self.capacity_setup()
        watches=dict(self.source.monitors)
        for now in (1,30,300,600):
            self.source.clock=lambda:now
            self.source.configure(plans)
            self.assertIsNone(self.source.idle)
            self.assertEqual(self.source.monitors,watches)
            self.assertEqual(set(self.source.capacity_pending),{'a'})
            self.assertIn('上限',self.engine.errors['a'])
        self.source.configure([])
        self.assertFalse(self.source.capacity_pending)
        self.assertFalse(self.source.recovering);self.assertFalse(self.source.recovery_new)

    def test_partial_recovery_keeps_warning_until_remaining_capacity_is_freed(self):
        plans,deep,other,healthy=self.capacity_setup(extra_depth=True)
        plans=[item for item in plans if item[0]!='b']
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIn(('a',str(deep)),self.source.monitors)
        self.assertNotIn(('a',str(deep/'below')),self.source.monitors)
        self.assertIn('a',self.source.capacity_pending);self.assertIn('a',self.engine.errors)
        plans=plans[:1]
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIn(('a',str(deep/'below')),self.source.monitors)
        self.assertNotIn('a',self.source.capacity_pending);self.assertNotIn('a',self.engine.errors)

    def test_removed_directory_capacity_is_reused_by_another_plan(self):
        plans,deep,other,healthy=self.capacity_setup()
        other.rmdir()
        self.wait(lambda:('b',str(other)) not in self.source.monitors)
        self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIn(('a',str(deep)),self.source.monitors)
        self.assertNotIn('a',self.engine.errors)
        self.assertIn('b',self.engine.errors)

    def test_recovery_preserves_unrelated_plan_warning(self):
        plans,deep,other,healthy=self.capacity_setup()
        self.engine.errors['a']='別の警告を保持する'
        plans=[item for item in plans if item[0]!='b']
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIn(('a',str(deep)),self.source.monitors)
        self.assertEqual(self.engine.errors['a'],'別の警告を保持する')
        self.assertNotIn('a',self.source.capacity_pending)

    def test_queue_capacity_overflow_also_recovers_after_another_plan_is_removed(self):
        for index in range(3):(self.folder/str(index)).mkdir()
        other=self.root/'other';other.mkdir()
        plans=[('a',self.plan),('b',replace(self.plan,targets=[str(other)]))]
        self.source.limit=4
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        self.assertIn('a',self.source.overflow)
        self.assertIn('a',self.source.capacity_pending)
        self.assertEqual(len(self.source.monitors),4)
        plans=plans[:1]
        self.engine.configure(plans,False);self.source.configure(plans)
        self.wait(lambda:self.source.idle is None)
        for index in range(3):self.assertIn(('a',str(self.folder/str(index))),self.source.monitors)
        self.assertNotIn('a',self.engine.errors)
        self.assertFalse(self.source.capacity_pending)
