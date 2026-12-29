from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from changes import Request, Step
from issue_history import History
from issues import Write
from perforce import Entry, Profile, UserError
from popo import Contact, Notice
from tests.test_issues import sample


class FileHistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.store = History(self.base)
        self.cfg = Profile('p4:1666', 'tester', 'sandbox', 'cp936', '//depot/测试', 'D:/work/测试')
        self.rel = '组/A.psd'
        self.src = Path('E:/原图.psd')
        self.step = Step(Request('put', self.rel, self.src), Entry(self.rel), (120, 81))
        self.ticket = sample()
        self.write = Write(self.ticket, {'status_id': 6, 'cf_22': '//depot/测试/组/A.psd',
                                         'estimated_hours': 0.75, 'time:hours': 0.75}, [Path('D:/work/测试/组/A.psd')])
        self.notice = Notice(Contact('123', '测试活动'), (Contact('u', '张三'),), True, False, '通知正文',
                             ((Contact('234', '制作'), ()),))

    def test_batch_reopen_scope_and_receipts(self):
        second = '组/B.psb'
        step = Step(Request('put', second, Path('E:/B.psb')), Entry(second), (13, 14))
        event = self.store.begin(self.cfg, [self.rel, second], self.write, steps=[self.step, step],
                                 change=312, description='上传图', notice=self.notice)
        self.ticket.receipt = {'fields': True, 'time_id': 12, 'attachments': [('A.png', 17)], 'comment': 29}
        self.store.result(event, ticket=self.ticket, confirmed=True)
        self.store.result(event, confirmed=False)
        self.write.changes.clear()
        store = History(self.base)
        for cfg in (replace(self.cfg, user='other'), replace(self.cfg, port='p4:1667')):
            self.assertEqual(store.read(cfg, self.rel), [])
        self.assertEqual(store.read(self.cfg, '另一组/A.psd'), [])
        one, = store.read(replace(self.cfg, depot='//depot/测试/组'), 'A.psd')
        two, = store.read(self.cfg, second)
        self.assertEqual(one['link'], 'https://test.pm.example.invalid/v6/my?issue_id=42')
        self.assertEqual((one['title'], one['count'], one['action']), ('设计/新稿', 2, '新增'))
        self.assertEqual((one['source'], one['size'], two['size']), (str(self.src), 120, 13))
        self.assertEqual((two['description'], two['change']), ('上传图', 312))
        self.assertEqual((one['issue_state'], two['notice_state']), ('已确认', '未确认'))
        self.assertEqual(one['receipt'], two['receipt'])
        self.assertEqual(two['receipt']['attachments'], [['A.png', 17]])
        self.assertEqual(one['pictures'], ['A.png'])
        self.assertEqual(one['body'], '通知正文')
        self.assertIn('@张三', two['recipients'])
        self.assertIn('制作（234）', two['recipients'])
        self.assertEqual(len(one['fields']), len(self.ticket.fields))
        self.assertIn(['状态', '新建', '完成'], one['fields'])
        fields = {k: v for k, _, v in one['fields']}
        for key, expected in [('time:hours', '0.75'), ('estimated_hours', '0.75'), ('time:activity_id', '测试活动'),
                              ('time:spent_on', '2020-04-03'), ('cf_22', '//depot/测试/组/A.psd')]:
            self.assertEqual(fields[self.ticket.fields[key].label], expected)

    def test_renamed_replaced_synced_and_deleted(self):
        self.store.begin(self.cfg, [self.rel], self.write, steps=[self.step], change=123)
        new = '下一组/改名.psd'
        self.store.follow(self.cfg, [Step(Request('move', self.rel, dest=new), Entry(self.rel))])
        self.assertEqual(self.store.read(self.cfg, self.rel), [])
        self.assertEqual(self.store.source_target(self.cfg, self.src, (120, 81)), new)
        for cfg, stamp in [(self.cfg, (120, 82)), (replace(self.cfg, depot='//depot/测试/组'), (120, 81))]:
            with self.assertRaises(UserError):
                self.store.source_target(cfg, self.src, stamp)
        replaced = Step(Request('put', new, Path('E:/第二版.psd')), Entry(new, rev=2), (330, 60))
        self.store.begin(self.cfg, [new], None, steps=[replaced], change=124)
        for op in ('local', 'sync'):
            self.store.follow(self.cfg, [Step(Request(op, new), Entry(new))])
        latest, original = self.store.read(self.cfg, new)
        self.assertEqual((latest['change'], latest['action']), (124, '替换'))
        self.assertEqual((original['depot'], original['number']), ('//depot/测试/组/A.psd', 42))
        self.store.follow(self.cfg, [Step(Request('remote', new), Entry(new))])
        self.assertFalse(self.store.read(self.cfg, new))
        with self.assertRaises(UserError):
            self.store.source_target(self.cfg, self.src, (120, 81))

    def test_ambiguous_source_and_new_file_at_old_path(self):
        self.store.begin(self.cfg, [self.rel], self.write, steps=[self.step])
        other = '新/A.psd'
        self.store.begin(self.cfg, [other], self.write, steps=[Step(Request('put', other, self.src), Entry(other), (120, 81))])
        with self.assertRaises(UserError):
            self.store.source_target(self.cfg, self.src, (120, 81))
        self.store.begin(self.cfg, [self.rel], None, steps=[self.step])
        record, = self.store.read(self.cfg, self.rel)
        self.assertNotIn('link', record)

    def test_partial_write_never_replayed(self):
        from main import Window
        w = SimpleNamespace(history=self.store)
        p = SimpleNamespace(cfg=self.cfg, path=lambda rel: Path(self.cfg.local) / rel)
        def partial(p):
            self.ticket.receipt['fields'] = True
            raise UserError('工时未确认')
        with patch.object(self.write, 'apply', side_effect=partial) as apply, patch('popo.send') as send:
            failures = Window.save_details(w, p, [self.rel], self.write, progress=lambda _: None,
                                           steps=[self.step], change=220, notice=self.notice)
            self.assertIn('工时未确认', failures[0])
            record, = self.store.read(self.cfg, self.rel)
            self.assertEqual((record['change'], record['issue_state'], record['notice_state']), (220, '未确认', '已确认'))
            self.assertEqual(record['receipt'], {'fields': True})
            apply.assert_called_once_with(p)
            send.assert_called_once()
