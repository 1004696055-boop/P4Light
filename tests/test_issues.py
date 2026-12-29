"""Offline GCP contracts. All ticket and storage calls are simulated."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import issues
from perforce import UserError


def sample():
    form = {'issue': {'id': 42, 'project_id': 2, 'tracker_id': 12, 'lock_version': 4,
                      'subject': '设计/新稿', 'status_id': 1, 'custom_field_values': {'11': '0'}},
            'fields': []}
    for key, name, kind in [('status_id', '状态', 'IssueStatus'), ('estimated_hours', '预估工作量', 'Float'),
                            ('due_date', '完成日期', 'LocalDate'), ('11', '是否外包', 'Boolean'), ('22', 'P4V路径', 'Text'),
                            ('31', '重要度', 'List'), ('32', '示例权重', 'String'), ('51', '备注', 'Text')]:
        form['fields'].append({'id': key, 'type': 'CUSTOM' if key.isnumeric() else 'CORE', 'format': kind,
                               'name': name, 'readonly': key == '51'})
    spec = {'update_issue': {'issue': {'properties': {k: {} for k in ('status_id','estimated_hours','due_date','custom_field_values')}}}, 'saveOrUpdateTimeEntries': {'time_entry': {}}}
    detail = {'core_fields': [[{'key':'due_date','name':'完成日期','editable':False}]], 'cf_fields': [], 'role': {'log_time': True}}
    choices = {'core_fields': {'status_id': {'options': [{'id': 1,'name': '新建'}, {'id': 6,'name':'完成'}, {'id':9,'name':'关闭','disabled':True}]}},
               'custom_fields': {'31': {'options': [{'id':'0.75','name':'0.75'}]}}}
    time = {'list': {'current': {'currentIssueTime': 3.0}}, 'time_entry': {'user_id': 3, 'activity_id': 7, 'spent_on': '2020-04-03'},
            'can_edit': True, 'activities': [{'name': '测试活动', 'id': 7}]}
    account = {'user': {'id': 3}, 'instance': {'time_entry_unit':'DAYS', 'estimated_hours_unit':'DAYS'}}
    fields = issues.make_fields(form, detail, choices, time, spec, account)
    return issues.Ticket('test.pm.example.invalid', 42, form['issue']['subject'], fields, 4, True, (), '3')


class TicketTests(unittest.TestCase):
    def test_link_and_cli_envelope(self):
        host = 'test.pm.example.invalid'
        self.assertEqual(issues.parse_link('https://' + host + '/v6/my?view_id=1&issue_id=42'), (host,'42'))
        for url in ['https://bad.test/issues/42', 'https://' + host + '/issues/42?issue_id=43', 'https://' + host + '/my?view_id=1']:
            with self.assertRaises(UserError):
                issues.parse_link(url)
        def cli(*args):
            self.assertEqual(args[:5], ('pmmcp','tool_call','mcpTarget=gcp','gcpHost='+host,'toolName=getIssueForm'))
            f = Path(args[5].removeprefix('arguments=@file:'))
            self.assertEqual(json.loads(f.read_text(encoding='utf8')), {'issue': {'id': 42}})
            return {'data':[{'type':'text','text':json.dumps({'res_code':1,'data':{'issue':{'id':42},'fields':[]}})}]}
        with patch('popo.cli', side_effect=cli):
            self.assertEqual(issues.call(host, 'getIssueForm', issue={'id':42})['fields'], [])
        failure = {'res_code':0,'res_msg':'失败','data':{'errors':{'issue':[{'name':'预估工作量','msg':'不能留空'}]}}}
        with patch('popo.cli', return_value={'data':[{'text':json.dumps(failure)}]}), self.assertRaisesRegex(UserError,'预估工作量：不能留空'):
            issues.call(host, 'update_issue', id=42)

    def test_sparse_payload_and_validation(self):
        t = sample()
        self.assertEqual(t.path_key, 'cf_22')
        self.assertEqual(t.payload({'cf_31':'0.75','cf_11':'1','cf_32':'2.75','status_id':6,'due_date':'2020-04-09'}),
                         {'id':42,'issue':{'lock_version':4,'status_id':6,'due_date':'2020-04-09',
                          'custom_field_values':{'31':'0.75','11':'1','32':'2.75'}}})
        for k, value in [('cf_51','修改只读'),('estimated_hours','NaN'),('status_id',9),('cf_31','1'),('due_date','2020-02-30'),('time:hours',-1),('time:comments','仅写备注')]:
            with self.assertRaises(UserError):
                t.payload({k:value})
        self.assertEqual(t.payload({'time:hours':2.5})['time_entry'],{'hours':2.5,'activity_id':7,'spent_on':'2020-04-03'})
        t.required = ('estimated_hours',)
        with self.assertRaisesRegex(UserError,'预估工作量'):
            t.payload({'status_id':6})
        self.assertEqual(t.payload({}), {})

    def test_stale_ticket_or_ignored_field(self):
        ticket = sample()
        def read(version, status):
            return {'issue':{'lock_version':version, 'subject':ticket.title, 'status_id':status}}
        with patch('issues.call') as send, patch('issues.read_form',return_value=read(5,1)), self.assertRaisesRegex(UserError,'已变化'):
            ticket.update({'status_id':6})
        send.assert_not_called()
        with patch('issues.call') as send, patch('issues.read_form',side_effect=[read(4,1),read(5,1)]), self.assertRaisesRegex(UserError,'回读值'):
            ticket.update({'status_id':6})
        send.assert_called_once_with(ticket.host,'update_issue',id=42,issue={'lock_version':4,'status_id':6})

    def test_picture_flow_and_host_restriction(self):
        ticket = sample()
        info = {'filename':'测试&图.png','filesize':4,'digest':'abcd','content_type':'image/png'}
        bad = {'upload':{'url':'https://wrong.example/image','method':'PUT','attachment':dict(info,sign='yes')}}
        with self.assertRaises(UserError):
            issues.put_image(bad, info, b'data')
        def gateway(host, name, **args):
            self.assertEqual(host, ticket.host)
            if name == 'preUploadAttachment':
                self.assertEqual(args['filename'], info['filename'])
                return {'upload':{'url':'https://a.pm.example.invalid/signed','method':'PUT','headers':{},'attachment':dict(args,sign='ok')}}
            if name == 'uploadAttachment':
                return [dict(args['attachments'][0],id=55,container_id=42,container_type='Issue')]
            if name == 'get_issue_attachments':
                return {'list':[{'id':55}]}
            if name == 'create_issue_comment':
                self.assertEqual(args['journalized_id'],42)
                self.assertIn('<img src="/attachments/55/测试&amp;图.png"',args['notes'])
                return 7
            if name == 'get_issue_journals':
                return {'list':[{'id':7,'notes':'<img src="/attachments/55/测试&amp;图.png">'}]}
            self.fail(name)
        with TemporaryDirectory() as d, patch('issues.call',side_effect=gateway), patch('issues.photoshop_png',return_value=b'data'), patch('http.client.HTTPSConnection') as conn:
            f = Path(d) / '测试&图.psd'
            f.write_bytes(b'not the uploaded bytes')
            conn.return_value.getresponse.return_value.status = 200
            receipt = issues.post_pictures(ticket.host,42,[f])
            self.assertEqual(receipt, {'attachments': [('测试&图.png', 55)], 'comment': 7})
            conn.return_value.request.assert_called_once_with('PUT','/signed',body=b'data',headers={})

    def test_units_and_confirmed_single_time_entry(self):
        t = sample()
        self.assertEqual(issues.unit({}, 'time_entry'), '人天')
        self.assertEqual(issues.unit({'time_entry_unit':'HOURS'}, 'time_entry'), '小时')
        self.assertIn('人天', t.fields['estimated_hours'].label)
        self.assertIn('人天', t.fields['time:hours'].label)
        writes = []
        def gateway(host, name, **args):
            if name == 'getTimeEntryOptions':
                return {'options':{'can_edit':True,'time_entry':{'user_id':3},'list':{'current':{
                    'currentIssueTime': 3 + sum(r['hours'] for r in writes), 'currentIssueTimeEntry': list(writes)}}}}
            self.assertEqual(name,'saveOrUpdateTimeEntries')
            self.assertEqual(args['id'],42)
            writes.append(dict(args['time_entry'][0],id=70))
        with patch('issues.call',side_effect=gateway), patch('issues.read_form',return_value={'issue':{'project_id':2,'subject':t.title,'lock_version':4}}):
            t.update({'time:hours':0.75})
            self.assertEqual(t.receipt['time_id'], 70)
            with self.assertRaisesRegex(UserError,'已变化'):
                t.update({'time:hours':0.75})
        self.assertEqual(writes,[{'user_id':'3','issue_id':42,'project_id':2,'hours':0.75,'activity_id':7,'spent_on':'2020-04-03','id':70}])

    def test_unusual_write_receipt_is_verified_not_replayed(self):
        t = sample()
        old={'issue':{'lock_version':4,'subject':t.title,'status_id':1}}
        new={'issue':{'lock_version':5,'subject':t.title,'status_id':6}}
        with patch('issues.call',side_effect=UserError('unknown')) as call, patch('issues.read_form',side_effect=[old,new]):
            t.update({'status_id':6})
        call.assert_called_once()
