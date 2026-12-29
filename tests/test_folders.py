import unittest
from unittest.mock import patch

from changes import (collect_uploads, copy_local, execute, execute_folder,
                     execute_transfer, folder_requests, plan, prepare_transfer)
from perforce import UserError, read_snapshot, write_snapshot
from tests.sandbox import sandbox


class FolderTests(unittest.TestCase):
    def test_local_copy_empty_and_changed_delete(self):
        with sandbox() as (p, base):
            src = base / '源'
            (src / '空').mkdir(parents=True)
            (src / '图.psd').write_bytes(b'psd')
            with patch.object(p, 'run', side_effect=AssertionError('local drop must not call P4')):
                self.assertEqual(copy_local(p, '本地', [src]), 1)
                self.assertTrue(p.path('本地/源/空').is_dir())
                self.assertEqual(p.read_dir('本地/源', 'local')[1][0].name, '图.psd')
                with self.assertRaisesRegex(UserError, '已存在'):
                    copy_local(p, '本地', [src])
                with self.assertRaisesRegex(UserError, '自身'):
                    copy_local(p, '本地/源/空', [p.path('本地/源')])
            rel = '本地/源/空'
            manifest, steps = folder_requests(p, rel, 'local')
            self.assertFalse(steps)
            p.path(rel + '/新文件').write_text('new')
            with self.assertRaisesRegex(UserError, '变化'):
                execute_folder(p, rel, 'local', manifest, steps)
            self.assertEqual(p.path(rel + '/新文件').read_text(), 'new')
            p.path(rel + '/新文件').unlink()
            execute_folder(p, rel, 'local', manifest, steps)
            self.assertFalse(p.path(rel).exists())
            self.assertTrue((src / '空').exists())
            self.assertFalse(p.read_dir('', 'depot')[1])
            with self.assertRaisesRegex(UserError, '根目录'):
                folder_requests(p, '', 'local')

    def test_depot_folder_move_remove_and_snapshot(self):
        with sandbox() as (p, base):
            src = base / '源'
            (src / '子目录').mkdir(parents=True)
            (src / '子目录' / '图.psd').write_bytes(b'psd')
            (src / '说明.txt').write_bytes(b'line\r\n')
            execute(p, plan(p, collect_uploads('', [src])), 'prepare')
            result = p.read_dir('源', 'depot')
            cache = base / 'cache' / 'example.json'
            write_snapshot(cache, p, '源', result)
            self.assertEqual(read_snapshot(cache, p, '源'), result)
            self.assertIsNone(read_snapshot(cache, p, 'other'))
            with self.assertRaisesRegex(UserError, '子目录'):
                folder_requests(p, '源', 'move', '源/子目录')
            manifest, steps = folder_requests(p, '源', 'move', '归档')
            self.assertTrue(execute_folder(p, '源', 'move', manifest, steps, 'move'))
            self.assertEqual(p.read_dir('', 'depot')[0], ['归档'])
            rel = '归档/源/子目录/图.psd'
            self.assertEqual(p.path(rel).read_bytes(), b'psd')
            manifest, steps = folder_requests(p, '归档/源/子目录', 'local')
            execute_folder(p, '归档/源/子目录', 'local', manifest, steps)
            self.assertFalse(p.path('归档/源/子目录').exists())
            self.assertTrue(p.stat_files([p.spec(rel)])[rel].rev)
            manifest, steps = folder_requests(p, '归档', 'remote')
            self.assertEqual(len(steps), 2)
            self.assertTrue(execute_folder(p, '归档', 'remote', manifest, steps, 'delete'))
            self.assertFalse(p.read_dir('', 'depot')[0])
            self.assertTrue(p.path('归档/源/说明.txt').exists())

    def test_linked_rename_and_cut_with_private_files(self):
        with sandbox() as (p, base):
            src = base / '原始'
            (src / '子').mkdir(parents=True)
            (src / '子/图.psd').write_bytes(b'art')
            execute(p, plan(p, collect_uploads('', [src])), 'init')
            p.path('原始/空/二').mkdir(parents=True)
            private = p.path('原始/私稿.txt')
            private.write_bytes(b'private')
            op = prepare_transfer(p, '原始', '新名', 'local', 'local', True)
            self.assertEqual((len(op.remote), len(op.local)), (1, 1))
            private.write_bytes(b'changed')
            with self.assertRaisesRegex(UserError, '变化'):
                execute_transfer(p, op, 'stale')
            op = prepare_transfer(p, '原始', '新名', 'local', 'local', True)
            cl, warning = execute_transfer(p, op, 'rename')
            self.assertTrue(cl)
            self.assertFalse(warning)
            self.assertFalse(p.path('原始').exists())
            self.assertEqual(p.read_dir('', 'depot')[0], ['新名'])
            op = prepare_transfer(p, '新名', '归档/新名', 'depot', 'depot', True)
            self.assertTrue(execute_transfer(p, op, 'move')[0])
            self.assertFalse(p.path('新名').exists())
            self.assertEqual(p.path('归档/新名/私稿.txt').read_bytes(), b'changed')
            self.assertTrue(p.path('归档/新名/空/二').is_dir())
            self.assertEqual(p.path('归档/新名/子/图.psd').read_bytes(), b'art')
            self.assertEqual([e.rel for e in p.stat_files([p.spec('归档') + '/...']).values() if e.rev],
                             ['归档/新名/子/图.psd'])

    def test_copy_uses_selected_side_and_never_overwrites(self):
        with sandbox() as (p, base):
            p.path('草稿/子').mkdir(parents=True)
            file = p.path('草稿/子/图.psd')
            file.write_bytes(b'original')
            op = prepare_transfer(p, '草稿', '上传/草稿', 'local', 'depot')
            self.assertTrue(execute_transfer(p, op, 'upload')[0])
            self.assertTrue(file.exists())
            rel = '上传/草稿/子/图.psd'
            p.run('edit', p.spec(rel))
            p.path(rel).write_bytes(b'edited')
            for mode in ('local', 'depot'):
                dest = mode + '/草稿'
                op = prepare_transfer(p, '上传/草稿', dest, 'depot', mode)
                self.assertEqual(bool(execute_transfer(p, op, 'copy')[0]), mode == 'depot')
                self.assertEqual(p.path(dest + '/子/图.psd').read_bytes(), b'original')
                self.assertEqual(p.path(rel).read_bytes(), b'edited')
                with self.assertRaisesRegex(UserError, '已存在'):
                    execute_transfer(p, op, 'again')
            with self.assertRaisesRegex(UserError, '待处理'):
                prepare_transfer(p, '上传/草稿', '改名', 'depot', 'depot', True)
            with self.assertRaisesRegex(UserError, '子目录'):
                prepare_transfer(p, '草稿', '草稿/子/草稿', 'local', 'local')
            with self.assertRaisesRegex(UserError, '同一侧'):
                prepare_transfer(p, '草稿', '目标/草稿', 'local', 'depot', True)
            with self.assertRaisesRegex(UserError, '根目录'):
                prepare_transfer(p, '', '目标', 'local', 'local', True)

    def test_repeat_rename_partial_sync_and_legacy_empty_tree(self):
        with sandbox() as (p, base):
            src = base / '原名'
            (src / '分支/深层').mkdir(parents=True)
            (src / '分支/深层/图.psd').write_bytes(b'art')
            execute(p, plan(p, collect_uploads('', [src])), 'init')
            manifest, steps = folder_requests(p, '原名', 'local')
            execute_folder(p, '原名', 'local', manifest, steps)
            def rename(old, new, mode='depot'):
                op = prepare_transfer(p, old, new, mode, mode, True)
                cl, warning = execute_transfer(p, op, 'rename')
                self.assertTrue(cl)
                self.assertFalse(warning)
                self.assertFalse(p.path(old).exists())
                self.assertEqual(p.path(new + '/分支/深层/图.psd').read_bytes(), b'art')
                self.assertEqual(p.read_dir('', 'depot')[0], [new])
            rename('原名', '临时')
            p.path('原名/分支/深层').mkdir(parents=True)  # V20 residue
            op = prepare_transfer(p, '临时', '原名', 'depot', 'depot', True)
            extra = p.path('原名/分支/本地草稿.txt')
            extra.write_bytes(b'private')
            with self.assertRaisesRegex(UserError, '已存在'):
                execute_transfer(p, op, 'blocked')
            self.assertEqual(extra.read_bytes(), b'private')
            extra.unlink()
            rename('临时', '原名')
            manifest, steps = folder_requests(p, '原名/分支', 'local')
            execute_folder(p, '原名/分支', 'local', manifest, steps)
            p.path('原名/本地草稿.txt').write_bytes(b'keep')
            rename('原名', '定稿', 'local')
            self.assertEqual(p.path('定稿/本地草稿.txt').read_bytes(), b'keep')
            rename('定稿', '原名', 'depot')

    def test_one_sided_folder_rename(self):
        with sandbox() as (p, base):
            src = base / '原名'
            (src / '子').mkdir(parents=True)
            (src / '子/图.psd').write_bytes(b'art')
            (src / '未下载.txt').write_bytes(b'data')
            execute(p, plan(p, collect_uploads('', [src])), 'init')
            p.run('sync', p.spec('原名/未下载.txt') + '#none')
            p.path('原名/私稿.txt').write_bytes(b'private')
            op = prepare_transfer(p, '原名', '仅远端', 'depot', 'depot', True, linked=False)
            cl, warning = execute_transfer(p, op, 'rename')
            self.assertTrue(cl)
            self.assertFalse(warning)
            self.assertFalse(p.path('仅远端').exists())
            self.assertEqual(p.path('原名/子/图.psd').read_bytes(), b'art')
            self.assertEqual(p.path('原名/私稿.txt').read_bytes(), b'private')
            self.assertFalse(p.path('原名/未下载.txt').exists())
            self.assertEqual(p.read_dir('', 'depot')[0], ['仅远端'])
            self.assertFalse(any(e.have for e in p.stat_files([p.spec('') + '/...']).values()))
            p.run('sync', p.spec('仅远端') + '/...')
            op = prepare_transfer(p, '仅远端', '仅本地', 'local', 'local', True, linked=False)
            self.assertEqual(execute_transfer(p, op, 'local'), (None, ''))
            self.assertEqual(p.read_dir('', 'depot')[0], ['仅远端'])
            self.assertFalse(p.path('仅远端').exists())
            self.assertEqual(p.path('仅本地/子/图.psd').read_bytes(), b'art')
            self.assertFalse(any(e.have for e in p.stat_files([p.spec('') + '/...']).values()))
