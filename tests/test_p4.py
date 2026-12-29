import unittest
from unittest.mock import patch

from changes import Request, collect_uploads, execute, plan, sync_folder
from perforce import UserError, join
from tests.sandbox import sandbox


class Integration(unittest.TestCase):
    def setUp(self):
        context = sandbox()
        self.p, self.base = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.files = self.base / '示例'
        self.files.mkdir()
        (self.files / 'a.psd').write_bytes(b'\x00mock\x01')
        (self.files / 'b #10@2x%.txt').write_bytes(b'line 1\r\n')

    def apply(self, *requests):
        return execute(self.p, plan(self.p, list(requests)), '轻传 集成测试')

    def test_standalone_cli_without_p4v_or_path(self):
        import os
        import shutil
        from perforce import P4, Profile

        cli = self.base / 'p4' / 'p4.exe'
        cli.parent.mkdir()
        shutil.copyfile(self.p.exe, cli)
        with (patch.dict(os.environ, {'PATH': ''}), patch('perforce.sys.frozen', True, create=True),
              patch('perforce.__file__', str(self.base/'perforce.py')),
              patch('perforce.Path.home', return_value=self.base),
              patch('perforce.shutil.which', side_effect=AssertionError('unexpected PATH lookup'))):
            self.assertFalse(Profile.detect().user)
            self.p = P4(self.p.cfg).connect()
            self.assertEqual(self.p.exe, str(cli.resolve()))
            self.apply(Request('put', '独立版.psd', self.files / 'a.psd'))
            self.apply(Request('local', '独立版.psd'))
            self.apply(Request('sync', '独立版.psd'))
            self.assertEqual(self.p.path('独立版.psd').read_bytes(), (self.files/'a.psd').read_bytes())
            cli.unlink()
            with self.assertRaisesRegex(UserError, '重新解压'):
                P4(self.p.cfg).connect()

    def test_setup_without_p4v_and_existing_workspaces(self):
        from dataclasses import replace
        from perforce import P4, Profile
        with patch('perforce.Path.home', return_value=self.base), patch('perforce.SETTINGS', self.base/'empty.json'):
            cfg = Profile.load()
            self.assertEqual(cfg, Profile('', '', '', 'utf8', '', ''))
            folder = self.base/'.p4qt'
            folder.mkdir()
            (folder/'ApplicationSettings.xml').write_text('<root><String varName="LastConnection">srv:1666,me,app</String></root>')
            self.assertEqual(Profile.load(), Profile('srv:1666', 'me', 'app', 'cp936', '', ''))
            self.assertEqual(Profile.detect().client, 'app')
        root = self.base.resolve()/'new-workspace'
        p = P4(replace(self.p.cfg, charset='utf8', client='tester_PC', local=''))
        self.assertEqual(p.workspaces(), ['sandbox'])
        with self.assertRaises(UserError):
            p.create_workspace(self.files.resolve())
        p.create_workspace(root)
        self.assertFalse(root.exists())
        self.assertIn('tester_PC', p.workspaces())
        with self.assertRaisesRegex(UserError, '名称已存在'):
            p.create_workspace(root.parent/'another')
        p.connect()
        self.assertEqual(p.root, root/'depot'/'测试')
        self.assertRaises(UserError, p.where, ['//depot/其他/...'])
        self.apply(Request('put', '美术图.psd', self.files/'a.psd'))
        execute(p, plan(p, [Request('sync', '美术图.psd')]))
        self.assertEqual(p.path('美术图.psd').read_bytes(), (self.files/'a.psd').read_bytes())

    def test_p4_login_hidden_stdin_only(self):
        import subprocess
        from dataclasses import replace
        from perforce import P4, HIDDEN

        p = P4(replace(self.p.cfg, client=''))
        with patch('perforce.subprocess.run') as run:
            run.return_value.returncode = 0
            p.login('local demo!')
            self.assertEqual(run.call_count, 2)
            first, status = run.call_args_list
            self.assertEqual(first.args[0], [p.exe, '-p', p.cfg.port, '-u', p.cfg.user, '-C', p.cfg.charset, 'login'])
            self.assertEqual(first.kwargs['input'], b'local demo!\n')
            self.assertEqual(status.args[0], [*first.args[0], '-s'])
            self.assertNotIn('input', status.kwargs)
            for call in (first, status):
                self.assertEqual(call.kwargs['creationflags'], HIDDEN)
                self.assertEqual(call.kwargs['stdout'], subprocess.DEVNULL)
                self.assertEqual(call.kwargs['stderr'], subprocess.DEVNULL)
            run.reset_mock()
            run.return_value.returncode = 1
            with self.assertRaisesRegex(UserError, '登录未确认'):
                p.login('invalid')
            run.assert_called_once()
            run.reset_mock()
            with self.assertRaises(UserError):
                P4(replace(p.cfg, port='rsh:invalid')).login('invalid')
            for value in ['', 'one\ntwo', 'bad\0data']:
                with self.assertRaises(UserError):
                    p.login(value)
            run.assert_not_called()

    def test_login_obtains_sandbox_ticket(self):
        import os
        import subprocess
        from perforce import HIDDEN
        p = self.p
        tickets = self.base / 'test-tickets'
        with patch.dict(os.environ, P4TICKETS=str(tickets), P4ENVIRO=str(self.base/'environment')):
            subprocess.run([p.exe, '-p', p.cfg.port, '-u', p.cfg.user, '-C', p.cfg.charset, 'passwd'],
                           input=b'Sandbox-Test_991!\nSandbox-Test_991!\n', capture_output=True, check=True,
                           timeout=15, creationflags=HIDDEN, cwd=self.base)
            p.login('Sandbox-Test_991!')
            self.assertTrue(tickets.exists())
            self.assertEqual(p.run('login', '-s')[0]['User'], p.cfg.user)

    def test_uploader_and_checked_out_across_clients(self):
        from dataclasses import replace
        from perforce import P4
        p = self.p
        a, b = 'a.psd', 'b #10@2x%.txt'
        cl = self.apply(Request('put', a, self.files/a), Request('put', b, self.files/b))
        with patch.object(p, 'run', wraps=p.run) as run:
            rows = p.revisions({a: 1, b: 1})
            self.assertEqual({k: row['user0'] for k, row in rows.items()}, {a: 'tester', b: 'tester'})
            run.assert_called_once()
        self.assertEqual(p.checkout(a)[1], [])
        p.run('edit', '-t', 'binary+l', p.spec(a))
        p.run('edit', p.spec(b))
        p.run('lock', p.spec(b))
        alt = P4(replace(p.cfg, client='observer', user='second', local=str(self.base/'other'/'测试')))
        alt.run('client', '-i', form={'Client': alt.cfg.client, 'Owner': alt.cfg.user, 'Root': self.base/'other',
                                       'View0': '//depot/... //observer/...'})
        alt.connect()
        latest, locked = alt.checkout(b)
        self.assertEqual((latest['user0'], latest['change0']), ('tester', cl))
        self.assertEqual(locked, [('tester', '已锁定', 'edit', 'sandbox', 'default')])
        self.assertEqual(alt.checkout(a)[1][0][1], '独占签出')
        state = alt.stat_files([alt.spec(b)])[b]
        self.assertTrue(state.locked)
        self.assertFalse(state.action)
        execute(alt, plan(alt, [Request('sync', b)]))
        self.assertEqual(alt.path(b).read_bytes(), p.path(b).read_bytes())
        for op in ('put', 'move', 'remote', 'local'):
            with self.assertRaisesRegex(UserError, '已锁定'):
                plan(alt, [Request(op, b, self.files/b, dest='target.txt')])
        self.assertEqual(plan(p, [Request('sync', b)], allow_current=True), [])
        p.run('unlock', p.spec(b))
        self.assertEqual(alt.checkout(b)[1][0][1], '未锁定')
        self.assertEqual(alt.checkout('没有提交.txt'), (None, []))

    def test_exclusive_image_is_downloadable_and_previewable(self):
        from dataclasses import replace
        from PIL import Image
        from perforce import P4
        import thumbnails
        rel = '锁定.png'
        image = self.files/rel
        Image.new('RGB', (64, 64)).save(image)
        self.apply(Request('put', rel, image))
        self.p.run('edit', '-t', 'binary+l', self.p.spec(rel))
        self.p.run('submit', '-d', 'exclusive', self.p.spec(rel))
        self.p.run('edit', self.p.spec(rel))
        other = P4(replace(self.p.cfg, user='reader', client='reader', local=''))
        other.create_workspace(self.base.resolve()/'reader')
        other.connect()
        state = other.stat_files([other.spec(rel)])[rel]
        self.assertTrue(state.locked)
        with patch('thumbnails.CACHE', self.base/'thumbs'):
            self.assertTrue(thumbnails.preview(other, state))
        execute(other, sync_folder(other, ''))
        self.assertEqual(other.path(rel).read_bytes(), image.read_bytes())
        self.assertRaisesRegex(UserError, '已锁定', plan, other, [Request('remote', rel)])

    def test_depot_helper_pinned_revision_no_workspace_write(self):
        import popo
        from perforce import Entry
        p = self.p
        rel = '测试 #2%.psd'
        self.apply(Request('put', rel, self.files/'a.psd'))
        original = p.stat_files([p.spec(rel)])[rel]
        self.apply(Request('local', rel))
        got = []
        with patch('popo.auth_status', return_value='tester'), patch('popo.send_attachment', side_effect=lambda path, progress: got.append((path, path.read_bytes()))), \
             patch('popo.send_helper_preview') as preview, patch('popo.cli') as cli:
            popo.send_helper_files('tester', [(original, original.rev)], p, True, lambda _: None)
            self.assertEqual(got[0][1], (self.files/'a.psd').read_bytes())
            self.assertEqual(got[0][0].name, rel)
            self.assertFalse(got[0][0].exists())
            self.assertFalse(p.path(rel).exists())
            self.assertEqual(p.stat_files([p.spec(rel)])[rel].have, 0)
            preview.assert_called_once_with(got[0][0], '轻传 · 文件预览', progress=unittest.mock.ANY)
            cli.assert_not_called()
            with self.assertRaises(UserError):
                p.export_revision(Entry('x', rev=1, filetype='symlink'), self.base)

    def test_move_or_copy_refuses_new_conflicts(self):
        from changes import copy_depot_locally
        p = self.p
        src = self.files/'a.psd'
        self.apply(Request('put', 'a.psd', src), Request('put', 'b.psd', src))
        requests = [Request('move', n, dest='目的地/'+n) for n in ['a.psd', 'b.psd']]
        steps = plan(p, requests)
        occupied = p.path('目的地/b.psd')
        occupied.parent.mkdir()
        occupied.write_bytes(b'keep')
        with self.assertRaisesRegex(UserError, '已存在'):
            copy_depot_locally(p, steps, lambda _: None)
        with self.assertRaisesRegex(UserError, '已存在'):
            execute(p, steps, 'move')
        self.assertFalse(p.path('目的地/a.psd').exists())
        self.assertEqual(occupied.read_bytes(), b'keep')
        self.assertTrue(p.path('a.psd').exists())
        self.assertFalse(p.run('opened', empty=True))

    def test_workflow(self):
        p = self.p
        self.assertFalse(p.root.exists())
        p.mkdir('', '指定')
        default = p.path('保留.txt')
        default.write_text('mine')
        p.run('add', str(default))
        change = self.apply(*collect_uploads('指定', [self.files]))
        self.assertTrue(change.isdigit())
        self.assertEqual([f['depotFile'] for f in p.run('opened')], [p.spec(default.name)])
        self.assertEqual(p.read_dir('指定')[0], ['指定/示例'])
        entries = p.read_dir('指定/示例')[1]
        self.assertEqual(len(entries), 2)
        a, b = [e.rel for e in entries]
        self.assertEqual(p.path(a).read_bytes(), b'\x00mock\x01')
        new = self.base / 'other.psd'
        new.write_bytes(b'\x00mock V2')
        self.apply(Request('put', a, new))
        self.assertEqual(p.path(a).read_bytes(), new.read_bytes())
        self.assertEqual(p.read_dir('指定/示例')[1][0].rev, 2)
        c = '指定/示例/新版.psd'
        d = '指定/示例/记录.txt'
        self.apply(Request('move', a, dest=c), Request('move', b, dest=d))
        self.assertFalse(p.path(a).exists())
        self.assertTrue(p.path(d).exists())
        self.apply(Request('local', c), Request('local', d))
        self.assertFalse(p.path(c).exists())
        self.assertEqual(p.read_dir('指定/示例', 'local')[1], [])
        self.assertEqual(len(p.read_dir('指定/示例', 'depot')[1]), 2)
        execute(p, sync_folder(p, '指定'))
        self.assertEqual(p.path(c).read_bytes(), new.read_bytes())
        self.apply(Request('remote', c))
        self.assertEqual(p.path(c).read_bytes(), new.read_bytes())
        self.assertEqual([e.rel for e in p.read_dir('指定/示例', 'depot')[1]], [d])
        self.apply(Request('local', d))
        self.apply(Request('remote', d))
        self.assertFalse(p.path(d).exists())
        self.assertEqual(p.read_dir('指定/示例', 'depot')[1], [])
        self.assertEqual(p.path(c).read_bytes(), new.read_bytes())
        self.assertEqual(p.run('opened')[0]['change'], 'default')

    def test_conflicts(self):
        p = self.p
        self.apply(Request('put', 'a.psd', self.files/'a.psd'))
        path = p.path('a.psd')
        waiting = plan(p, [Request('local', 'a.psd')])
        path.chmod(0o666)
        path.write_bytes(b'unsubmitted')
        with self.assertRaisesRegex(UserError, '变化'):
            execute(p, waiting)
        with self.assertRaisesRegex(UserError, '未提交'):
            self.apply(Request('local', 'a.psd'))
        self.assertEqual(path.read_bytes(), b'unsubmitted')
        self.apply(Request('put', 'a.psd', path))
        self.assertEqual(p.stat_files([p.spec('a.psd')])['a.psd'].rev, 2)
        self.apply(Request('local', 'a.psd'))
        path.write_bytes(b'untracked')
        with self.assertRaisesRegex(UserError, '同名'):
            self.apply(Request('sync', 'a.psd'))
        self.assertEqual(path.read_bytes(), b'untracked')

    def test_boundary(self):
        for name in ('..', '', 'bad/sub', 'x*', '...', 'AUX.txt', 'a:', 'x\\bad', '1.'):
            with self.assertRaises(UserError):
                join('ok', name)
        with self.assertRaises(UserError):
            self.p.spec('../outside')
        with self.assertRaises(UserError):
            plan(self.p, [Request('move', 'a', dest='b'), Request('move', 'B', dest='c')])
        with self.assertRaises(UserError):
            self.p.relative('//depot/测试2/a')
        self.assertFalse(self.p.root.exists())

    def test_submit_blocked(self):
        p = self.p
        ready = plan(p, [Request('put', 'x.psd', self.files / 'a.psd')])
        real = p.run
        def altered(*args, **kwargs):
            if args[0] == 'opened':
                return []
            if args[0] == 'submit':
                raise AssertionError('No submission allowed')
            return real(*args, **kwargs)
        with patch.object(p, 'run', side_effect=altered):
            with self.assertRaisesRegex(UserError, '核对 CL'):
                execute(p, ready, 'test')
        self.assertEqual(p.run('opened')[0]['action'], 'add')

    def test_pinned_revision_round_trip_and_local_protection(self):
        import stat
        from issue_history import History
        rel = '版本 #1%.psd'
        path = self.files / 'a.psd'
        p = self.p
        for i in range(3):
            path.write_bytes(b'\0binary' + bytes([i]))
            self.apply(Request('put', rel, path))
        versions = p.file_history(rel)
        self.assertEqual([v.entry.rev for v in versions], [3, 2, 1])
        self.assertEqual([v.action for v in versions], ['edit', 'edit', 'add'])
        self.assertEqual(versions[0].user, 'tester')
        self.assertEqual(versions[0].description, '轻传 集成测试')
        self.assertRaises(UserError, plan, p, [Request('sync', rel, revision=4)])
        self.apply(Request('sync', rel, revision=2))
        self.assertEqual(p.path(rel).read_bytes(), b'\0binary\1')
        state = p.stat_files([p.spec(rel)])[rel]
        self.assertEqual((state.have, state.rev), (2, 3))
        self.apply(Request('sync', rel))
        self.assertEqual(p.path(rel).read_bytes(), path.read_bytes())
        record = History(self.base)
        from popo import Contact
        receivers = (Contact('123', '美术'),)
        record.save_draft(p.cfg, rel, '一稿', '对比说明', account='me', receivers=receivers, source=True, routing=True)
        move = plan(p, [Request('move', rel, dest='新名.psd')])
        execute(p, move, '测试改名')
        record.follow(p.cfg, move)
        self.assertIsNone(record.draft(p.cfg, rel))
        self.assertEqual(record.draft(p.cfg, '新名.psd'), ('一稿', '对比说明'))
        self.assertEqual(record.receivers(p.cfg, '新名.psd', 'me'), receivers)
        self.assertFalse(record.receivers(p.cfg, rel, 'me'))
        self.assertEqual(record.inserts(p.cfg, '新名.psd', 'me'), (True, True))
        self.assertFalse(p.file_history(rel)[0].available)
        self.apply(Request('put', '新名.psd', self.files/'b #10@2x%.txt'))
        p.path('新名.psd').chmod(stat.S_IWRITE)
        p.path('新名.psd').write_bytes(b'local edits')
        with self.assertRaisesRegex(UserError, '未提交'):
            self.apply(Request('sync', '新名.psd', revision=1))
        self.assertEqual(p.path('新名.psd').read_bytes(), b'local edits')
