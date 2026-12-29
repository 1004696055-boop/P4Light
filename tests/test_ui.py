"""Exercise the real Qt entry points against loopback p4d. No production I/O."""
import os
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt

import main
import popo
from dialogs import NoticePicker, Review, Rename
from tests.sandbox import sandbox


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = main.application()

    def wait(self, test):
        start = time.monotonic()
        while not test():
            if time.monotonic() - start > 75:
                self.fail(self.w.feedback.text() + ': ' + self.w.empty_note.text())
            QTest.qWait(25)

    def test_rounded_popup_menus_and_folder_confirmation(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLineEdit, QMenu
        from dialogs import FolderRename
        from theme import apply_theme
        self.addCleanup(apply_theme, False)
        for dark in (False, True):
            apply_theme(dark)
            dialog = FolderRename(None, '一级/旧目录')
            self.assertTrue(dialog.keep.isChecked())
            self.assertTrue(dialog.linked.isChecked())
            dialog.name.setText('新目录')
            dialog.accept()
            self.assertEqual(dialog.dest, '一级/新目录')
            field = QLineEdit()
            for menu in (QMenu(), field.createStandardContextMenu()):
                menu.addAction('粘贴文件夹')
                menu.setAttribute(Qt.WA_DontShowOnScreen)
                menu.show()
                self.app.processEvents()
                self.assertTrue(menu.testAttribute(Qt.WA_TranslucentBackground))
                self.assertTrue(menu.mask().contains(menu.rect().center()))
                for x in (0, menu.width()-1):
                    for y in (0, menu.height()-1):
                        self.assertFalse(menu.mask().contains(QPoint(x, y)))
                menu.close()

    def test_rename_dialog_both_trees_then_depot_only(self):
        from PySide6.QtWidgets import QMessageBox
        from changes import collect_uploads, execute, plan
        from dialogs import FolderRename
        from widgets import ROLE
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            src = base / '初稿'
            (src / '分支').mkdir(parents=True)
            (src / '分支/文件.txt').write_bytes(b'data')
            execute(p, plan(p, collect_uploads('', [src])), 'init')
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            def rename(old, new, linked=True):
                def fill(dialog):
                    self.assertTrue(dialog.linked.isChecked())
                    dialog.linked.setChecked(linked)
                    dialog.name.setText(new)
                    dialog.accept()
                    return dialog.result()
                with patch.object(FolderRename, 'exec', fill), patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes) as confirm:
                    w.rename_folder(old)
                    report.assert_not_called()
                    self.assertIn('同步更改 Depot 和本地' if linked else '只更改 Depot', confirm.call_args.args[2])
                self.wait(lambda: w.ready and not w.loading)
                self.assertEqual(w.folder, new + '/分支')
                self.assertIsNone(w.find_node(w.tree, old))
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.goto('初稿/分支')
                self.wait(lambda: w.ready and not w.loading)
                w.switch_mode('local')
                self.wait(lambda: w.ready and not w.loading)
                rename('初稿', '定稿')
                w.switch_mode('depot')
                self.wait(lambda: w.ready and not w.loading)
                rename('定稿', '初稿')
                for mode in ('depot', 'local'):
                    tree = w.trees[False, mode]
                    self.assertIsNone(w.find_node(tree, '定稿'))
                    self.assertEqual(tree.currentItem().data(0, ROLE), '初稿/分支')
                rename('初稿', '线上', False)
                for mode, expected in [('local', '初稿'), ('depot', '线上')]:
                    w.switch_mode(mode)
                    self.wait(lambda: w.ready and not w.loading)
                    self.assertEqual(w.folder, expected + '/分支')
                    self.assertEqual(w.tree.topLevelItem(0).childCount(), 1)
                report.assert_not_called()
            finally:
                w.close()
                for worker in (w.large, w.transfer_jobs, w.disk, w.jobs, w.thumbs):
                    worker.pool.waitForDone()

    def test_tree_folder_clipboard_and_selection_after_rename(self):
        from PySide6.QtWidgets import QMessageBox, QMenu
        from widgets import ROLE
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            p.path('原名/子').mkdir(parents=True)
            p.path('原名/子/图.txt').write_bytes(b'private')
            p.path('目标').mkdir()
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.switch_mode('local', '原名/子')
                self.wait(lambda: w.ready and not w.loading)
                def action(rel, name):
                    def trigger(menu, pos):
                        items = {a.text(): a for a in menu.actions()}
                        self.assertEqual(items['粘贴文件夹'].isEnabled(), w.folder_clipboard is not None)
                        self.assertEqual('重命名…' in items, bool(rel))
                        items[name].trigger()
                    node = w.find_node(w.tree, rel)
                    class Menu(QMenu):
                        exec = trigger
                    with patch('main.QMenu', Menu):
                        w.folder_menu(w.tree.visualItemRect(node).center())
                with patch.object(QMessageBox, 'question', return_value=QMessageBox.Yes) as confirm:
                    w.transfer_folder('原名', '新名', 'local', '重命名', False)
                    confirm.assert_not_called()
                    report.assert_called_once()
                    report.reset_mock()
                    w.transfer_folder('原名', '新名', 'local', '重命名')
                    self.wait(lambda: w.ready and not w.loading)
                    self.assertEqual(w.shared, '新名/子')
                    self.assertEqual(w.tree.currentItem().data(0, ROLE), w.shared)
                    self.assertIsNone(w.find_node(w.tree, '原名'))
                    action('新名', '复制文件夹')
                    action('目标', '粘贴文件夹')
                    self.wait(lambda: not w.loading)
                    self.assertTrue(p.path('目标/新名/子/图.txt').is_file())
                    action('新名/子', '剪切文件夹')
                    confirm.return_value = QMessageBox.No
                    action('', '粘贴文件夹')
                    self.assertTrue(p.path('新名/子').is_dir())
                    self.assertIsNotNone(w.folder_clipboard)
                    confirm.return_value = QMessageBox.Yes
                    action('', '粘贴文件夹')
                    self.wait(lambda: not w.loading)
                    self.assertEqual(w.folder, '子')
                    self.assertIsNone(w.folder_clipboard)
                    self.assertEqual(p.path('子/图.txt').read_bytes(), b'private')
                    report.assert_not_called()
            finally:
                w.close()
                for worker in (w.large, w.transfer_jobs, w.disk, w.jobs, w.thumbs):
                    worker.pool.waitForDone()

    def test_warm_theme_tree_and_saved_split(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QColor, QPalette
        from theme import apply_theme, tone

        self.addCleanup(apply_theme, False)
        with TemporaryDirectory() as temp, patch('main.APP_DIR', Path(temp)), patch.object(main.Window, 'connect'):
            profile = main.Profile('', 'tester', 'sandbox', 'cp936', '//depot', 'D:/test')
            w = main.Window(profile)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.app.processEvents()
                root = w.node('', w.tree)
                child = w.node('示例目录', root)
                root.setExpanded(True)
                w.tree.setCurrentItem(child)
                w.display(([], [main.Entry('测试.txt', (12, 1), 1, 1, 12)]))
                w.gallery.setCurrentRow(0)
                w.theme_toggle.click()
                self.app.processEvents()
                self.assertTrue(w.dark)
                for name in ('window', 'side', 'card', 'selected', 'folderIcon', 'folderFace'):
                    color = QColor(tone(name))
                    self.assertGreater(color.red(), color.blue())
                    self.assertLessEqual(color.red()-color.blue(), 14)
                self.assertEqual(tone('accent'), '#FFFFFF')
                self.assertEqual((tone('primary'), tone('primaryText')), ('#FFFFFF', '#000000'))
                self.assertNotEqual(tone('text'), tone('accent'))
                self.assertEqual(self.app.palette().color(QPalette.Highlight), QColor(tone('highlight')))
                self.assertEqual(w.upload.palette().color(QPalette.ButtonText), QColor('black'))
                self.assertIn(tone('ink'), w.crumbs.links.text())
                self.assertIs(w.tree.currentItem(), child)
                self.assertEqual([e.rel for e in w.selected()], ['测试.txt'])
                for b in (w.trash, w.upload_more, w.sort):
                    self.assertEqual((b.text(), b.objectName()), ('', 'flat'))
                    self.assertFalse(b.icon().isNull())
                    self.assertTrue(b.accessibleName())
                with patch.object(w, 'popup', lambda m, _: m.actions()[1].trigger()):
                    w.sort.click()
                self.assertEqual(w.sort.text(), '')
                self.assertIn('大小', w.sort.toolTip())
                rect = w.tree.visualItemRect(child)
                img = w.tree.viewport().grab().toImage()
                scale = img.devicePixelRatio()
                for x in range(rect.left()-w.tree.indentation(), rect.left()+12):
                    self.assertEqual(img.pixelColor(round(x*scale), round((rect.top()+4)*scale)),
                                     QColor(tone('selected')))
                QTest.mouseClick(w.tree.viewport(), Qt.LeftButton,
                                 pos=QPoint(rect.left()-w.tree.indentation()//2, rect.center().y()))
                self.assertTrue(child.isExpanded())
                handle = w.splitter.handle(1)
                center = handle.rect().center()
                before = w.splitter.sizes()[0]
                QTest.mousePress(handle, Qt.LeftButton, pos=center)
                QTest.mouseMove(handle, center+QPoint(88, 0))
                QTest.mouseRelease(handle, Qt.LeftButton, pos=center)
                sizes = w.splitter.sizes()
                self.assertGreater(sizes[0], before+50)
                w.appearance.sync()
                self.assertTrue((Path(temp) / 'appearance.ini').exists())
            finally:
                w.close()
            w2 = main.Window(profile)
            w2.setAttribute(Qt.WA_DontShowOnScreen)
            w2.show()
            try:
                self.app.processEvents()
                self.assertTrue(w2.dark)
                self.assertAlmostEqual(w2.splitter.sizes()[0], sizes[0], delta=1)
                w2.resize(1500, 850)
                self.app.processEvents()
                larger = w2.splitter.sizes()
                self.assertAlmostEqual(larger[0]/sum(larger), sizes[0]/sum(sizes), delta=.002)
                w2.theme_toggle.click()
                self.assertFalse(w2.dark)
                self.assertEqual(w2.splitter.sizes(), larger)
            finally:
                w2.close()

    def test_review_and_submit(self):
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            w.show()
            try:
                self.wait(lambda: w.ready)
                self.assertEqual(w.p.cfg.port, p.cfg.port)
                self.assertEqual(w.gallery.count(), 0)
                self.assertTrue(w.blank.isVisible())
                src = base / 'test.txt'
                src.write_bytes(b'sandbox\r\n')
                with patch.object(Review, 'exec', return_value=0), patch('popo.cli') as cli:
                    w.upload_sources([src])
                    self.wait(lambda: not w.checking)
                    cli.assert_not_called()
                self.assertFalse(p.root.exists())
                def accept(d):
                    d.accept()
                    return d.result()
                with patch.object(Review, 'exec', accept), patch('popo.cli') as cli:
                    w.upload_sources([src])
                    self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    cli.assert_not_called()
                report.assert_not_called()
                self.assertEqual(w.gallery.count(), 1)
                self.assertIn('已提交 CL', w.feedback.text())
                w.gallery.item(0).setSelected(True)
                with patch('popo.cli'), patch('popo.send') as send:
                    def compose(dialog):
                        dialog.team = popo.Contact('123', 'Demo')
                        self.assertEqual(dialog.editor.toPlainText(), '//depot/测试/test.txt')
                        dialog.editor.setPlainText('仅发消息，不再上传')
                        dialog.accept()
                        return dialog.result()
                    with patch.object(NoticePicker, 'exec', compose), patch('main.execute') as execute:
                        w.notify_file(p.path('test.txt'))
                        send.assert_called_once_with(popo.Notice(popo.Contact('123','Demo'),body='仅发消息，不再上传'), [p.path('test.txt')], progress=unittest.mock.ANY)
                        execute.assert_not_called()
                        self.assertFalse(w.last_notice.body)
                    with patch.object(NoticePicker, 'exec', return_value=0):
                        w.notify_file(p.path('test.txt'))
                        self.assertEqual(send.call_count,1)
                    editor = NoticePicker(w, ['//depot/测试/新图.psb'], published_path=p.path('新图.psb'))
                    self.assertTrue(editor.images.isChecked())
                    self.assertFalse(editor.attachments.isChecked())
                    self.assertEqual(editor.editor.toPlainText(), '//depot/测试/新图.psb')
                    self.assertNotIn('仅发消息', editor.editor.toPlainText())
                    self.assertIn('新图.psb', editor.editor.toPlainText())
                    editor.reject()
                self.assertTrue(w.rename.isEnabled())
                self.assertTrue(w.swap.isEnabled())
                rename = Rename(w, w.selected())
                rename.fields[2].setText('新版_')
                rename.accept()
                self.assertEqual(rename.requests[0].dest, '新版_test.txt')
                with patch.object(Review, 'exec', accept):
                    w.review(rename.requests)
                    self.wait(lambda: not w.loading)
                report.assert_not_called()
                self.assertTrue(p.path('新版_test.txt').exists())
                self.assertFalse(p.path('test.txt').exists())
                self.assertFalse(w.history.read(p.cfg, 'test.txt'))
                self.assertEqual(w.history.read(p.cfg, '新版_test.txt')[0]['depot'], p.cfg.depot + '/test.txt')
                w.search.setText('missing')
                self.assertEqual(w.gallery.count(), 0)
                w.search.clear()
                self.assertEqual(w.gallery.count(), 1)
                w.tabs['local'].click()
                self.wait(lambda: w.ready)
                self.assertEqual(w.mode, 'local')
                self.assertEqual(w.gallery.count(), 1)
                src2 = base / 'notify.txt'
                src2.write_bytes(b'notice')
                def consent(d):
                    d.choice = popo.Notice(popo.Contact('123', 'Demo'), body='编辑后的通知')
                    d.notify.setChecked(True)
                    return accept(d)
                with patch.object(Review, 'exec', consent), patch('popo.check_members'), patch('popo.send') as send:
                    with patch('main.execute', side_effect=main.UserError('test failure')):
                        w.upload_sources([src2])
                        self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    send.assert_not_called()
                    report.assert_called_once()
                    report.reset_mock()
                    send.side_effect = main.UserError('simulate notification failure')
                    w.upload_sources([src2])
                    self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[0].body, '编辑后的通知')
                    report.assert_called_once()
                    self.assertIn('不要重复上传', report.call_args.args[1])
                    self.assertEqual(p.stat_files([p.spec('notify.txt')])['notify.txt'].rev, 1)
            finally:
                w.close()
                w.large.pool.waitForDone()
                w.transfer_jobs.pool.waitForDone()
                w.disk.pool.waitForDone()
                w.jobs.pool.waitForDone()
                w.thumbs.pool.waitForDone()

    def test_browse_pin_drag_and_address(self):
        from PySide6.QtCore import QMimeData, QUrl, QPoint, QPointF
        from PySide6.QtGui import QDragEnterEvent, QDropEvent
        from changes import collect_uploads, execute, plan
        from widgets import ROLE
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            src = base / '浏览'
            (src / '分支').mkdir(parents=True)
            (src / '分支' / 'one.txt').write_text('first')
            execute(p, plan(p, collect_uploads('', [src])), 'init')
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            w.show()
            def drop(widget, path, pos=QPoint(30, 30)):
                data = QMimeData()
                data.setUrls([QUrl.fromLocalFile(str(path))])
                args = [Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier]
                enter = QDragEnterEvent(QPointF(pos), *args)
                self.app.sendEvent(widget, enter)
                self.assertTrue(enter.isAccepted())
                event = QDropEvent(QPointF(pos), *args)
                self.app.sendEvent(widget, event)
                self.assertTrue(event.isAccepted())
            try:
                self.wait(lambda: w.ready)
                with patch.object(w.p, 'read_dir', wraps=w.p.read_dir) as reads:
                    w.prefetch('浏览')
                    self.wait(lambda: not w.loading)
                    calls = reads.call_count
                    w.goto('浏览')
                    self.assertTrue(w.ready)
                    self.assertEqual(reads.call_count, calls)
                w.crumbs.start_edit()
                w.crumbs.edit.setText(p.cfg.depot + '/浏览/分支/')
                QTest.keyClick(w.crumbs.edit, Qt.Key.Key_Return)
                self.wait(lambda: w.ready and w.gallery.count() == 1)
                self.assertEqual(w.folder, '浏览/分支')
                depot_tree = w.tree
                w.tabs['local'].click()
                self.wait(lambda: w.ready and not w.loading)
                self.assertEqual(w.tree.currentItem().data(0, ROLE), '浏览/分支')
                self.assertEqual(w.crumbs.path, str(p.path('浏览/分支')))
                w.copy_btn.click()
                self.assertEqual(self.app.clipboard().text(), str(p.path('浏览/分支')))
                local_tree = w.tree
                local_tree.currentItem().setExpanded(False)
                other = base / '来源'
                other.mkdir()
                f = other / 'copy.txt'
                f.write_bytes(b'copy')
                drop(w.gallery.viewport(), f)
                self.wait(lambda: not w.loading)
                self.assertTrue(p.path('浏览/分支/copy.txt').exists())
                self.assertFalse(p.stat_files([p.spec('浏览/分支/copy.txt')]))
                self.assertEqual(set(w.tabs), {'depot', 'local'})
                w.search.setText('one')
                w.gallery.setCurrentRow(0)
                w.pin.click()
                self.wait(lambda: w.ready and not w.loading)
                self.assertEqual(w.source, p.path('浏览/分支'))
                self.assertEqual(w.search.text(), 'one')
                self.assertEqual([w.file_path(e.rel) for e in w.selected()], [p.path('浏览/分支/one.txt')])
                w.search.clear()
                self.assertEqual(w.gallery.count(), 2)
                self.assertFalse(w.sync.isVisible())
                (other / '素材.psd').mkdir()
                w.crumbs.start_edit()
                w.crumbs.edit.setText(f'"{other}"')
                QTest.mouseClick(w.title, Qt.LeftButton)
                self.wait(lambda: w.ready and w.source == other)
                self.assertEqual(w.gallery.count(), 2)
                self.assertTrue(w.gallery.item(0).data(ROLE).is_folder)
                self.assertEqual(w.file_path(w.entries[0].rel), f)
                w.open_item(w.gallery.item(0))
                self.wait(lambda: w.ready and w.source == other / '素材.psd')
                w.up.click()
                self.wait(lambda: w.ready and w.source == other)
                w.goto('浏览')
                w.gallery.setCurrentRow(1)
                with patch('widgets.drag_files') as drag:
                    pos = w.gallery.visualItemRect(w.gallery.item(1)).center()
                    QTest.mousePress(w.gallery.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
                    QTest.mouseMove(w.gallery.viewport(), pos + QPoint(35, 15), delay=40)
                    QTest.mouseMove(w.gallery.viewport(), pos + QPoint(65, 20), delay=40)
                    QTest.mouseRelease(w.gallery.viewport(), Qt.LeftButton, Qt.NoModifier, pos + QPoint(65, 20))
                    drag.assert_called_once_with(w.gallery, [f])
                w.gallery.setCurrentRow(1)
                w.tabs['depot'].click()
                w.goto('')
                self.wait(lambda: not w.loading)
                self.assertEqual(w.crumbs.path, str(other))
                self.assertEqual(w.item_path('copy.txt'), str(f))
                self.assertEqual([e.rel for e in w.selected()], ['copy.txt'])
                with patch.object(w, 'review') as review:
                    node = w.find_node(w.tree, '浏览')
                    drop(w.tree.viewport(), f, w.tree.visualItemRect(node).center())
                    self.assertEqual(review.call_args.args[0][0].rel, '浏览/copy.txt')
                    self.assertEqual(review.call_args.args[0][0].source, f)
                    drop(w.tabs['depot'], f)
                    self.assertEqual(review.call_args.args[0][0].rel, 'copy.txt')
                    w.tabs['local'].click()
                    self.assertEqual(w.folder, '浏览')
                    self.assertTrue(w.send_selected.isEnabled())
                    self.assertEqual(w.source, other)
                    self.assertEqual([e.rel for e in w.selected()], ['copy.txt'])
                    node = w.tree.currentItem()
                    drop(w.tree.viewport(), f, w.tree.visualItemRect(node).center())
                    self.wait(lambda: w.ready and not w.loading)
                    self.assertEqual(review.call_count, 2)
                    self.assertEqual(p.path('浏览/copy.txt').read_bytes(), b'copy')
                    self.assertFalse(p.stat_files([p.spec('浏览/copy.txt')]))
                self.assertEqual(w.source, other)
                self.assertEqual(local_tree.currentItem().data(0, ROLE), '浏览/分支')
                self.assertFalse(local_tree.currentItem().isExpanded())
                self.assertEqual(depot_tree.currentItem().data(0, ROLE), '浏览/分支')
                w.tabs['depot'].click()
                self.assertEqual(w.folder, '')
                w.pin.click()
                self.wait(lambda: w.ready)
                self.assertIsNone(w.source)
                self.assertIs(w.tree, local_tree)
                self.assertFalse(local_tree.currentItem().isExpanded())
                self.assertEqual(w.folder, '浏览/分支')
                w.tabs['depot'].click()
                self.wait(lambda: w.ready)
                w.crumbs.follow(str(len(w.crumbs.parts)-2))
                self.wait(lambda: w.ready)
                self.assertEqual(w.folder, '浏览')
                w.tabs['local'].click()
                self.wait(lambda: w.ready)
                self.assertEqual(w.folder, '浏览')
                with patch.object(Review, 'exec', return_value=0):
                    w.folder_action('浏览', 'local')
                self.assertTrue(p.path('浏览/分支/one.txt').is_file())
                report.assert_not_called()
            finally:
                w.close()
                w.large.pool.waitForDone()
                w.transfer_jobs.pool.waitForDone()
                w.disk.pool.waitForDone()
                w.jobs.pool.waitForDone()
                w.thumbs.pool.waitForDone()

    def test_recipient_picker_switching_groups_discards_stale_members(self):
        from dialogs import RecipientPicker
        from PySide6.QtWidgets import QWidget
        from unittest.mock import Mock
        owner = QWidget()
        owner.jobs, owner.team, owner.users = Mock(), None, []
        a, b = popo.Contact('123', '群甲'), popo.Contact('456', '群乙')
        one, two = popo.Contact('a@example.test', '甲'), popo.Contact('b@example.test', '乙')
        picker = RecipientPicker(owner)
        def callback():
            return owner.jobs.start.call_args.args[1]
        try:
            recent = callback()
            picker.group_query.setText('123')
            picker.group_query.lookup()
            callback()(True, ([a], False, ''))
            late = callback()
            recent(True, ([b], True, ''))
            self.assertEqual(picker.team, a)
            self.assertFalse(picker.confirm.isEnabled())
            picker.groups.item(0).setCheckState(Qt.Checked)
            self.assertTrue(picker.confirm.isEnabled())
            picker.group_query.setText('群')
            picker.group_query.lookup()
            self.assertTrue(picker.confirm.isEnabled())
            callback()(True, ([a, b], False, ''))
            picker.groups.setCurrentRow(1)
            callback()(True, (([two], True), [two], False))
            late(True, (([one], False), [one], False))
            self.assertEqual(picker.team, b)
            self.assertIn('20', picker.member_note.text())
            self.assertIn(two.id, picker.people.item(0).text())
            picker.people.item(0).setCheckState(Qt.Checked)
            self.assertEqual(list(picker.users.values()), [two])
            picker.groups.setCurrentRow(0)
            self.assertFalse(picker.users)
            self.assertEqual(picker.people.count(), 0)
            self.assertEqual(picker.recipients(), ((a, ()), (b, (two,))))
            callback()(True, (([one], False), [one], False))
            picker.people.item(0).setCheckState(Qt.Checked)
            self.assertEqual(picker.recipients(), ((a, (one,)), (b, (two,))))
            picker.show_chosen()
            picker.groups.item(1).setCheckState(Qt.Unchecked)
            self.assertEqual(picker.recipients(), ((a, (one,)),))
        finally:
            picker.reject()
            owner.close()

    def test_file_clipboard_depot_copy_local_and_upload_paste(self):
        from changes import Request, collect_uploads, execute, plan
        from PIL import Image
        import file_clipboard
        if self.app.platformName() != 'offscreen':
            self.skipTest('Requires isolated clipboard')
        cb = self.app.clipboard()
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            source = base / '测试 图.jpg'
            Image.new('RGB', (853, 375), 'green').save(source)
            text = base / '附加.txt'
            text.write_bytes(b'local')
            execute(p, plan(p, collect_uploads('原件', [source, text])), 'seed')
            rel = '原件/' + source.name
            execute(p, plan(p, [Request('local', rel)]), '')
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.goto('原件')
                self.wait(lambda: w.ready and not w.loading)
                w.gallery.setCurrentRow(next(i for i, e in enumerate(w.entries) if e.rel == rel))
                w.copy_files(True)
                report.assert_not_called()
                self.assertEqual(cb.image().width(), 853)
                self.assertEqual(bytes(cb.mimeData().data('image/jpeg')), source.read_bytes())
                self.assertFalse(cb.mimeData().hasUrls())
                w.gallery.selectAll()
                w.copy_files()
                exported = file_clipboard.pasted_files()
                self.assertEqual({f.name for f in exported}, {source.name, text.name})
                self.assertTrue(all(f.is_file() and not f.is_relative_to(p.root) for f in exported))
                self.assertFalse(p.path(rel).exists())
                w.switch_mode('local', '接收')
                self.wait(lambda: w.ready and not w.loading)
                w.paste_files()
                self.wait(lambda: not w.loading)
                report.assert_not_called()
                self.assertEqual(p.path('接收/' + source.name).read_bytes(), source.read_bytes())
                self.assertFalse(p.read_dir('接收', 'depot')[1])
                w.switch_mode('depot', '原件')
                self.wait(lambda: w.ready and not w.loading)
                draft = base / '新的文件.txt'
                draft.write_bytes(b'new')
                cb.setMimeData(file_clipboard.file_data([draft]))
                seen = []
                def cancel(dialog):
                    seen.append(dialog.steps[0].entry.rel)
                    return 0
                with patch.object(Review, 'exec', cancel):
                    w.paste_files()
                    self.wait(lambda: not w.checking)
                self.assertEqual(seen, ['原件/新的文件.txt'])
                self.assertFalse(p.path(seen[0]).exists())
                report.assert_not_called()
            finally:
                cb.clear()
                w.close()
                self.assertIsNone(w.clip_export)
                for jobs in (w.jobs, w.disk, w.thumbs):
                    jobs.pool.waitForDone()

    def test_copy_image_formats_and_shortcut_editor(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PySide6.QtGui import QKeySequence
        from PySide6.QtCore import QMimeData, QUrl
        from PIL import Image
        from dialogs import ShortcutDialog, Settings
        import file_clipboard
        import struct
        if self.app.platformName() != 'offscreen':
            self.skipTest('Requires isolated clipboard')
        with TemporaryDirectory() as temp, patch('main.APP_DIR', Path(temp) / 'state'), patch.object(main.Window, 'connect'), \
                patch.object(Settings, 'check_popo'), patch('main.error') as report:
            folder = Path(temp)
            cfg = main.Profile('server', 'tester', 'client', 'utf8', '//depot', temp)
            w = main.Window(cfg)
            w.p = main.P4(cfg)
            w.p.client_root = folder
            w.mode = 'local'
            w.show()
            cb = self.app.clipboard()
            try:
                for ext in ('gif', 'psd', 'psb'):
                    path = folder / ('原图.' + ext)
                    if ext == 'gif':
                        Image.new('RGB', (137, 93), 'red').save(path, save_all=True, append_images=[Image.new('RGB', (137, 93), 'blue')])
                    else:
                        v = 1 if ext == 'psd' else 2
                        header = struct.pack('>4sH6xHIIHHII', b'8BPS', v, 3, 93, 137, 8, 3, 0, 0)
                        path.write_bytes(header + bytes(4*v + 2) + b'\xff'*(137*93) + bytes(137*93*2))
                    w.clear_view('')
                    w.display(([], [main.Entry(path.name, main.stamp(path))]))
                    w.gallery.setCurrentRow(0)
                    w.activateWindow()
                    w.gallery.setFocus()
                    self.app.processEvents()
                    QTest.keyClick(w.gallery, Qt.Key_C, Qt.ControlModifier)
                    self.assertEqual(file_clipboard.pasted_files(), [path])
                    QTest.keyClick(w.gallery, Qt.Key_C, Qt.ControlModifier | Qt.AltModifier)
                    report.assert_not_called()
                    self.assertTrue(cb.mimeData().hasImage())
                    self.assertTrue(bytes(cb.mimeData().data('image/jpeg')).startswith(b'\xff\xd8'))
                    self.assertEqual(cb.image().size().toTuple(), (137, 93))
                    self.assertGreater(cb.image().pixelColor(0, 0).red(), 240)
                w.activateWindow()
                w.gallery.setFocus()
                self.app.processEvents()
                QTest.keyClick(w.gallery, Qt.Key_C, Qt.ControlModifier | Qt.ShiftModifier)
                self.assertEqual(cb.text(), str(path))
                with patch.object(w, 'drop_files') as drop:
                    cb.setText('plain text')
                    w.search.setFocus()
                    QTest.keyClick(w.search, Qt.Key_V, Qt.ControlModifier)
                    self.assertEqual(w.search.text(), 'plain text')
                    w.search.clear()
                    w.gallery.setFocus()
                    mixed = QMimeData()
                    mixed.setUrls([QUrl.fromLocalFile(str(path)), QUrl('https://example.invalid/x')])
                    cb.setMimeData(mixed)
                    w.paste_files()
                    drop.assert_not_called()
                    cb.setMimeData(file_clipboard.file_data([path]))
                    QTest.keyClick(w.gallery, Qt.Key_V, Qt.ControlModifier)
                    drop.assert_called_once_with([path], '', 'local')
                settings = Settings(w, cfg)
                with patch.object(ShortcutDialog, 'exec', return_value=0) as show:
                    settings.keys_button.click()
                    show.assert_called_once()
                keys = ShortcutDialog(settings)
                keys.fields['path'].setKeySequence(QKeySequence('Ctrl+C'))
                with patch('dialogs.error') as conflict:
                    keys.accept()
                    conflict.assert_called_once()
                keys.fields['path'].setKeySequence(QKeySequence('Ctrl+K'))
                keys.accept()
                w.activateWindow()
                w.gallery.setFocus()
                w.gallery.setCurrentRow(0)
                self.app.processEvents()
                QTest.keyClick(w.gallery, Qt.Key_K, Qt.ControlModifier)
                self.assertEqual(cb.text(), str(path))
                other = main.Window(cfg)
                self.assertEqual(other.shortcuts['path'][2].key().toString(), 'Ctrl+K')
                other.close()
                keys.reset()
                keys.accept()
                self.assertEqual(w.shortcuts['path'][2].key().toString(), 'Ctrl+Shift+C')
                settings.reject()
            finally:
                cb.clear()
                w.close()
                w.thumbs.pool.waitForDone()

    def test_file_shortcuts_match_menu_and_wait_for_confirmation(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from dialogs import HelperSend
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp) / 'state'), patch.object(main.Window, 'connect'), \
                patch('main.os.startfile') as explorer, patch('main.error') as report:
            root = Path(tmp)
            (root / 'art').mkdir()
            path = root / 'art' / 'a.txt'
            path.touch()
            cfg = main.Profile('server', 'tester', 'client', 'utf8', '//depot', tmp)
            w = main.Window(cfg)
            w.p = main.P4(cfg)
            w.p.client_root = root
            entries = [main.Entry('art/a.txt', main.stamp(path), rev=1), main.Entry('art/b.txt', rev=2, locked=True)]
            w.gallery.request.disconnect()
            w.clear_view('art')
            w.display(([], entries))
            w.show()
            w.activateWindow()
            w.gallery.setCurrentRow(0)
            w.gallery.setFocus()
            self.app.processEvents()
            ctrl, shift = Qt.ControlModifier, Qt.ControlModifier | Qt.ShiftModifier
            def press(key, mods=ctrl):
                QTest.keyClick(self.app.focusWidget(), key, mods)
            try:
                press(Qt.Key_Return)
                press(Qt.Key_Enter, ctrl | Qt.KeypadModifier)
                self.assertEqual([c.args for c in explorer.call_args_list], [(str(path.parent),)] * 2)
                with patch.object(w.p, 'published_file', return_value=('//depot/art/a.txt', 1)) as published, \
                        patch.object(NoticePicker, 'exec', return_value=0) as picker, patch('popo.send') as send:
                    w.search.setFocus()
                    press(Qt.Key_P)
                    press(Qt.Key_Return)
                    published.assert_not_called()
                    self.assertEqual(explorer.call_count, 2)
                    w.gallery.setFocus()
                    press(Qt.Key_P)
                    published.assert_called_once_with(path)
                    picker.assert_called_once()
                    send.assert_not_called()
                w.activateWindow()
                w.gallery.setFocus()
                self.app.processEvents()
                with patch.object(w, 'file_history') as history, patch.object(w, 'rename_files') as link, \
                        patch.object(w, 'review') as review, patch('main.QFileDialog.getOpenFileName', return_value=('', '')) as choose:
                    press(Qt.Key_H)
                    history.assert_called_once_with('art/a.txt')
                    press(Qt.Key_I, shift)
                    link.assert_called_once_with(associate=True)
                    press(Qt.Key_R)
                    choose.assert_called_once()
                    press(Qt.Key_U, shift)
                    self.assertEqual(review.call_args.kwargs['upload_root'], 'art')
                    w.gallery.setCurrentRow(1)
                    press(Qt.Key_R)
                    press(Qt.Key_U, shift)
                    choose.assert_called_once()
                    review.assert_called_once()
                    press(Qt.Key_D)
                    self.assertEqual(review.call_args.args[0], [main.Request('sync', 'art/b.txt')])
                    w.gallery.clearSelection()
                    press(Qt.Key_D)
                    self.assertEqual(review.call_count, 2)
                w.gallery.setCurrentRow(0)
                w.gallery.item(1).setSelected(True)
                with patch.object(w, 'notify_file') as notify, patch.object(w, 'check_files') as check, \
                        patch('popo.auth_status', return_value='tester'), patch.object(HelperSend, 'exec', return_value=0) as helper, \
                        patch('popo.send_helper_files') as send:
                    press(Qt.Key_P)
                    notify.assert_not_called()
                    press(Qt.Key_I)
                    check.assert_called_once_with(entries)
                    press(Qt.Key_P, shift)
                    helper.assert_called_once()
                    send.assert_not_called()
                report.assert_not_called()
            finally:
                w.close()
                w.jobs.pool.waitForDone()
                w.thumbs.pool.waitForDone()

    def test_directory_shortcut_focus_aliases_and_saved_keys(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from dialogs import ShortcutDialog, Settings
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp) / 'state'), patch.object(main.Window, 'connect'), \
                patch.object(Settings, 'check_popo'), patch('main.os.startfile') as explorer:
            cfg = main.Profile('server', 'tester', 'client', 'utf8', '//depot', tmp)
            w = main.Window(cfg)
            w.p = main.P4(cfg)
            w.p.client_root = Path(tmp)
            w.source = Path(tmp) / 'pinned'
            w.source.mkdir()
            w.tree.blockSignals(True)
            w.tree.setCurrentItem(w.node('', w.tree))
            w.clear_view('')
            w.display(([], []))
            w.show()
            w.activateWindow()
            w.tree.setFocus()
            self.app.processEvents()
            try:
                QTest.keyClick(w.tree, Qt.Key_Return, Qt.ControlModifier)
                explorer.assert_called_once_with(tmp)
                w.gallery.setFocus()
                QTest.keyClick(w.gallery, Qt.Key_Return, Qt.ControlModifier)
                self.assertEqual(explorer.call_args.args, (str(w.source),))
                w.appearance.setValue('keys/path', 'Ctrl+P')
                w.apply_shortcuts()
                self.assertEqual(w.shortcuts['path'][2].key().toString(), 'Ctrl+P')
                self.assertTrue(w.shortcuts['popo'][2].key().isEmpty())
                settings = Settings(w, cfg)
                keys = ShortcutDialog(settings)
                keys.fields['popo'].setKeySequence(main.QKeySequence('Ctrl+Return'))
                with patch('dialogs.error') as duplicate:
                    keys.accept()
                    duplicate.assert_called_once()
                keys.fields['popo'].setKeySequence(main.QKeySequence('Alt+P'))
                keys.fields['folder'].clear()
                keys.accept()
                self.assertEqual(w.shortcuts['popo'][2].key().toString(), 'Alt+P')
                self.assertFalse(w.tree_folder.keys())
                self.assertFalse(w.shortcuts['folder'][2].keys())
                keys.reset()
                keys.accept()
                self.assertEqual(w.tree_folder.key().toString(), 'Ctrl+Enter')
                settings.reject()
            finally:
                w.close()

    def test_depot_warm_children_and_metadata_before_preview(self):
        from changes import collect_uploads, execute, plan
        from widgets import ROLE
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.preview', return_value=None):
            src = base / '测试目录'
            for i in range(8):
                (src / str(i)).mkdir(parents=True)
                (src / str(i) / '样图.psd').write_bytes(b'image')
            (src / '1' / '嵌套').mkdir()
            (src / '1' / '嵌套' / '说明.txt').write_bytes(b'text')
            execute(p, plan(p, collect_uploads('', [src])), 'seed')
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            requests = []
            w.gallery.request.connect(lambda e: requests.append(e.rel))
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.goto('测试目录')
                self.wait(lambda: w.ready and not w.loading)
                target = '测试目录/0'
                self.wait(lambda: ('depot', target) in w.pages)
                self.assertEqual(len([k for k in w.pages if k[1].startswith('测试目录/')]), 6)
                self.assertEqual(w.pages['depot', '测试目录/1'][1], p.read_dir('测试目录/1', 'depot'))
                self.assertNotIn(('depot', '测试目录/1/嵌套'), w.pages)
                requests.clear()
                with patch.object(w.p, 'read_dir', side_effect=AssertionError('预读命中不应发起网络请求')) as fetch:
                    item = w.find_node(w.tree, target)
                    QTest.mouseClick(w.tree.viewport(), Qt.LeftButton, pos=w.tree.visualItemRect(item).center())
                    w.gallery.grab()
                    entry = w.gallery.item(0).data(ROLE)
                    self.assertEqual((entry.name, entry.bytes, entry.rev), ('样图.psd', 5, 1))
                    self.assertFalse(requests)
                    w.goto('测试目录/2')
                    w.gallery.grab()
                    self.wait(lambda: requests)
                    self.assertEqual(set(requests), {'测试目录/2/样图.psd'})
                    fetch.assert_not_called()
                # Even with a slow server, the next visit must paint the saved listing first.
                self.wait(lambda: w.snapshot_path(target).exists())
                w.pages.pop(('depot', target))
                with patch.object(w.jobs, 'start') as queued:
                    w.goto(target)
                    self.assertEqual(w.gallery.item(0).data(ROLE), entry)
                    self.assertIn('快照', w.feedback.text())
                    queued.assert_called_once()
                    w.gallery.setCurrentRow(0)
                    page = w.page
                    queued.call_args.args[1](True, ([], [entry]))
                    self.assertEqual(w.page, page)
                    self.assertEqual(w.selected(), [entry])
            finally:
                w.close()
                for jobs in (w.jobs, w.disk, w.thumbs):
                    jobs.pool.waitForDone()

    def test_folder_cards_and_remote_double_click(self):
        from PIL import Image
        from changes import Request, collect_uploads, execute, plan
        from widgets import ROLE
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            src = base / '画册'
            (src / '子目录').mkdir(parents=True)
            (src / '子目录' / 'extra.txt').write_bytes(b'extra')
            (src / 'note.txt').write_bytes(b'hello')
            Image.new('RGB', (56, 40), 'pink').save(src / 'sample.png')
            root = base / 'root.txt'
            root.write_bytes(b'root')
            execute(p, plan(p, collect_uploads('', [src, root])), 'seed')
            rel = '画册/sample.png'
            execute(p, plan(p, [Request('local', rel)]), '')
            self.assertFalse(p.path(rel).exists())
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            def double_click(item):
                pos = w.gallery.visualItemRect(item).center()
                QTest.mouseClick(w.gallery.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
                QTest.mouseDClick(w.gallery.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.grab()
                self.wait(lambda: w.gallery.pictures.get('画册'))
                self.assertEqual(w.gallery.count(), 2)
                self.assertTrue(w.gallery.item(0).data(ROLE).is_folder)
                self.assertEqual(w.gallery.item(1).data(ROLE).name, 'root.txt')
                self.assertEqual(w.gallery.folder_counts['画册'], 3)
                self.assertFalse(p.path(rel).exists())
                w.tabs['local'].click()
                self.wait(lambda: w.ready and not w.loading)
                w.grab()
                self.wait(lambda: '画册' in w.gallery.folder_counts)
                self.assertEqual(w.gallery.folder_counts['画册'], 2)
                self.assertEqual(w.gallery.count(), 2)
                w.tabs['depot'].click()
                self.wait(lambda: w.ready and not w.loading)
                double_click(w.gallery.item(0))
                self.wait(lambda: w.ready and w.folder == '画册' and not w.loading)
                def picture():
                    return next(w.gallery.item(i) for i in range(w.gallery.count()) if w.gallery.item(i).data(ROLE).rel == rel)
                with patch('main.os.startfile') as start, patch.object(Review, 'exec', return_value=0) as review:
                    double_click(picture())
                    self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    report.assert_not_called()
                    start.assert_called_once_with(str(p.path(rel)), 'open', show_cmd=3)
                    self.assertEqual(p.path(rel).read_bytes(), (src / 'sample.png').read_bytes())
                    with patch('main.execute') as transfer:
                        w.open_item(picture())
                        self.wait(lambda: not w.checking)
                        self.assertEqual(start.call_count, 2)
                        transfer.assert_not_called()
                    review.assert_not_called()
            finally:
                w.close()
                for jobs in (w.jobs, w.disk, w.transfer_jobs, w.thumbs):
                    jobs.pool.waitForDone()

    def test_upload_defaults_to_depot_selection_and_can_retarget(self):
        from changes import collect_uploads, execute, plan
        from dialogs import DepotPicker
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            seed = base / 'seed.txt'
            seed.write_bytes(b'seed')
            execute(p, plan(p, collect_uploads('画册/选中', [seed]) + collect_uploads('新目标', [seed])), 'seed')
            folder = base / '来源'
            (folder / '分组').mkdir(parents=True)
            (folder / '分组' / '图.txt').write_bytes(b'new')
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            seen = []
            def choose(d):
                seen.append(d.path.text())
                d.path.setText(p.cfg.depot + '/新目标/')
                d.accept()
                return d.result()
            def accept(d):
                seen.append(d.upload_root)
                seen.append(d.destination.text().splitlines()[0])
                seen.append(d.steps[0].entry.rel)
                d.choice = popo.Notice(popo.Contact('123', '群'), body=p.cfg.depot + '/' + d.steps[0].entry.rel)
                d.choose_target()
                seen.append(d.choice.body)
                seen.append(d.destination.text().splitlines()[0])
                d.accept()
                return d.result()
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.goto('画册/选中')
                self.wait(lambda: w.ready and not w.loading)
                w.switch_mode('local', '')
                self.wait(lambda: w.ready and not w.loading)
                self.assertEqual(w.upload_target(), '画册/选中')
                w.set_source(folder)
                self.wait(lambda: w.ready and not w.loading)
                w.gallery.setCurrentRow(0)
                with patch.object(Review, 'exec', accept), patch.object(DepotPicker, 'exec', choose), patch('popo.cli') as cli:
                    w.upload_local()
                    self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    cli.assert_not_called()
                report.assert_not_called()
                self.assertEqual(seen, ['画册/选中', 'Depot　//depot/测试/画册/选中', '画册/选中/分组/图.txt',
                                        '//depot/测试/画册/选中', '//depot/测试/新目标/分组/图.txt', 'Depot　//depot/测试/新目标'])
                self.assertEqual(p.path('新目标/分组/图.txt').read_bytes(), b'new')
                self.assertFalse(p.path('画册/选中/分组/图.txt').exists())
                self.assertFalse(p.path('分组/图.txt').exists())
            finally:
                w.close()
                for jobs in (w.jobs, w.disk, w.transfer_jobs, w.thumbs):
                    jobs.pool.waitForDone()

    def test_local_double_click_uses_windows_or_falls_back(self):
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import Mock
        from perforce import Entry
        for mode, source, name, local, external in [
                ('local', None, 'test.PSD', (10, 1), True), ('local', None, '图.psb', (12, 1), True),
                ('local', None, '图.png', (10, 1), True), ('local', None, 'readme.txt', (10, 1), False),
                ('depot', None, '图.psd', (12, 1), False), ('depot', Path('D:/素材'), '图.psd', (12, 1), True),
                ('depot', None, '图.psd', None, False)]:
            window = SimpleNamespace(mode=mode, source=source, detail=Mock(), status=Mock(),
                                     file_path=Mock(return_value=Path('D:/素材') / name))
            item = Mock()
            item.data.return_value = Entry(name, local)
            with patch('main.os.startfile') as start:
                main.Window.open_item(window, item)
                if external:
                    start.assert_called_once_with(str(Path('D:/素材') / name), 'open', show_cmd=3)
                    window.detail.assert_not_called()
                else:
                    start.assert_not_called()
                    window.detail.assert_called_once_with(item)
        window.mode = 'local'
        item.data.return_value = Entry('图.psd', (12, 1))
        with patch('main.os.startfile', side_effect=OSError('missing viewer')):
            main.Window.open_item(window, item)
            window.detail.assert_called_with(item, fullscreen=True)

    def test_space_and_double_click_are_distinct(self):
        from pathlib import Path
        with patch.object(main.Window, 'connect'):
            w = main.Window(main.Profile('', 'tester', '', '', '//depot', 'D:/test'))
            w.clear_view('')
            w.blank.hide()
            w.show()
            try:
                w.source = Path('D:/素材')
                w.enabled(True)
                w.gallery.populate([main.Entry('样图.psd', (10, 1))])
                w.gallery.setCurrentRow(0)
                w.activateWindow()
                w.gallery.setFocus()
                self.app.processEvents()
                item = w.gallery.item(0)
                with patch.object(w, 'detail') as detail, patch('main.os.startfile') as start:
                    QTest.keyClick(w.gallery, Qt.Key_Space)
                    detail.assert_called_once_with(item)
                    start.assert_not_called()
                    pos = w.gallery.visualItemRect(item).center()
                    QTest.mouseClick(w.gallery.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
                    QTest.mouseDClick(w.gallery.viewport(), Qt.LeftButton, Qt.NoModifier, pos)
                    start.assert_called_once_with(str(w.source / '样图.psd'), 'open', show_cmd=3)
                    self.assertEqual(detail.call_count, 1)
            finally:
                w.close()

    def test_zoom_reflows_cards_and_retains_selection(self):
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QWheelEvent
        from perforce import Entry
        with patch.object(main.Window, 'connect'):
            w = main.Window(main.Profile('', 'tester', '', '', '//depot', 'D:/test'))
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.app.processEvents()
                w.enabled(True)
                g = w.gallery
                g.populate([Entry(f'文件{i}.txt', (1024, 1)) for i in range(70)])
                self.app.processEvents()
                g.setCurrentRow(5)
                initial = g.gridSize().width()
                w.smaller.click()
                self.assertLess(g.gridSize().width(), initial)
                wheel = QWheelEvent(QPointF(15, 20), QPointF(), QPoint(), QPoint(0, 120),
                                    Qt.NoButton, Qt.ControlModifier, Qt.ScrollUpdate, False)
                self.app.sendEvent(g.viewport(), wheel)
                self.assertEqual(g.gridSize().width(), initial)
                w.zoom.setValue(w.zoom.minimum())
                self.app.processEvents()
                self.assertLessEqual(g.gridSize().width(), initial * .6)
                self.assertEqual(g.visualItemRect(g.item(5)).top(), g.visualItemRect(g.item(0)).top())
                self.assertEqual([e.rel for e in w.selected()], ['文件5.txt'])
                w.view(False)
                self.assertTrue(w.zoom.isHidden())
                self.assertEqual(g.gridSize().height(), 60)
                w.view(True)
                self.assertEqual(w.zoom.value(), w.zoom.minimum())
                w.zoom.setValue(w.zoom.maximum())
                self.assertGreater(g.gridSize().width(), initial)
            finally:
                w.close()

    def test_breadcrumb_native_format_and_confirm_outside(self):
        from PySide6.QtGui import QTextDocument
        with patch.object(main.Window, 'connect'):
            w = main.Window(main.Profile('', 'tester', '', '', '//depot', 'D:/test'))
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.app.processEvents()
                bar = w.crumbs
                seen = []
                bar.navigate.connect(seen.append)
                for path in [r'D:\测试  图\中文 & 文件夹', '//depot/示例/【示例】文件', 'D:\\']:
                    bar.set_path(path)
                    doc = QTextDocument()
                    doc.setHtml(bar.links.text())
                    self.assertEqual(doc.toPlainText(), path)
                bar.set_path('D:\\' + '很长的中间目录\\' * 15 + '最终目录')
                doc.setHtml(bar.links.text())
                self.assertTrue(doc.toPlainText().startswith('D:\\…\\'))
                self.assertTrue(doc.toPlainText().endswith('最终目录'))
                for index, widget in enumerate((w.title, w.search, w.gallery.viewport(), w.edit_btn)):
                    path = f'//depot/新地址{index}'
                    w.edit_btn.click()
                    bar.edit.setText(path)
                    QTest.mouseClick(bar.edit, Qt.LeftButton)
                    self.assertIs(bar.currentWidget(), bar.edit)
                    QTest.mouseClick(widget, Qt.LeftButton)
                    self.assertIs(bar.currentWidget(), bar.links)
                    self.assertEqual(seen[-1], path)
                    self.assertEqual(len(seen), index+1)
                bar.start_edit()
                bar.edit.setText('取消')
                QTest.keyClick(bar.edit, Qt.Key_Escape)
                QTest.mouseClick(w.title, Qt.LeftButton)
                self.assertEqual(len(seen), 4)
            finally:
                w.close()

    def test_parallel_sync_and_upload(self):
        from threading import Event
        from changes import Request, execute, plan
        from widgets import ROLE
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report:
            source, other = base / 'a.bin', base / 'other.bin'
            source.write_bytes(b'a' * 4096)
            other.write_bytes(b'b' * 4096)
            execute(p, plan(p, [Request('put', source.name, source)]), 'seed')
            execute(p, plan(p, [Request('local', source.name)]))
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            release = Event()
            try:
                self.wait(lambda: w.ready and not w.loading)
                run = w.p.run
                def pause_sync(*args, **kw):
                    if args[0] == 'sync' and kw.get('io_progress'):
                        kw['io_progress'](2048)
                        if not release.wait(90):
                            raise RuntimeError('sync test timed out')
                    return run(*args, **kw)
                def confirm(d):
                    d.accept()
                    return d.result()
                with patch.object(Review, 'exec', confirm), patch.object(w.p, 'run', side_effect=pause_sync):
                    w.gallery.item(0).setSelected(True)
                    self.assertEqual(w.gallery.item(0).data(ROLE).name, source.name)
                    w.sync.click()
                    self.wait(lambda: w.transfers and w.progress.value() == 50)
                    self.assertTrue(w.progress.isVisible())
                    self.assertTrue(w.upload.isEnabled())
                    self.assertEqual(w.username.text(), 'tester')
                    self.assertGreater(w.tip.x(), w.task_panel.x() + w.task_panel.width())
                    self.assertFalse(w.close())
                    w.sync_selection()
                    report.assert_called_once()
                    self.assertIn('重复', report.call_args.args[1])
                    report.reset_mock()
                    w.upload_sources([other])
                    self.wait(lambda: not w.checking and w.batch_done == 4096 and not w.loading)
                    self.assertEqual(w.progress.value(), 75)
                    self.assertFalse(p.path(source.name).exists())
                    self.assertEqual(p.path(other.name).read_bytes(), other.read_bytes())
                    self.assertTrue(w.conflicting({p.path('A.BIN')}))
                    self.assertFalse(w.conflicting({p.path('b.bin')}))
                    release.set()
                    self.wait(lambda: not w.transfers and not w.loading)
                self.assertFalse(w.progress.isVisible())
                self.assertEqual(p.path(source.name).read_bytes(), source.read_bytes())
                self.assertIn('同步完成', w.feedback.text())
                report.assert_not_called()
            finally:
                release.set()
                w.transfer_jobs.pool.waitForDone()
                self.app.processEvents()
                w.close()
                for jobs in (w.large, w.disk, w.jobs, w.thumbs):
                    jobs.pool.waitForDone()

    def test_address_keeps_edit_when_switching_to_explorer(self):
        from widgets import AddressBar
        bar = AddressBar()
        bar.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        bar.show()
        try:
            bar.set_path('//depot/目录')
            bar.start_edit()
            bar.edit.setText('//depot/预备')
            bar.edit.editingFinished.emit()  # Alt-Tab to copy a path must not dismiss the editor.
            self.assertEqual(bar.currentWidget(), bar.edit)
            self.assertEqual(bar.edit.text(), '//depot/预备')
            QTest.keyClick(bar.edit, Qt.Key.Key_Escape)
            self.assertEqual(bar.currentWidget(), bar.links)
        finally:
            bar.close()

    def test_context_link_only_and_reopen_without_replay(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tests.test_issues import sample
        ticket = sample()
        e = main.Entry('已提交.psd', (13, 14), 1, 1, 13)
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch.object(main.Window, 'connect'), \
             patch('main.error') as report, patch('dialogs.error') as warn, patch('popo.cli') as cli, \
             patch('issues.Write.apply') as apply, patch('issues.load', return_value=ticket) as load:
            cfg = main.Profile('p4:1666', 'tester', 'sandbox', 'cp936', '//depot/测试', 'D:/work/测试')
            w = main.Window(cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.app.processEvents()
                w.p = main.P4(cfg)
                w.p.client_root = Path('D:/')
                w.p.connected = True
                w.enabled(True)
                w.gallery.request.disconnect()
                w.gallery.populate([e])
                w.gallery.setCurrentRow(0)
                self.app.processEvents()
                seen = []
                class Menu(main.QMenu):
                    def exec(menu, *_):
                        next(a for a in menu.actions() if a.text() == '关联易协作…').trigger()
                def link(d):
                    seen.append((d.windowTitle(), hasattr(d, 'grid'), d.confirm.isEnabled()))
                    d.link.setText(ticket.link)
                    d.load_issue()
                    seen.append(d.confirm.text())
                    d.accept()
                    seen.append(d.requests)
                    return d.result()
                with patch('main.QMenu', Menu), patch.object(Rename, 'exec', link), \
                     patch.object(w.p, 'stat_files', return_value={e.rel: e}), patch('main.execute') as execute:
                    w.file_menu(w.gallery.visualItemRect(w.gallery.item(0)).center())
                    execute.assert_not_called()
                self.assertEqual(seen, [('关联易协作 · 轻传', False, False), '保存本机关联', []])
                self.assertEqual(w.history.read(cfg, e.rel)[0]['issue_state'], '仅本机关联')
                w.history = main.History(Path(tmp))
                d = Rename(w, [main.Entry(e.rel, rev=1)], associate=True)
                self.assertEqual(d.link.text(), ticket.link)
                self.assertIsNone(d.ticket)
                self.assertFalse(d.confirm.isEnabled() or d.picture.isChecked() or d.write_path.isChecked())
                self.assertIn('#42  设计/新稿', d.history.details.toPlainText())
                d.history.section.setCurrentIndex(d.history.section.findData('fields'))
                self.assertIn('状态：新建', d.history.details.toPlainText())
                self.assertEqual(Rename(w, [e]).windowTitle(), '批量改名 · 轻传')
                load.assert_called_once_with(ticket.link)
                apply.assert_not_called()
                cli.assert_not_called()
                report.assert_not_called()
                warn.assert_not_called()
            finally:
                w.close()

    def test_upload_folder_and_ticket_confirm_after_submit(self):
        from dialogs import IssueFields, IssueReview, QInputDialog
        from tests.test_issues import sample
        from pathlib import Path
        ticket = sample()
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as report, patch('dialogs.error') as warn:
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            src = base / '图.psd'
            src.write_bytes(b'sandbox image')
            seen = []
            def fields(d):
                for key in ['status_id', 'cf_31', 'cf_11']:
                    i = d.keys.index(key)
                    d.names.item(i).setCheckState(Qt.Checked)
                    d.grid.cellWidget(i, 2).setCurrentIndex(2 if key == 'status_id' else 1)
                d.names.item(d.keys.index('cf_11')).setCheckState(Qt.Unchecked)
                d.filter('重要度')
                d.accept()
                seen.append(d.changes)
                return d.result()
            def link(d):
                d.bind_ticket(ticket)
                d.use_title.setChecked(True)
                d.picture.setChecked(True)
                d.write_path.setChecked(True)
                d.choose_fields()
                d.accept()
                return d.result()
            def review(d):
                d.edit_issue()
                with patch.object(QInputDialog, 'getText', return_value=('示例文件夹',True)):
                    d.choose_wrapper()
                seen.append(d.upload_root)
                seen.append(d.steps[0].entry.rel)
                d.accept()
                return d.result()
            try:
                self.wait(lambda: w.ready and not w.loading)
                with patch.object(Review,'exec',review), patch.object(Rename,'exec',link), patch.object(IssueFields,'exec',fields), \
                     patch.object(IssueReview,'exec',return_value=1), patch.object(ticket,'update') as save, patch('popo.cli') as cli:
                    with patch('main.execute', side_effect=main.UserError('failed submit')):
                        w.upload_sources([src])
                        self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    save.assert_not_called()
                    self.assertFalse(w.history.read(p.cfg, '示例文件夹/设计_新稿.psd'))
                    report.assert_called_once()
                    report.reset_mock()
                    seen.clear()
                    w.upload_sources([src])
                    self.wait(lambda: not w.checking and not w.transfers and not w.loading)
                    cli.assert_not_called()
                    name = '示例文件夹/设计_新稿.psd'
                    record, = w.history.read(p.cfg, name)
                    self.assertEqual((record['link'], record['source']), (ticket.link, str(src)))
                    self.assertEqual((record['issue_state'], record['pictures']), ('已确认', ['设计_新稿.png']))
                    self.assertTrue(record['change'])
                    self.assertIn(['状态', '新建', '完成'], record['fields'])
                    self.assertEqual(w.history.source_target(p.cfg, src, main.stamp(src)), name)
                    self.assertEqual(seen, [{'status_id':6,'cf_31':'0.75'},'示例文件夹',name])
                    self.assertIn('示例文件夹',w.dirs)
                    self.assertIsNotNone(w.find_node(w.trees[False,'depot'],'示例文件夹'))
                    self.assertIsNotNone(w.find_node(w.trees[False,'local'],'示例文件夹'))
                    self.assertFalse(w.refresh_icon.timer.isActive())
                    self.assertEqual(src.read_bytes(), (p.root / name).read_bytes())
                    save.assert_called_once_with({'status_id':6,'cf_31':'0.75','cf_22':p.cfg.depot+'/'+name},[Path(p.root / name)])
                    report.assert_not_called()
                    warn.assert_not_called()
                batch = Rename(w, [main.Entry('a.psd'), main.Entry('b.psb')])
                batch.issue_name.setText('作品')
                batch.use_title.setChecked(True)
                batch.accept()
                self.assertEqual(batch.destinations, ['作品_01.psd', '作品_02.psb'])
            finally:
                w.close()
                for jobs in (w.large, w.transfer_jobs, w.disk, w.jobs, w.thumbs):
                    jobs.pool.waitForDone()

    def test_first_run_cancel_import_and_saved_startup(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import dialogs
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch('perforce.APP_DIR', Path(tmp)), \
             patch('main.SETTINGS', Path(tmp)/'settings.json'), patch('perforce.SETTINGS', Path(tmp)/'settings.json'), \
             patch('perforce.Path.home', return_value=Path(tmp)), patch.object(main.Window, 'connect') as connect, \
             patch.object(dialogs.Settings, 'check_popo'), patch.object(dialogs.Settings, 'exec', return_value=0) as setup:
            w = main.Window()
            self.app.processEvents()
            setup.assert_called_once()
            connect.assert_not_called()
            self.assertFalse(main.SETTINGS.exists())
            d = w.findChild(dialogs.Settings)
            self.assertIn('首次设置', d.windowTitle())
            self.assertEqual(d.charset.currentText(), 'utf8')
            self.assertFalse(d.user.text())
            self.assertFalse(d.port.text())
            self.assertFalse(d.root.text())
            with patch.object(main.Profile, 'detect', return_value=main.Profile('srv', 'me', 'work', 'cp936', '', '')):
                d.detect()
            self.assertEqual(d.client.text(), 'work')
            self.assertEqual(d.charset.currentText(), 'cp936')
            new = dialogs.NewWorkspace(d, w.cfg)
            self.assertFalse(new.depot.text())
            self.assertIn('请输入 Depot 目录', new.mapping.text())
            new.depot.setText('//depot/示例')
            self.assertIn('depot', new.mapping.text())
            with patch.object(main.P4, 'create_workspace') as create:
                new.reject()
                create.assert_not_called()
            w.cfg.save()
            w.close()
            next_window = main.Window()
            self.app.processEvents()
            setup.assert_called_once()
            connect.assert_called_once()
            next_window.close()

    def test_cache_settings_limit_clear_and_startup(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from types import SimpleNamespace
        from dialogs import CacheDialog, Settings, QMessageBox
        import cache_store
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)/'app'), \
                patch.object(main.Window, 'connect'), patch.object(Settings, 'check_popo'):
            cfg = main.Profile('server', 'tester', 'test', 'utf8', '//depot', tmp)
            w = self.w = main.Window(cfg)
            self.addCleanup(w.close)
            w.cache.temp = Path(tmp)/'temp'
            owner = Settings(w, cfg)
            w.history.save_draft(cfg, 'a.psd', '标题', '备注', account='me', source=True)
            ticket = SimpleNamespace(link='test', number=123, title='美术')
            w.history.begin(cfg, ['a.psd'], SimpleNamespace(ticket=ticket, pictures=[], updates=[], field_rows=lambda _: []))
            w.contacts.use('me')
            w.contacts.save(popo.Contact('123', '设计群'), '常用')
            folder = main.APP_DIR / 'thumbs'
            folder.mkdir()
            thumb = folder / ('a'*64+'.jpg')
            thumb.write_bytes(b'x' * (2 * cache_store.MB))
            dead = w.cache.temp / 'p4light-revision-99999999-abcdefgh'
            dead.mkdir(parents=True)
            (dead/'test.psd').write_bytes(b'x')
            w.start_cache_maintenance()
            w.disk.pool.waitForDone()
            self.assertFalse(dead.exists())
            with patch.object(CacheDialog, 'exec', return_value=0) as show:
                owner.cache_button.click()
                show.assert_called_once()
            d = CacheDialog(owner)
            self.wait(d.apply.isEnabled)
            self.assertIn('2.0 MB', d.total.text())
            d.limit.setText('1')
            d.apply.click()
            self.assertFalse(thumb.exists())
            self.assertEqual(w.cache_limit, 1)
            thumb.write_bytes(b'x' * (2 * cache_store.MB))
            cache_store.changed.set()
            w.trim_cache()
            w.disk.pool.waitForDone()
            self.assertFalse(thumb.exists())
            thumb.write_bytes(b'abc')
            d.refresh.click()
            self.wait(d.clear.isEnabled)
            with patch.object(QMessageBox, 'question', side_effect=[QMessageBox.No, QMessageBox.Yes]):
                d.clear.click()
                self.assertTrue(thumb.exists())
                d.clear.click()
                self.assertFalse(thumb.exists())
            self.assertIn('已释放 3 B', d.status.text())
            d.reject()
            w.close()
            other = main.Window(cfg)
            self.assertEqual(other.cache_limit, 1)
            self.assertEqual(other.history.draft(cfg, 'a.psd'), ('标题', '备注'))
            self.assertEqual(other.history.read(cfg, 'a.psd')[0]['number'], 123)
            self.assertEqual(other.history.inserts(cfg, 'a.psd', 'me'), (True, False))
            other.contacts.use('me')
            self.assertEqual(other.contacts.match('设计')[0].id, '123')
            other.close()

    def test_login_dialog_mask_clear_and_enter(self):
        from dialogs import P4Login, QLineEdit
        from PySide6.QtWidgets import QWidget
        cfg = main.Profile('example:1666', 'tester', '', 'cp936', '', '')
        parent = QWidget()
        parent.setAttribute(Qt.WA_DontShowOnScreen)
        with patch.object(main.P4, 'login', autospec=True) as login, patch('dialogs.error') as report, patch('popo.login') as auth:
            d = P4Login(parent, cfg)
            d.setAttribute(Qt.WA_DontShowOnScreen)
            d.show()
            self.app.processEvents()
            self.assertEqual(d.user.text(), 'tester')
            self.assertEqual(d.password.echoMode(), QLineEdit.Password)
            d.user.setText('tester2')
            d.password.setText('sample #1!')
            self.assertNotIn('sample', d.password.displayText())
            login.side_effect = main.UserError('test error')
            d.accept()
            report.assert_called_once()
            self.assertEqual(d.password.text(), '')
            self.assertTrue(d.isVisible())
            login.side_effect = None
            login.reset_mock()
            d.password.setText('sample #2!')
            QTest.keyClick(d.password, Qt.Key_Return)
            login.assert_called_once()
            self.assertEqual(login.call_args.args[0].cfg.user, 'tester2')
            self.assertEqual(login.call_args.args[1], 'sample #2!')
            self.assertTrue(d.result())
            self.assertEqual(d.password.text(), '')
            self.assertNotIn('sample', repr(d.cfg))
            cancelled = P4Login(parent, cfg)
            cancelled.password.setText('test')
            cancelled.reject()
            self.assertEqual(cancelled.password.text(), '')
            login.assert_called_once()
            auth.assert_not_called()
            parent.close()

    def test_checkout_context_menu_helper_and_visible_authors(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from dialogs import Checkout, HelperSend
        from widgets import ROLE
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch.object(main.Window, 'connect'), \
             patch('main.error') as report, patch('dialogs.error') as warn, patch('popo.cli') as cli:
            cfg = main.Profile('example:1666', 'tester', 'sandbox', 'cp936', '//depot/测试', tmp)
            w = self.w = main.Window(cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.app.processEvents()
                w.p = main.P4(cfg)
                w.p.client_root = Path(tmp)
                w.p.connected = True
                w.gallery.request.disconnect()
                entries = [main.Entry('a.psd', rev=1), main.Entry('b.psb', rev=3), main.Entry('未提交.txt', (7, 123))]
                with patch.object(w.p, 'revisions', return_value={'a.psd': {'user0': 'userA'}, 'b.psb': {'user0': 'userB'}}) as revisions:
                    w.display(([], entries))
                    w.gallery.grab()
                    revisions.assert_not_called()
                    w.view(False)
                    w.gallery.grab()
                    self.wait(lambda: w.gallery.authors.get('b.psb') == 'userB')
                    revisions.assert_called_once_with({'a.psd': 1, 'b.psb': 3})
                    self.assertNotIn('未提交.txt', w.gallery.authors)
                    w.gallery.grab()
                    QTest.qWait(50)
                    self.assertEqual(revisions.call_count, 1)
                from widgets import Cards
                with patch('popo.uploader_contact', return_value=popo.Contact('userA@corp.example.invalid', '甲')) as match, \
                     patch('popo.open_chat') as chat, patch('popo.foreground_chat') as focus, \
                     patch.object(w, 'review') as download:
                    for width in (1200, 930):
                        w.resize(width, 720)
                        self.app.processEvents()
                        rect = w.gallery.visualItemRect(w.gallery.item(0)).adjusted(7, 1, -7, -1)
                        hit = Cards.author_column(Cards.list_meta(rect)).center()
                        QTest.mouseClick(w.gallery.viewport(), Qt.LeftButton, pos=hit)
                        match.assert_called_with('userA')
                        self.assertFalse(w.gallery.author_at(hit - main.QPoint(110, 0)))
                        QTest.mouseDClick(w.gallery.viewport(), Qt.LeftButton, pos=hit)
                    self.assertEqual(chat.call_count, 2)
                    self.wait(lambda: focus.call_count >= 2)
                    self.assertEqual(focus.call_count, 2)
                    download.assert_not_called()
                from dataclasses import replace
                w.gallery.item(0).setData(ROLE, replace(entries[0], locked=True))
                w.gallery.setCurrentRow(0)
                self.assertTrue(w.sync.isEnabled())
                self.assertFalse(any(b.isEnabled() for b in (w.swap, w.trash, w.rename)))
                w.gallery.item(0).setData(ROLE, entries[0])
                w.gallery.setCurrentRow(0)
                w.gallery.item(1).setSelected(True)
                pos = w.gallery.visualItemRect(w.gallery.item(0)).center()
                calls = []
                class Menu(main.QMenu):
                    def exec(menu, *_):
                        next(a for a in menu.actions() if a.text() == action).trigger()
                def inspect(d):
                    calls.append([d.grid.item(0, col).text() for col in range(5)])
                    calls.append(d.summary.text())
                    d.files.setCurrentIndex(1)
                    calls.append((d.files.currentData(), d.grid.rowCount()))
                    return 0
                latest = {'time0': '1700111000', 'user0': 'uploader', 'rev0': 1, 'change0': '100'}
                row = ('editor', '已锁定', 'edit', 'other-workspace', '101')
                action = '查证…'
                with patch('main.QMenu', Menu), patch.object(w.p, 'checkout', side_effect=[(latest, [row]), (latest, [])]), \
                     patch.object(Checkout, 'exec', inspect):
                    w.file_menu(pos)
                self.assertEqual(calls[0], list(row))
                self.assertIn('uploader', calls[1])
                self.assertEqual(calls[2], ('b.psb', 0))
                action = '发送到 POPO 文件管理助手…'
                with patch('main.QMenu', Menu), patch.object(HelperSend, 'exec', return_value=0) as ask, \
                     patch('popo.auth_status', return_value='tester'), patch('popo.send_helper_files') as send, \
                     patch('dialogs.QMessageBox.information'):
                    w.file_menu(pos)
                    ask.assert_called_once()
                    send.assert_not_called()
                    ask.return_value = 1
                    w.file_menu(pos)
                    send.assert_called_once()
                    self.assertEqual(send.call_args.args[:4], ('tester', [(entries[0], 1), (entries[1], 3)], w.p, True))
                    self.assertEqual(w.gallery.item(0).data(ROLE), entries[0])
                    w.mode = 'local'
                    for e in entries[:2]:
                        (Path(tmp)/e.rel).write_bytes(b'example')
                    w.file_menu(pos)
                    self.assertIsNone(send.call_args.args[2])
                    self.assertEqual([path.name for path, _ in send.call_args.args[1]], ['a.psd', 'b.psb'])
                report.assert_not_called()
                warn.assert_not_called()
                cli.assert_not_called()
            finally:
                w.close()
                w.jobs.pool.waitForDone()

    def test_remote_multidrag_to_tree_confirm_cancel_copy_move(self):
        from changes import Request, plan, execute, collect_uploads
        from PySide6.QtCore import QPointF, QMimeData
        from PySide6.QtGui import QDropEvent
        from tests.test_issues import sample
        from issues import Write
        with sandbox() as (p, base), patch('main.APP_DIR', base/'state'), patch('main.error') as report, patch('dialogs.error') as warn:
            src = base/'素材'
            src.mkdir()
            names = ['设计稿.txt', '校对#2.txt']
            for name in names:
                (src/name).write_bytes(b'new')
            seed = base/'seed.txt'
            seed.write_bytes(b'initial')
            requests = collect_uploads('', [src]) + [Request('put', folder+'/seed.txt', seed) for folder in ('副本', '终稿')]
            execute(p, plan(p, requests), 'initial')
            rels = ['素材/'+n for n in names]
            execute(p, plan(p, [Request('local', rels[0])]))
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            try:
                self.wait(lambda: w.ready and not w.loading)
                w.goto('素材')
                self.wait(lambda: w.ready and len(w.entries) == 2 and not w.loading)
                w.history.begin(p.cfg, rels, Write(sample(), {}, []))
                def drag(view, paths):
                    self.assertEqual(paths, [])
                    self.assertSetEqual({e.rel for e in view.depot_drag}, set(rels))
                    node = w.find_node(w.tree, folder)
                    pos = QPointF(w.tree.visualItemRect(node).center())
                    class Event(QDropEvent):
                        def source(self):
                            return view
                    mime = QMimeData()
                    mime.setData('application/x-p4light-depot-files', b'1')
                    event = Event(pos, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
                    w.tree.dragEnterEvent(event)
                    self.assertTrue(event.isAccepted())
                    event.ignore()
                    w.tree.dropEvent(event)
                    self.assertTrue(event.isAccepted())
                def confirm(d):
                    checks.append((d.both.isChecked(), d.grid.rowCount()))
                    if choice == 'cancel':
                        return 0
                    if choice == 'copy':
                        d.both.setChecked(False)
                        checks.append(d.confirm.text())
                    d.accept()
                    return d.result()
                for folder, choice in [('副本', 'cancel'), ('副本', 'copy'), ('终稿', 'move')]:
                    w.gallery.selectAll()
                    checks = []
                    with patch('widgets.drag_files', drag), patch.object(Review, 'exec', confirm), patch('main.popo.cli') as cli:
                        w.gallery.startDrag(Qt.CopyAction)
                        self.wait(lambda: not w.loading)
                        cli.assert_not_called()
                    self.assertIsNone(w.gallery.depot_drag)
                    report.assert_not_called()
                    warn.assert_not_called()
                    self.assertEqual(checks[0], (True, 2))
                    for name in names:
                        target = folder + '/' + name
                        self.assertEqual(p.path(target).exists(), choice != 'cancel')
                        self.assertEqual(bool(p.stat_files([p.spec(target)])), choice == 'move')
                        if choice != 'cancel':
                            self.assertEqual(p.path(target).read_bytes(), b'new')
                    if choice == 'copy':
                        self.assertEqual(checks[1], '仅复制到本地')
                        self.assertFalse(p.path(rels[0]).exists())
                        self.assertTrue(p.path(rels[1]).exists())
                        self.assertEqual(p.stat_files([p.spec(rels[0])])[rels[0]].have, 0)
                for rel in rels:
                    self.assertFalse(p.path(rel).exists())
                    self.assertFalse(w.history.read(p.cfg, rel))
                    self.assertEqual(w.history.read(p.cfg, rel.replace('素材/', '终稿/'))[0]['number'], 42)
                self.assertFalse(w.entries)
            finally:
                w.close()
                for jobs in (w.jobs, w.disk, w.transfer_jobs, w.thumbs):
                    jobs.pool.waitForDone()

    def test_comparison_linked_zoom_pan_and_overlay(self):
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PIL import Image
        from PySide6.QtCore import QPoint, QPointF
        from PySide6.QtGui import QWheelEvent
        from perforce import Revision
        from revisions import FileHistory, Comparison
        def jpeg(width, color):
            buf = BytesIO()
            Image.new('RGB', (width, width//2), color).save(buf, 'JPEG')
            return buf.getvalue()
        images = [jpeg(1600, 'red'), jpeg(3200, 'green')]
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch.object(main.Window, 'connect'), \
                patch('popo.cli', side_effect=AssertionError('no network')), patch('revisions.view') as large:
            cfg = main.Profile('server', 'tester', 'client', 'utf8', '//depot', tmp)
            w = main.Window(cfg)
            w.p = main.P4(cfg)
            self.addCleanup(w.close)
            vs = [Revision(main.Entry('设计.psd', rev=i), str(i), 'tester', 'edit', '') for i in (2, 1)]
            h = FileHistory(w, vs[0].entry, vs)
            d = Comparison(h, [vs[1].entry, vs[0].entry], images, 'tester')
            d.setAttribute(Qt.WA_DontShowOnScreen)
            d.show()
            self.app.processEvents()
            c = d.canvas
            def coord(i, pos):
                r = c.image_rect(i)
                return QPointF((pos.x()-r.x())/r.width(), (pos.y()-r.y())/r.height())
            def wheel(pos, steps):
                event = QWheelEvent(pos, pos, QPoint(), QPoint(0, 120*steps), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
                self.app.sendEvent(c, event)
            def drag(i):
                start = c.panel(i).center().toPoint()
                end = start + QPoint(32, 18)
                QTest.mousePress(c, Qt.LeftButton, pos=start)
                QTest.mouseMove(c, end)
                QTest.mouseRelease(c, Qt.LeftButton, pos=end)
            self.assertFalse(c.overlay)
            self.assertTrue(d.split.isChecked())
            self.assertEqual(c.panel(0).width(), c.panel(1).width())
            for i in (0, 1):
                anchor = c.panel(i).center() + QPointF(38, -19)
                point = coord(i, anchor)
                width = c.image_rect(0).width()
                wheel(anchor, 1)
                self.assertLess((coord(i, anchor)-point).manhattanLength(), 1e-6)
                self.assertAlmostEqual(c.image_rect(0).width(), width*1.2)
                self.assertAlmostEqual(c.image_rect(0).width(), c.image_rect(1).width())
                before = c.image_rect(1-i).topLeft()
                drag(i)
                self.assertLess((c.image_rect(1-i).topLeft()-before-QPointF(32,18)).manhattanLength(), 1e-6)
            d.overlay.click()
            self.assertTrue(c.overlay and d.versions[1].isChecked())
            self.assertEqual(c.panel(1).width(), c.width())
            wheel(c.panel(1).center(), 2)
            drag(1)
            self.assertEqual(c.current, 1)
            state = c.center, c.zoom
            self.assertGreater(c.zoom, 2)
            def color():
                img = c.grab().toImage()
                return img.pixelColor(img.rect().center())
            self.assertGreater(color().green(), 100)
            QTest.mouseClick(c, Qt.LeftButton, pos=c.rect().center())
            self.assertTrue(d.versions[0].isChecked())
            self.assertGreater(color().red(), 240)
            QTest.keyClick(c, Qt.Key_Space)
            self.assertEqual(c.current, 1)
            d.versions[0].click()
            self.assertEqual(c.current, 0)
            d.extra.setFocus()
            QTest.keyClick(d.extra, Qt.Key_Space)
            self.assertEqual(d.extra.toPlainText(), ' ')
            self.assertEqual(c.current, 0)
            d.split.click()
            self.assertEqual((c.center, c.zoom), state)
            QTest.mouseDClick(c, Qt.LeftButton, pos=c.panel(0).center().toPoint())
            self.assertEqual((c.center, c.zoom), (QPointF(.5,.5), 1))
            wheel(c.panel(1).center(), 1)
            d.fit.click()
            self.assertEqual(c.zoom, 1)
            from PySide6.QtCore import QTimer
            d.wipe.click()
            self.assertEqual(c.image_rect(0), c.image_rect(1))
            self.assertTrue(d.wipe.isChecked())
            def move_divider():
                start = QPoint(c.divider_x, c.height()//2)
                end = start + QPoint(60, 0)
                QTest.mousePress(c, Qt.LeftButton, pos=start)
                QTest.mouseMove(c, end)
                QTest.mouseRelease(c, Qt.LeftButton, pos=end)
            def right_of_center():
                img = c.grab().toImage()
                return img.pixelColor(img.rect().center() + QPoint(round(30*img.devicePixelRatio()), 0))
            self.assertGreater(right_of_center().green(), 100)
            generation = c.generation
            move_divider()
            self.assertGreater(right_of_center().red(), 240)
            self.assertEqual(c.generation, generation)  # moving the boundary does not re-decode
            self.assertEqual(c.center, QPointF(.5, .5))
            divider = c.divider
            snapshots = []
            def fullscreen():
                dialog = c.window()
                try:
                    snapshots.append((dialog.isFullScreen(), c.isVisible(), d.exit_full.isVisible(), c.divider))
                    wheel(c.panel(0).center(), 2)
                    drag(0)
                    snapshots.append((c.zoom, c.center, c.image_rect(0) == c.image_rect(1)))
                    d.split.click()
                    snapshots.append(c.panel(0).width() < c.width()/2)
                    d.overlay.click()
                    d.versions[0].click()
                    QTest.keyClick(c, Qt.Key_Space)
                    snapshots.append(c.current)
                    d.wipe.click()
                    move_divider()
                finally:
                    QTest.keyClick(c, Qt.Key_Escape)
            QTimer.singleShot(10, fullscreen)
            d.large_buttons[0].click()
            self.app.processEvents()
            self.assertEqual(snapshots[0], (True, True, True, divider))
            self.assertEqual(snapshots[1], (c.zoom, c.center, True))
            self.assertEqual(snapshots[2:], [True, 1])
            self.assertGreater(c.zoom, 1)
            self.assertNotEqual(c.center, QPointF(.5, .5))
            self.assertGreater(c.divider, divider)
            self.assertTrue(c.window() is d and c.isVisible() and d.wipe.isChecked())
            d.versions[0].click()
            QTimer.singleShot(10, d.exit_full.click)
            d.large_buttons[1].click()
            self.assertTrue(c.window() is d and d.isVisible() and d.versions[1].isChecked())
            self.assertEqual(d.extra.toPlainText(), ' ')
            self.assertEqual(d.images, images)
            large.assert_not_called()
            d.reject()
            w.large.pool.waitForDone()

    def test_comparison_native_clip_ignores_stale_pan(self):
        from io import BytesIO
        from unittest.mock import Mock
        from PIL import Image
        from PySide6.QtCore import QPointF
        from revisions import ComparisonCanvas
        def jpeg(w, h):
            buf = BytesIO()
            image = Image.new('RGB', (w,h), 'red')
            image.paste('blue', (w//2,0,w,h))
            image.save(buf, 'JPEG')
            return buf.getvalue()
        jobs = Mock()
        canvas = ComparisonCanvas([jpeg(4800,2400),jpeg(2400,3600)], jobs)
        canvas.resize(820, 192)
        canvas.zoom = 24
        canvas.center = QPointF(.25,.5)
        canvas.sharpen()
        work, done = jobs.start.call_args.args
        stale = work()
        self.assertEqual(set(stale), {0,1})
        for i, (rect, image) in stale.items():
            self.assertLess(image.width(), 500)
            self.assertGreater(image.pixelColor(image.rect().center()).red(), 240)
            self.assertTrue(rect.contains(canvas.panel(i)))
        canvas.center = QPointF(.75,.5)
        canvas.invalidate()
        done(True, stale)
        self.assertFalse(canvas.detail)
        canvas.sharpen()
        work, done = jobs.start.call_args.args
        done(True, work())
        for rect, image in canvas.detail.values():
            self.assertGreater(image.pixelColor(image.rect().center()).blue(), 240)
        canvas.close()

    def test_comparison_editor_recipient_and_draft(self):
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PIL import Image
        from perforce import Revision
        from revisions import FileHistory, Comparison
        from widgets import Working
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch.object(main.Window, 'connect'):
            profile = main.Profile('localhost:1666', 'tester', 'test', 'cp936', '//depot', tmp)
            w = main.Window(profile)
            w.p = main.P4(profile)
            self.addCleanup(w.close)
            vs = [Revision(main.Entry('新图.psb', rev=i), str(i), 'tester', 'edit', '修改') for i in (3, 2, 1)]
            h = FileHistory(w, vs[0].entry, vs, change='2')
            self.assertEqual((h.grid.currentRow(), h.newer.currentData().rev), (2, 2))
            h.grid.selectRow(1)
            self.assertFalse(h.compare.isEnabled())
            h.newer.setCurrentIndex(0)
            self.assertTrue(h.compare.isEnabled())
            entries = [vs[1].entry, vs[0].entry]
            buf = BytesIO()
            Image.new('RGB', (1600, 900), 'red').save(buf, 'JPEG')
            images = [buf.getvalue()] * 2
            self.w = w
            team = popo.Contact('12', '测试群')
            user = popo.Contact('abc@corp.example.invalid', '测试员', avatar='https://test.invalid/?key=SECRET')
            with patch('popo.auth_status', return_value='tester'), patch('popo.search', return_value=[user]), \
                    patch('popo.group_page', return_value=([team], False)), patch('popo.send_comparison') as send, \
                    patch('revisions.QMessageBox.information'), patch('popo.cli', side_effect=AssertionError('no network')):
                editor = Comparison(h, entries, images, 'tester')
                editor.title.setText('设计定稿')
                editor.extra.setPlainText('请查收')
                self.wait(lambda: h.history.draft(profile, entries[0].rel) == ('设计定稿', '请查收'))
                self.assertFalse(editor.confirm.isEnabled())
                editor.query.setText('测试')
                self.wait(lambda: editor.results.count() == 2)
                for i in range(2):
                    editor.results.item(i).setCheckState(Qt.Checked)
                editor.query.clear()
                self.assertEqual(editor.recipients.count(), 2)
                self.assertIn('已自动保存', editor.state.text())
                self.assertNotIn(b'SECRET', h.history.path.read_bytes())
                editor.extra.setPlainText('补充')
                editor.reject()
                other = Comparison(h, entries, images, 'other')
                self.assertFalse(other.confirm.isEnabled())
                other.extra.setPlainText('新说明')
                other.reject()
                offline = Comparison(h, entries, images, '')
                offline.title.setText('新标题')
                offline.reject()
                editor = Comparison(h, [vs[2].entry, vs[0].entry], images, 'tester')
                self.assertEqual((editor.title.text(), editor.extra.toPlainText()), ('新标题', '新说明'))
                self.assertEqual(list(editor.chosen), [user.id, team.id])
                editor.recipients.setCurrentRow(0)
                editor.remove.click()
                self.assertEqual(list(editor.chosen), [team.id])
                editor.reject()
                editor = Comparison(h, entries, images, 'tester')
                self.assertEqual(list(editor.chosen), [team.id])
                editor.recipients.setCurrentRow(0)
                editor.remove.click()
                self.assertFalse(editor.confirm.isEnabled())
                self.assertEqual(h.history.receivers(profile, entries[0].rel, 'tester'), ())
                editor.contacts.save(team, '')
                editor.contacts.save(user, '')
                editor.query.refresh()
                for i in range(2):
                    editor.results.item(i).setCheckState(Qt.Checked)
                send.assert_not_called()
                editor.confirm.click()
                self.assertEqual(send.call_args.args[:5], ('tester', (user, team), '新标题', images, '新说明'))
            bar = Working(w, (0, 4, '开始'))
            bar.set_status((1.5, 4, '上传中'))
            self.assertEqual((bar.bar.value(), bar.bar.maximum()), (375, 1000))

    def test_comparison_inline_picker_bindings(self):
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PIL import Image
        from perforce import Revision
        from revisions import FileHistory, Comparison
        from PySide6.QtGui import QTextCursor
        from PySide6.QtWidgets import QMessageBox
        from widgets import ROLE
        team = popo.Contact('123','设计群')
        artist = popo.Contact('abc@corp.example.invalid','小明','小明','美术组')
        with TemporaryDirectory() as tmp, patch('main.APP_DIR',Path(tmp)), patch.object(main.Window,'connect'), \
                patch('popo.auth_status',return_value='tester'), patch('popo.team_members',return_value=([artist],False)), \
                patch('popo.cli',side_effect=AssertionError('no network')), patch('popo.send_comparison') as send:
            profile = main.Profile('localhost:1666','tester','test','cp936','//depot',tmp)
            self.w = w = main.Window(profile)
            w.p = main.P4(profile)
            self.addCleanup(w.close)
            vs = [Revision(main.Entry('稿.psd',rev=i),str(i),'tester','edit','修改') for i in (2,1)]
            h = FileHistory(w, vs[0].entry, vs)
            buf = BytesIO()
            Image.new('RGB',(50,40),'red').save(buf,'JPEG')
            def edit():
                d = Comparison(h,[vs[1].entry,vs[0].entry],[buf.getvalue()]*2,'tester')
                d.show()
                d.extra.setFocus()
                QTest.qWait(35)
                return d
            d = edit()
            d.results.add_contact(team,False).setCheckState(Qt.Checked)
            e = d.extra
            e.insertPlainText('🎨 @小')
            self.wait(lambda:e.popup.isVisible() and e.popup.item(0).data(ROLE)==(team,artist))
            QTest.keyClick(e,Qt.Key_Return)
            self.assertEqual(e.toPlainText(),'🎨 @小明 ')
            self.assertEqual(e.refs,(popo.Mention(3,'123',artist),))
            e.insertPlainText('@所有人')
            self.assertTrue(e.popup.isVisible())
            QTest.mouseClick(e.popup.viewport(),Qt.LeftButton,pos=e.popup.visualItemRect(e.popup.item(0)).center())
            self.assertEqual(e.refs[-1],popo.Mention(7,'123',None))
            self.assertFalse(e.unbound())
            e.moveCursor(QTextCursor.Start)
            e.insertPlainText('请看 ')
            self.assertEqual(e.refs[0].start,6)
            d.reject()
            self.assertFalse(w.history.mentions(profile,'稿.psd','other'))
            d = edit()
            self.assertEqual(d.extra.refs,e.refs)
            self.assertEqual(len(d.extra.extraSelections()),2)
            with patch('popo.search',return_value=[artist]),patch.object(d,'confirm_inserts',return_value=False) as check:
                d.accept()
                self.assertEqual(check.call_args.args[1], {'123':(artist,)})
            cursor = d.extra.textCursor()
            cursor.setPosition(8)
            d.extra.setTextCursor(cursor)
            QTest.keyClick(d.extra, Qt.Key_Backspace)
            self.assertEqual(len(d.extra.refs),1)
            self.assertTrue(d.extra.unbound())
            with patch('revisions.QMessageBox.question',return_value=QMessageBox.No) as warning:
                d.accept()
                warning.assert_called_once()
            d.recipients.setCurrentRow(0)
            d.remove.click()
            self.assertFalse(d.extra.refs)
            d.reject()
            send.assert_not_called()

    def test_comparison_extra_menu_cards_follow_version_and_cancel(self):
        from io import BytesIO
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from PIL import Image
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QMenu, QPushButton
        from perforce import Revision
        from revisions import FileHistory, Comparison
        from issue_history import History
        actions = {}
        class Menu(QMenu):
            def exec(self, pos):
                self.ensurePolished()
                self.resize(self.sizeHint())
                self.fits = self.rect().contains(self.actionGeometry(self.actions()[-1]))
                actions.update((a.text(), a) for a in self.actions() if not a.isSeparator())
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch.object(main.Window, 'connect'), \
                patch('popo.cli', side_effect=AssertionError('no network')), patch('revisions.QMenu', Menu), \
                patch('revisions.QMessageBox.information') as info, patch('popo.send_comparison') as send:
            cfg = main.Profile('server', 'tester', 'client', 'utf8', '//depot/测试', tmp)
            w = self.w = main.Window(cfg)
            self.addCleanup(w.close)
            w.p = main.P4(cfg)
            rel = '文件夹/角色 #1.psd'
            vs = [Revision(main.Entry(rel, rev=i), str(i), 'tester', 'edit', '修改') for i in (3, 2, 1)]
            h = FileHistory(w, vs[0].entry, vs)
            buf = BytesIO()
            Image.new('RGB', (80, 60)).save(buf, 'JPEG')
            def editor(index, account='me'):
                return Comparison(h, (vs[2].entry, vs[index].entry), [buf.getvalue()]*2, account)
            d = editor(0)
            d.extra_menu(QPoint())
            self.assertEqual(list(actions), ['复制','粘贴','填充文件名','填充单号','填充 Depot 地址','填充源文件','填充发送给'])
            self.assertFalse(actions['复制'].isEnabled())
            self.assertTrue(actions['复制'].parent().fits)
            actions['填充单号'].trigger()
            info.assert_called_once()
            actions['填充文件名'].trigger()
            d.extra.insertPlainText(' / ')
            with patch.object(h.history, 'read', return_value=[{}, {'number':42}, {'number':123}]):
                actions['填充单号'].trigger()
            d.extra.insertPlainText('\n')
            actions['填充 Depot 地址'].trigger()
            self.assertEqual(d.extra.toPlainText(), '角色 #1.psd / 42\n//depot/测试/' + rel)
            actions['填充源文件'].trigger()
            actions['填充发送给'].trigger()
            self.assertIn('#3', d.file_card[1].toolTip())
            d.extra_menu(QPoint())
            for title in ('填充源文件', '填充发送给'):
                self.assertTrue(actions[title].isEnabled() and actions[title].isChecked())
                actions[title].trigger()
                self.assertFalse(actions[title].isChecked())
                actions[title].trigger()
            self.assertTrue(d.source and d.routing)
            group = popo.Contact('123', '设计群')
            user = popo.Contact('abc@corp.example.invalid', '小明')
            d.results.add_contact(group, False).setCheckState(Qt.Checked)
            self.assertTrue(d.confirm.isEnabled())
            d.results.add_contact(user, False).setCheckState(Qt.Checked)
            self.assertTrue(d.confirm.isEnabled())
            self.assertIn('已同步设计群', d.send_card[1].toolTip())
            d.reject()
            self.assertEqual(History(Path(tmp)).inserts(cfg, rel, 'other'), (False, False))
            h.history = History(Path(tmp))
            d = editor(1)
            self.assertTrue(d.source and d.routing)
            self.assertIn('#2', d.file_card[1].toolTip())
            paths = []
            def export(entry, directory, report):
                self.assertEqual(entry.rev, 2)
                path = directory / entry.name
                path.write_bytes(b'pinned #2')
                paths.append(path)
                return path
            def check(*args, **kwargs):
                self.assertEqual(kwargs['attachment'].read_bytes(), b'pinned #2')
                self.assertEqual(kwargs['mentions'], {'123': (user,)})
            send.side_effect = check
            with patch('popo.comparison_mentions',return_value={'123':(user,)}), \
                    patch.object(d, 'confirm_inserts', side_effect=[False,True]), patch.object(h.p, 'export_revision', side_effect=export):
                d.accept()
                self.assertFalse(paths)
                send.assert_not_called()
                d.accept()
                send.assert_called_once()
                self.assertFalse(paths[0].exists())
            d = editor(0)
            for card, _ in (d.file_card, d.send_card):
                card.findChild(QPushButton).click()
            self.assertEqual(h.history.inserts(cfg, rel, 'me'), (False,False))
            d.reject()

            d = editor(0)
            d.toggle_routing()
            d.recipients.setCurrentRow(0)
            d.remove.click()
            d.reject()
            d = editor(0)
            self.assertEqual(list(d.chosen), [user.id])
            self.assertTrue(d.routing and d.confirm.isEnabled())
            self.assertNotIn('已同步', d.send_card[1].text())
            send.reset_mock()
            send.side_effect = None
            with patch('popo.comparison_mentions') as verify:
                d.confirm.click()
                verify.assert_not_called()
                send.assert_called_once()
                self.assertEqual(send.call_args.args[1], (user,))
                self.assertIsNone(send.call_args.kwargs['mentions'])
            offline = editor(0, '')
            offline.extra_menu(QPoint())
            for title in ('填充源文件', '填充发送给'):
                self.assertTrue(actions[title].isEnabled())
                actions[title].trigger()
            self.assertTrue(offline.source and offline.routing)
            self.assertFalse(offline.confirm.isEnabled())
            offline.reject()
            self.assertEqual(h.history.inserts(cfg, rel, 'me'), (False, True))

    def test_replacement_refresh_does_not_wait_for_metadata(self):
        from threading import Event
        from PIL import Image
        from revisions import pictures
        with sandbox() as (p, base), patch('main.APP_DIR', base / 'state'), patch('main.error') as error:
            src = base / '画.png'
            Image.new('RGB', (1440, 720), 'red').save(src)
            req = main.Request('put', src.name, src)
            main.execute(p, main.plan(p, [req]), '初版')
            w = self.w = main.Window(p.cfg)
            w.setAttribute(Qt.WA_DontShowOnScreen)
            w.show()
            gate = Event()
            def delayed(*args, **kwargs):
                gate.wait(60)
                return []
            try:
                self.wait(lambda: w.ready and not w.loading)
                Image.new('RGB', (1480, 920), 'blue').save(src)
                with patch.object(w, 'save_details', side_effect=delayed):
                    w.start_transfer(main.plan(p, [req]), {src, p.path(src.name)}, '二版', None)
                    self.wait(lambda: w.receipt.isVisible() and '已刷新' in w.refresh_note.text())
                    self.assertTrue(w.transfers)
                    self.assertEqual(w.entries[0].rev, 2)
                    self.assertTrue(w.compare_button.isVisible())
                    self.assertEqual(w.replacement, (src.name, '2'))
                    gate.set()
                    self.wait(lambda: not w.transfers)
                versions = p.file_history(src.name)
                images = pictures(p, [r.entry for r in reversed(versions)], lambda _: None)
                from io import BytesIO
                self.assertEqual([Image.open(BytesIO(data)).size for data in images], [(1440, 720), (1480, 920)])
                self.assertEqual(p.path(src.name).read_bytes(), src.read_bytes())
                error.assert_not_called()
            finally:
                gate.set()
                w.close()
                for jobs in (w.jobs, w.disk, w.transfer_jobs, w.thumbs):
                    jobs.pool.waitForDone()

    def test_search_deduplicates_filters_and_ignores_late_results(self):
        from unittest.mock import Mock
        from PySide6.QtWidgets import QDialog
        from contacts import ContactSearch
        owner = QDialog()
        member = popo.Contact('abc@corp.example.invalid', '同名')
        group = popo.Contact('123', '同名')
        book = Mock(account='me')
        book.match.return_value = [member]
        query = ContactSearch(owner, book, book.jobs)
        seen = []
        query.found.connect(lambda people, status: seen.append(people))
        query.setText('旧')
        query.lookup()
        stale_work, stale = book.jobs.start.call_args.args
        query.setText('同名')
        self.assertEqual(seen[-1], [member])
        query.lookup()
        book.jobs.start.call_args.args[1](True, ([member,group],True,''))
        self.assertEqual(seen[-1], [member, group])
        with patch('popo.search_contacts') as remote:
            stale_work()
            remote.assert_not_called()
        stale(True, ([member],False,''))
        self.assertEqual(seen[-1], [member, group])
        query.more.click()
        book.account = 'other'
        book.jobs.start.call_args.args[1](True, ([popo.Contact('234','其他')],False,''))
        self.assertEqual(seen[-1], [member, group])
        owner.reject()

    def test_settings_favorites_separated_by_account_and_mention(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from contacts import ContactBook
        from dialogs import Settings, FavoriteContacts, RecipientPicker
        from widgets import ROLE
        team = popo.Contact('123', '示例群聊')
        member = popo.Contact('tester@corp.example.invalid', '昵称', '同名', '设计部门', avatar='https://avatar.example.invalid/image?p=SECRET')
        with TemporaryDirectory() as tmp, patch('main.APP_DIR', Path(tmp)), patch.object(main.Window, 'connect'), \
                patch('popo.auth_status',return_value='owner'), patch('popo.search',return_value=[member]), \
                patch('popo.cli', side_effect=AssertionError('No messages or real lookups')), patch('contacts.avatar_image',return_value=None):
            w = self.w = main.Window(main.Profile('srv','tester','sandbox','utf8','//depot',tmp))
            book = w.contacts
            try:
                settings = Settings(w,w.cfg)
                self.wait(lambda:settings.favorites.isEnabled())
                d = FavoriteContacts(settings)
                with patch('popo.group_page', return_value=([team], False)) as groups:
                    d.query.setText('同')
                    d.query.setText('同名')
                    self.wait(lambda: d.results.count() == 2)
                    groups.assert_called_once_with('同名', 0)
                d.results.setCurrentRow(0)
                d.toggle.click()
                self.assertEqual(book.match('设计'), [member])
                with patch('dialogs.QInputDialog.getText',return_value=('主美',True)):
                    d.edit.click()
                self.assertEqual(book.match('主美')[0].id,member.id)
                book.save(team, '外宣')
                self.assertNotIn(b'SECRET', book.path.read_bytes())
                other = ContactBook(Path(tmp))
                other.use('other account')
                self.assertEqual(other.match(''),[])
                other.use('owner')
                self.assertEqual(other.match('外宣')[0].id,team.id)
                self.assertEqual(other.match('主美')[0].display,'同名')
                other.save(team,None)
                self.assertEqual(other.match('外宣'),[])
                editor = NoticePicker(w,['//depot/a.txt'],published_path=Path(tmp)/'a.txt')
                with patch('popo.team_members',return_value=([],False)),patch('dialogs.error') as failed:
                    picker = RecipientPicker(editor)
                    self.assertIn('我的常用', picker.group_note.text())
                    picker.groups.setCurrentRow(0)
                    self.wait(lambda: picker.roster is not None)
                    picker.common_users.click()
                    picker.people.item(0).setCheckState(Qt.Checked)
                    failed.assert_called_once()
                    self.assertEqual(picker.recipients(), ())
                    self.assertEqual(picker.people.item(0).checkState(),Qt.Unchecked)
                with patch('popo.team_members',return_value=([member],False)):
                    picker.people.item(0).setCheckState(Qt.Checked)
                    self.assertEqual([c.id for c,_ in picker.recipients()], [team.id])
                    self.assertEqual(picker.recipients()[0][1][0].id,member.id)
                    picker.groups.item(1).setCheckState(Qt.Checked)
                    self.assertEqual(picker.people.count(),0)
                    self.assertEqual(picker.recipients()[1][1],())
                    self.assertEqual(picker.recipients()[1][0].id,member.id)
                    self.assertEqual(picker.groups.item(1).data(ROLE).position,'主美')
                d.reject()
                picker.reject()
            finally:
                w.close()
                for jobs in (w.jobs,book.jobs):
                    jobs.pool.waitForDone()

    def test_avatar_cache_exact_lookup_and_fallback(self):
        from contacts import ContactBook, avatar_image
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from io import BytesIO
        from PIL import Image
        with patch.object(popo, 'AVATAR_HOSTS', {'avatar.example.invalid'}), patch('contacts.build_opener') as opener:
            for url in ('https://other.test/pic', 'http://avatar.example.invalid/x','https://avatar.example.invalid@other.test/x'):
                self.assertIsNone(avatar_image(url))
            opener.assert_not_called()
        data = BytesIO()
        Image.new('RGB',(40,40),'red').save(data,'PNG')
        with TemporaryDirectory() as tmp, patch('contacts.avatar_image',return_value=data.getvalue()) as fetch:
            b = ContactBook(Path(tmp))
            self.w = unittest.mock.Mock()
            b.use('myself')
            base = popo.Contact('tester@corp.example.invalid','同名')
            match = popo.Contact(base.id,'别名','同名','美术中心',avatar='exact')
            other = popo.Contact('second@corp.example.invalid','同名',avatar='wrong')
            with patch('popo.search',return_value=[other, match]) as search:
                self.assertIsNone(b.visible(base)[2])
                self.wait(lambda: b.visible(base)[2] is not None)
                self.assertEqual(b.visible(base)[:2],(match,'部门：美术中心'))
                search.assert_called_once_with('tester',False)
                fetch.assert_called_once_with('exact')
                b.use('different')
                self.assertFalse(b.images or b.profiles)
