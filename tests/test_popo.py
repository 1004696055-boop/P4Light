import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import ANY, patch

import popo
from perforce import UserError


class NotificationTests(TestCase):
    def setUp(self):
        self.group = popo.Contact('123', '设计群')
        self.person = popo.Contact('u@example.test', '小甲', '甲')
        self.notice = popo.Notice(self.group, (self.person,), True, body='[img]not markup[/img]\n//depot/图.psb')

    def test_chat_requires_unique_exact_account_and_never_sends(self):
        good = popo.Contact('userA@corp.example.invalid', '示例')
        second = popo.Contact('userA@mesg.corp.example.invalid', '示例')
        wrong = popo.Contact('userA2@corp.example.invalid', 'userA')
        with patch('popo.search', return_value=[wrong, good, good]) as search, patch('popo.os.startfile') as launch, patch('popo.cli') as cli:
            popo.open_chat(popo.uploader_contact('UserA'))
            launch.assert_called_once()
            uri = launch.call_args.args[0]
            self.assertTrue(uri.startswith('netease-popoapp://'))
            self.assertEqual(json.loads(bytes.fromhex(uri.split('://')[1])), {'opss': {'sstp': 0, 'ssid': good.id}})
            search.return_value = [good, second]
            self.assertRaises(UserError, popo.uploader_contact, 'userA')
            self.assertEqual(popo.uploader_contact(good.id), good)
            search.return_value = [wrong, popo.Contact('userA@outside.test', '示例')]
            self.assertRaises(UserError, popo.uploader_contact, 'userA')
            self.assertRaises(UserError, popo.uploader_contact, '@file:c:/test')
            launch.side_effect = OSError()
            self.assertRaisesRegex(UserError, '无法唤起', popo.open_chat, good)
            cli.assert_not_called()

    def test_foreground_chat_restores_only_the_requested_main_window(self):
        with patch('popo.ctypes.windll') as api, patch('popo._window_pid') as pid, patch('popo._popo_window') as target:
            user = api.user32
            pid.return_value = 0
            popo.foreground_chat()
            target.assert_not_called()
            pid.return_value = popo.os.getpid()
            target.return_value = None
            popo.foreground_chat()
            user.SetForegroundWindow.assert_not_called()
            target.return_value = 42
            user.IsIconic.return_value = False
            popo.foreground_chat()
            user.ShowWindowAsync.assert_not_called()
            user.SetForegroundWindow.assert_called_once()
            self.assertEqual(user.SetForegroundWindow.call_args.args[0].value, 42)
            user.IsIconic.return_value = True
            popo.foreground_chat()
            self.assertEqual(user.SetForegroundWindow.call_count, 2)
            user.ShowWindowAsync.assert_called_once()
            self.assertEqual(user.ShowWindowAsync.call_args.args[1], 9)

    def test_chat_window_rejects_tool_and_unrelated_process(self):
        with patch('popo.ctypes.windll') as api, patch('popo._window_pid', return_value=99):
            user = api.user32
            user.FindWindowW.return_value = 50
            user.GetWindowLongW.return_value = 0x80
            self.assertIsNone(popo._popo_window())
            user.FindWindowW.assert_called_once_with(None, '网易POPO')
            api.kernel32.OpenProcess.assert_not_called()
            user.GetWindowLongW.return_value = 0
            api.kernel32.OpenProcess.return_value = 1
            def read_name(handle, flags, path, size):
                path.value = exe
                return True
            api.kernel32.QueryFullProcessImageNameW.side_effect = read_name
            exe = 'not-popo.exe'
            self.assertIsNone(popo._popo_window())
            exe = 'MyPopo.exe'
            self.assertEqual(popo._popo_window(), 50)
            self.assertEqual(api.kernel32.CloseHandle.call_count, 2)

    def test_helper_login_change_stale_source_and_partial_delivery(self):
        from tempfile import TemporaryDirectory
        from perforce import stamp
        with TemporaryDirectory() as tmp, patch('popo.send_attachment') as attach, \
             patch('popo.auth_status', return_value='tester'), patch('popo.send_helper_preview') as preview:
            path = Path(tmp)/'本地.psd'
            path.write_bytes(b'first')
            files = [(path, stamp(path))]
            with self.assertRaisesRegex(UserError, '账号已改变'):
                popo.send_helper_files('different', files, None, True, lambda _: None)
            path.write_bytes(b'new content')
            with self.assertRaisesRegex(UserError, '已变化'):
                popo.send_helper_files('tester', files, None, True, lambda _: None)
            attach.assert_not_called()
            preview.assert_not_called()
            preview.side_effect = UserError('missing receipt')
            with self.assertRaisesRegex(UserError, '原件已发送'):
                popo.send_helper_files('tester', [(path, stamp(path))]*2, None, True, lambda _: None)
            attach.assert_called_once_with(path, progress=ANY)
            preview.assert_called_once()

    def test_nested_result(self):
        self.assertEqual(popo.unwrap({'ok': True, 'data': {'status': 1, 'data': {'members': []}}}), {'members': []})
        with self.assertRaises(UserError):
            popo.unwrap({'ok': True, 'data': {'status': 0, 'message': '不可用'}})

    def test_search_and_check_members(self):
        with patch('popo.cli') as call:
            call.return_value = {'search_results': {'person': [{'content': {'uid':'u@example.test', 'showName':'小甲', 'name':'甲'}}]}}
            self.assertEqual(popo.search('甲', False), [self.person])
            call.return_value = {'search_results': {'group': [{'content': {'tid':123, 'tname':'设计群'}}]}}
            self.assertEqual(popo.search('设计', True), [self.group])
            call.return_value = {'members': [{'email':'u@example.test'}]}
            popo.check_members(self.notice)
            call.return_value = {'members': []}
            with self.assertRaisesRegex(UserError, '不在所选群内'):
                popo.check_members(self.notice)
            self.assertNotIn('team_invite', str(call.call_args_list))

    def test_group_pages_and_exact_id(self):
        rows = [{'content': {'tid': str(n), 'tname': f'群 {n}', 'lastMsgTime': 1}} for n in range(120, 130)]
        with patch('popo.cli', return_value={'search_results': {'group': rows}, 'hasMore': 1}) as call:
            groups, more = popo.group_page('', 1)
            self.assertEqual(len(groups), 10)
            self.assertTrue(more)
            self.assertIn('page=1', call.call_args.args)
            self.assertIn('onlySearchJoinedTid=true', call.call_args.args)
            self.assertEqual(popo.group_page('123'), ([popo.Contact('123', '群 123')], False))

    def test_search_limits_same_name_to_verified_team(self):
        people = [{'content': {'uid': uid, 'name': '甲', 'company': '公司 - 美术'}}
                  for uid in ('other', self.person.id)]
        groups = [{'content': {'tid': 999}, 'member': [{'uid': 'other'}]},
                  {'content': {'tid': 123}, 'member': [{'uid': self.person.id}]}]
        with patch('popo.cli', side_effect=[{'search_results': {'group': groups}},
                                           {'search_results': {'person': people}}]):
            hits, more = popo.find_members(self.group, '甲', [], True, page=2)
            self.assertFalse(more)
            self.assertEqual(hits, [popo.Contact(self.person.id, '甲', '甲', '美术', ('甲', 2))])
        with patch('popo.cli', return_value={'tid': '999', 'members': [{'email': self.person.id}]}):
            with self.assertRaisesRegex(UserError, '群号不匹配'):
                popo.team_members(self.group)

    def test_multiple_teams_do_not_share_mentions_or_retry(self):
        team = popo.Contact('456', '另一群')
        artist = popo.Contact('b@example.test', '乙')
        notice = popo.Notice(self.group, (self.person,), True, body='图', extra=((team, (artist,)),))
        actual = []
        def fake(*args):
            fields = dict(s.split('=', 1) for s in args[2:])
            actual.append((fields['receiver'], json.loads(Path(fields['atUids'][6:]).read_bytes()),
                           Path(fields['message'][6:]).read_text('utf8').splitlines()[-1]))
        with patch('popo.team_members', side_effect=[([self.person], False), ([artist], False)]) as roster:
            popo.check_members(notice)
            self.assertEqual(roster.call_count, 2)
        with patch('popo.cli', side_effect=fake), patch('popo.upload_preview', return_value='image') as upload:
            popo.send(notice, [Path('图.png')])
            upload.assert_called_once()
        self.assertEqual(actual, [('123', [self.person.id], '@小甲'), ('456', [artist.id], '@乙')])
        with patch('popo.cli', side_effect=[{}, UserError('timeout')]) as cli:
            with self.assertRaisesRegex(UserError, '已发：设计群。未确认：另一群'):
                popo.send(notice, [])
            self.assertEqual(cli.call_count, 2)
        with patch('popo.cli') as cli:
            with self.assertRaises(UserError):
                popo.send(popo.Notice(team, body='图', extra=((team, ()),)), [])
            cli.assert_not_called()

    def test_send_contract(self):
        temps = []
        def check(*args):
            self.assertEqual(args[:2], ('popo', 'message_send_team'))
            fields = dict(s.split('=', 1) for s in args[2:])
            self.assertEqual(fields['receiver'], '123')
            self.assertEqual(fields['isAtAll'], 'false')
            self.assertNotIn('msgType', fields)
            msg = Path(fields['message'].removeprefix('@text:'))
            ids = Path(fields['atUids'].removeprefix('@file:'))
            temps.extend((msg, ids))
            self.assertEqual(json.loads(ids.read_text('utf8')), ['u@example.test'])
            text = msg.read_text('utf8')
            self.assertTrue(text.startswith('【img】not markup【/img】'))
            self.assertTrue(text.endswith('[/img]\n@小甲'))
            self.assertEqual(text.count('[img]'), 1)
            self.assertIn('[img]https://img.example.test/photo.jpg[/img]', text)
            self.assertIn('//depot/图.psb', text)
            self.assertNotIn('u@example.test', text)
        with patch('popo.cli', side_effect=check), patch('popo.upload_preview', return_value='https://img.example.test/photo.jpg') as upload:
            popo.send(self.notice, [Path('图.psb'),Path('a.rar')])
            upload.assert_called_once_with(Path('图.psb'), full_size=True, progress=None)
        self.assertTrue(temps and not any(f.exists() for f in temps))

    def test_no_extra_files_or_at_all(self):
        with patch('popo.cli', side_effect=UserError('send failed')) as call, patch('popo.upload_preview') as upload:
            with self.assertRaises(UserError):
                popo.send(popo.Notice(self.group, body='上传'), [Path('work.jpg')])
            self.assertFalse(upload.called)
            self.assertEqual(call.call_count, 1)
            self.assertNotIn('atUids=', str(call.call_args))
            msg = Path(call.call_args.args[2].split('@text:')[1])
            self.assertFalse(msg.exists())

    def test_fabric_login_and_recent(self):
        from subprocess import CompletedProcess
        envelope = {'ok': True, 'code': 'FABRIC_OK', 'data': {'status': 'ok', 'has_refresh_token': True,
                                                            'login_id': 'tester@example.test'}}
        with patch('popo.command', return_value=['node', 'popo']), patch('popo.subprocess.run') as run:
            run.return_value = CompletedProcess([], 0, json.dumps(envelope).encode(), b'')
            self.assertEqual(popo.login(), 'tester')
            self.assertEqual(run.call_args_list[0].args[0][-2:], ['auth', 'login'])
            self.assertEqual(run.call_args_list[1].args[0][-2:], ['auth', 'status'])
        with patch('popo.cli') as call:
            call.return_value = {'search_results': {'group': [{'content': {'tid': 123, 'tname': '设计群', 'lastMsgTime': 77}},
                                                           {'content': {'tid': 'bad', 'tname': '无效', 'lastMsgTime': 12}}]}}
            self.assertEqual(popo.recent_teams(), [self.group])
            self.assertIn('sortType=1', call.call_args.args)
            self.assertIn('onlySearchJoinedTid=true', call.call_args.args)

    def test_at_three_and_file_opt_in(self):
        people = tuple(popo.Contact(f'u{i}@example.test', name) for i, name in enumerate(('甲', '乙', '丙')))
        def check(*args):
            fields = dict(v.split('=', 1) for v in args[2:])
            self.assertEqual(fields['isAtAll'], 'false')
            self.assertEqual(json.loads(Path(fields['atUids'][6:]).read_bytes()), [c.id for c in people])
            self.assertTrue(Path(fields['message'][6:]).read_text('utf8').endswith('\n@甲 @乙 @丙'))
        with patch('popo.cli', side_effect=check), patch('popo.send_attachment') as file:
            popo.send(popo.Notice(self.group, people, body='上传'), [Path('test.psd')])
            file.assert_not_called()
            popo.send(popo.Notice(self.group, people, attachments=True, body='上传'), [Path('test.psd')])
            file.assert_called_once_with(Path('test.psd'), self.group.id, progress=None)

    def test_powershell_file_envelope_offline(self):
        import sys
        import subprocess
        from tempfile import TemporaryDirectory
        # Run the production PowerShell serializer with local stubs; no user credentials or HTTP.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / '测试 中文.psd'
            path.write_bytes(b'fake')
            cli = root / 'mock_cli.py'
            cli.write_text('''import sys,json
from pathlib import Path
cmd=sys.argv[2]
if cmd=='message_s3_ufile_upload':
 data=dict(url='https://test.example.invalid/mock',bucketName='b',objectKey='k')
elif cmd=='message_s3_ufile_upload_complete':
 data=dict(ufid='test',ftype=1)
else:
 assert cmd in ('message_send_team','message_send_filehelper','message_send_p2p')
 fields=dict(x.split('=',1) for x in sys.argv[3:])
 body=json.loads(Path(fields['message'][6:]).read_bytes().decode('utf8'))
 Path(__file__).with_suffix('.json').write_text(json.dumps([cmd,fields,body]))
 data={'resultMsg':'ok'}
print(json.dumps(dict(ok=True,code='FABRIC_OK',data=data,request_id='mock')))
''', 'utf8')
            wrapper = root / 'offline.ps1'
            wrapper.write_text('''function curl.exe { $null = $input; '## 32.5%'; '#### 100.0%'; '200' }
$extra = @{}
if ($args[4]) { $extra.TeamId = $args[4] }
& $args[0] -Source $args[1] -Node $args[2] -Cli $args[3] @extra
exit $LASTEXITCODE
''', 'utf-8-sig')
            for tid in ('123', '', 'unit@corp.example.invalid'):
                cmd = ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(wrapper),
                       str(Path(popo.__file__).with_name('send-file.ps1')), str(path), sys.executable, str(cli), tid]
                result = subprocess.run(cmd, capture_output=True, creationflags=popo.HIDDEN, timeout=30)
                self.assertIn(b'PROGRESS 32.5', result.stdout)
                self.assertIn(b'SENT size=4 receipt=mock', result.stdout, result.stdout + result.stderr)
                name, fields, body = json.loads(cli.with_suffix('.json').read_text())
                self.assertEqual(name, 'message_send_p2p' if '@' in tid else 'message_send_team' if tid else 'message_send_filehelper')
                self.assertEqual(fields.get('receiver', ''), tid)
                self.assertEqual(fields['msgType'], '3')
                self.assertNotIn('atUids', fields)
                self.assertEqual(body['name'], path.name)
                self.assertFalse(Path(fields['message'][6:]).exists())

    def test_plain_depot_path_without_encoded_prefix(self):
        path = '//depot/示例图/图 #@%.psb'
        def check(*args):
            fields = dict(s.split('=', 1) for s in args[2:])
            text = Path(fields['message'][6:]).read_text('utf8')
            self.assertEqual(text, path + '\n[img]https://fp.example.test/image.png[/img]\n@小甲')
            self.assertNotIn('p4://', text)
        with patch('popo.cli', side_effect=check), patch('popo.upload_preview', return_value='https://fp.example.test/image.png'):
            popo.send(popo.Notice(self.group, (self.person,), True, body=path), [Path('图.psb')])

    def test_truncated_team_needs_matching_group_and_account(self):
        info = {'members': [], 'tips': '超出查询人员数量限制'}
        for group, uid in [('123', 'other'), ('999', self.person.id), ('123', self.person.id)]:
            result = {'search_results':{'group':[{'content':{'tid':group}, 'member':[{'uid':uid}]}]}}
            with patch('popo.cli', side_effect=[info, result]) as call:
                if group == '123' and uid == self.person.id:
                    popo.check_members(self.notice)
                else:
                    with self.assertRaisesRegex(UserError, '无法核实'):
                        popo.check_members(self.notice)
                self.assertIn('query=甲', call.call_args.args)
                self.assertEqual([c.args[1] for c in call.call_args_list],['team_info_query','team_search'])

    def test_no_silent_thumbnail_or_attachment_fallback(self):
        with patch('popo.cli') as cli, patch('popo.local_preview') as small, patch('popo.send_attachment') as file:
            with self.assertRaises(UserError):
                popo.send(self.notice,[Path('missing.psd')])
            cli.assert_not_called()
            small.assert_not_called()
            file.assert_not_called()

    def test_bundled_runtime_without_path(self):
        import os
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp, patch('popo.RUNTIME', Path(tmp)), patch.dict(os.environ, PATH=''), \
                patch('popo.shutil.which', side_effect=AssertionError('should not use PATH')), patch('popo.subprocess.run') as run:
            for name in ('node.exe', 'node_modules/@popo/cli/bin/popo.js', 'node_modules/@fabric/cli/bin/fabric.js'):
                f = Path(tmp) / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.touch()
            run.return_value.stdout = b'{"status":"ok","login_id":"tester"}'
            run.return_value.returncode = 0
            self.assertEqual(popo.auth_status(), 'tester')
            popo.login()
            for call in run.call_args_list:
                self.assertEqual(call.args[0][:2], popo.command())
                env = call.kwargs['env']
                self.assertTrue(env['FABRIC_BIN'].endswith('fabric.js'))
                self.assertEqual(env.get('USERPROFILE'), os.environ.get('USERPROFILE'))

    def test_comparison_order_routing_and_fail_closed(self):
        person = popo.Contact('sample@corp.example.invalid', '同事')
        seen, status = [], []
        def fake(*args):
            fields = dict(arg.split('=', 1) for arg in args[2:])
            self.assertEqual(fields['source'], 'AGENT')
            seen.append((args[1], fields['receiver'], Path(fields['message'][6:]).read_bytes().decode('utf8')))
        def send(*targets):
            popo.send_comparison('me', targets, '更新.psb', [b'old', b'new'], '备注[img]', status.append)
        with patch('popo.auth_status', return_value='me') as auth, patch('popo._upload_image') as upload, patch('popo.cli', side_effect=fake):
            upload.side_effect = ['old', 'new']
            send(person, self.group)
            self.assertEqual([c.args[0] for c in upload.call_args_list], [b'old', b'new'])
            message = '更新.psb\n[img]old[/img]\n[img]new[/img]\n备注【img】'
            self.assertEqual(seen, [('message_send_p2p', person.id, message), ('message_send_team', self.group.id, message)])
            self.assertEqual([x[0] for x in status], [1, 2, 3, 4, 5])
            self.assertTrue(all(x[1] == 5 for x in status))
            self.assertRaises(UserError, send)
            self.assertRaises(UserError, send, person, person)
            self.assertRaises(UserError, send, person, popo.Contact('robot', '无效'))
            upload.side_effect = ['old', UserError('failed')]
            self.assertRaises(UserError, send, person)
            auth.return_value = 'changed'
            self.assertRaises(UserError, send, self.group)
            self.assertEqual(len(seen), 2)
            self.assertEqual(upload.call_count, 4)
            auth.return_value = 'me'
            upload.side_effect = ['old', 'new']
            with patch('popo._send_chat', side_effect=[None, UserError('timeout')]) as post:
                with self.assertRaisesRegex(UserError, '已发：同事.*未确认.*尚未发送：群乙'):
                    send(person, self.group, popo.Contact('345', '群乙'))
                self.assertEqual(post.call_count, 2)

    def test_comparison_mentions_inline_all_private_and_duplicate(self):
        a = popo.Contact('abc@corp.example.invalid', '花名', '小明')
        official = popo.Contact(a.id, '小花(小明)', '小明')
        other = popo.Contact('456', '另一群')
        targets = (a, self.group, other)
        refs = (popo.Mention(3, '123', None), popo.Mention(8, '123', a))
        extra = '🎨 @所有人 @小明 请看'
        events = []
        def record(*args):
            fields = dict(arg.split('=', 1) for arg in args[2:])
            body = Path(fields['message'][6:]).read_text('utf8')
            ids = json.loads(Path(fields['atUids'][6:]).read_bytes()) if 'atUids' in fields else []
            events.append((fields['receiver'], body, ids, fields.get('isAtAll')))
        with patch('popo.auth_status',return_value='me'), patch('popo.cli',side_effect=record), \
                patch('popo.team_members',return_value=([a],False)) as roster, \
                patch('popo.search',return_value=[official]), patch('popo._upload_image',return_value='image') as upload:
            mentions = popo.comparison_mentions('me',targets,lambda x:None,inline=refs,routing=False)
            self.assertEqual(mentions,{'123':(official,), '456':()})
            popo.send_comparison('me',targets,'图',[b'old',b'new'],extra,lambda x:None,mentions=mentions,inline=refs)
            self.assertEqual(len(events),3)
            self.assertEqual(events[1][2:],([a.id],'true'))
            self.assertTrue(events[1][1].endswith('🎨 @所有人 @小花(小明) 请看'))
            for i in (0,2):
                self.assertNotIn('@',events[i][1])
                self.assertNotIn('已同步',events[i][1])
                self.assertEqual(events[i][2:],([],None if i==0 else 'false'))
            events.clear()
            mentions = popo.comparison_mentions('me',(a,self.group),lambda x:None,inline=refs)
            popo.send_comparison('me',(a,self.group),'图',[b'old',b'new'],extra,lambda x:None,mentions=mentions,inline=refs,routing=True)
            self.assertEqual(events[0][1].count('@小花'),1)
            self.assertEqual(events[0][2],[a.id])
            self.assertIn('已同步设计群',events[1][1])
            upload.reset_mock()
            with self.assertRaises(UserError):
                popo.send_comparison('me',(self.group,),'图',[b'old',b'new'],'changed',lambda x:None,mentions=mentions,inline=refs)
            upload.assert_not_called()
            roster.return_value = ([],False)
            with self.assertRaisesRegex(UserError,'无法核实'):
                popo.comparison_mentions('me',targets,lambda x:None,inline=refs,routing=False)
            with self.assertRaises(UserError):
                popo.comparison_mentions('me',(other,),lambda x:None,inline=refs,routing=False)

    def test_comparison_inserts_verify_each_group_before_private_delivery(self):
        a = popo.Contact('a@corp.example.invalid', '甲')
        b = popo.Contact('b@corp.example.invalid', '乙')
        second = popo.Contact('456', '制作')
        targets = (a, self.group, b, second)
        events, status = [], []
        def message(*args):
            fields = dict(arg.split('=', 1) for arg in args[2:])
            body = Path(fields['message'][6:]).read_text('utf8')
            ids = json.loads(Path(fields['atUids'][6:]).read_bytes()) if 'atUids' in fields else []
            events.append((fields['receiver'], body.splitlines()[-1], ids))
        def attach(path, uid, progress):
            events.append((uid, path.name))
            progress(.5)
        with patch('popo.auth_status', return_value='me'), patch('popo.cli', side_effect=message), \
                patch('popo.search', return_value=[a, b]), \
                patch('popo.team_members', side_effect=[([a], False), ([], True)]), \
                patch('popo.member_hits', side_effect=[({},False), ({b.id: {}},False)]), \
                patch('popo.send_attachment', side_effect=attach) as files, patch('popo._upload_image', return_value='image'):
            mentions = popo.comparison_mentions('me', targets, status.append)
            self.assertEqual(mentions, {'123': (a,), '456': (b,)})
            self.assertRaises(UserError, popo.comparison_mentions, 'me', [a], status.append)
            self.assertRaises(UserError, popo.comparison_mentions, 'other', targets, status.append)
            self.assertEqual(events, [])
            status.clear()
            def send():
                popo.send_comparison('me', targets, '图', [b'old', b'new'], '说明', status.append,
                                     mentions=mentions, attachment=Path('源图.psd'))
            send()
            self.assertEqual(events, [('123', '@甲', [a.id]), ('123', '源图.psd'),
                                      ('456', '@乙', [b.id]), ('456', '源图.psd'),
                                      (a.id, '已同步设计群、制作群', []), (a.id, '源图.psd'),
                                      (b.id, '已同步设计群、制作群', []), (b.id, '源图.psd')])
            self.assertEqual(status[-1][:2], (11,11))
            self.assertEqual([n for n,_,_ in status], sorted(n for n,_,_ in status))
            events.clear()
            files.side_effect = UserError('timeout')
            with self.assertRaisesRegex(UserError, '附件未确认'):
                send()
            self.assertEqual(events, [('123', '@甲', [a.id])])

    def test_merged_contacts_partial_failure_and_paging(self):
        person = popo.Contact('sample@corp.example.invalid', '同事')
        with patch('popo.search', return_value=[person]) as users, \
                patch('popo.group_page', return_value=([self.group], True)) as groups:
            self.assertEqual(popo.search_contacts('画'), ([person, self.group], True, ''))
            self.assertEqual(popo.search_contacts('画', 1), ([self.group], True, ''))
            users.assert_called_once_with('画', False)
            users.side_effect = UserError('timeout')
            self.assertEqual(popo.search_contacts('画'), ([self.group], True, '同事搜索失败'))
            users.side_effect = None
            groups.side_effect = UserError('timeout')
            self.assertEqual(popo.search_contacts('画'), ([person], False, '群聊搜索失败'))
            users.side_effect = UserError('timeout')
            self.assertRaises(UserError, popo.search_contacts, '画')

    def test_helper_has_native_jpeg_and_measured_progress(self):
        import io
        from tempfile import TemporaryDirectory
        from PIL import Image
        from perforce import stamp
        status = []
        def attachment(path, progress):
            progress(.25)
            progress(1)
        def upload(data, name, progress):
            with Image.open(io.BytesIO(data)) as image:
                self.assertEqual((image.size, image.format), ((3200, 480), 'JPEG'))
            progress(.6)
            return 'url'
        with TemporaryDirectory() as temp, patch('popo.auth_status', return_value='me'), patch('popo.cli') as cli, \
                patch('popo._upload_image', side_effect=upload), patch('popo.send_attachment', side_effect=attachment), \
                patch('popo.local_preview', side_effect=AssertionError('thumbnail')):
            path = Path(temp) / 'sample.png'
            Image.new('RGBA', (3200, 480), 'red').save(path)
            popo.send_helper_files('me', [(path, stamp(path))], None, True, status.append)
            self.assertEqual([x[0] for x in status], [0, .25, 1, 2, 2.6, 3, 4])
            self.assertEqual(cli.call_args.args[1], 'message_send_filehelper')

    def test_group_progress_uses_upload_callbacks_and_confirmation(self):
        status = []
        def picture(path, full_size, progress):
            progress(.25)
            return 'mock'
        def file(path, team_id, progress):
            progress(.5)
            progress(1)
        with patch('popo.cli'), patch('popo.upload_preview', side_effect=picture), patch('popo.send_attachment', side_effect=file):
            popo.send(popo.Notice(self.group, images=True, attachments=True, body='测试'), [Path('图.psd')], status.append)
        self.assertEqual([x[0] for x in status], [0, .25, 1, 2, 2.5, 2.99, 3])
        self.assertTrue(all(x[1] == 3 for x in status))

    def test_avatar_and_real_name_fields(self):
        first = {'content': {'uid':'artist@corp.example.invalid','name':'张三','showName':'昵称(张三)',
                              'company':'示例部门 - 测试组','headPic':'https://avatar.example.invalid/a'}}
        group = {'content': {'tid': 123,'tname':'美术群','tphotoUrl':'https://team.example.invalid/b'}}
        with patch('popo.cli', return_value={'search_results': {'person':[first], 'group':[group]}}):
            person, = popo.search('张三', False)
            self.assertEqual((person.name, person.display, person.department, person.avatar),
                             ('昵称(张三)', '张三', '测试组', first['content']['headPic']))
            team, = popo.search('123', True)
            self.assertEqual((team.id,team.avatar), ('123', group['content']['tphotoUrl']))
            self.assertTrue(team.group and person.person)

    def test_favorite_individual_and_group_routes_are_separate(self):
        user = popo.Contact('one@corp.example.invalid','测试昵称','测试姓名',position='职能不发送')
        notice = popo.Notice(self.group, (user,), attachments=True, body='通知', extra=((user, ()),), account='sender')
        records = []
        def send(*args):
            data = dict(s.split('=',1) for s in args[2:])
            text = Path(data['message'][6:]).read_text('utf8')
            records.append((args[1],data['receiver'],text,'atUids' in data,'isAtAll' in data))
        with patch('popo.auth_status', return_value='sender') as auth, patch('popo.cli', side_effect=send), \
                patch('popo.send_attachment') as attachment, patch('popo.team_members',return_value=([user],False)) as members:
            popo.check_members(notice)
            members.assert_called_once_with(self.group)
            popo.send(notice, [Path('a.psd')])
            self.assertEqual(records,[('message_send_team','123','通知\n@测试昵称',True,True),
                                      ('message_send_p2p',user.id,'通知',False,False)])
            self.assertEqual([call.args[1] for call in attachment.call_args_list],['123',user.id])
            self.assertRaises(UserError,popo.send,popo.Notice(user,(user,),body='bad'),[])
            self.assertRaises(UserError,popo.send,popo.Notice(popo.Contact('external@example.org', '外部'),body='bad'),[])
            auth.return_value='switched'
            self.assertRaises(UserError,popo.send,notice,[])
            self.assertEqual(len(records),2)
