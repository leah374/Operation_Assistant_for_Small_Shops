"""Three small end-to-end checks for task, factual query and attribution loop."""
import os
import json
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

from backend import db, server, tools


class HarnessSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_db=db.DB
        cls.old_model=os.environ.get('TEA_AGENT_MODEL_ENABLED')
        os.environ['TEA_AGENT_MODEL_ENABLED']='false'
        cls.tmp=tempfile.TemporaryDirectory()
        cls.seed=Path(cls.tmp.name)/'seed.sqlite3'
        db.DB=cls.seed;db.init()
        with db.connect() as c:c.execute('PRAGMA wal_checkpoint(TRUNCATE)')

    @classmethod
    def tearDownClass(cls):
        db.DB=cls.old_db
        if cls.old_model is None:os.environ.pop('TEA_AGENT_MODEL_ENABLED',None)
        else:os.environ['TEA_AGENT_MODEL_ENABLED']=cls.old_model
        cls.tmp.cleanup()

    def setUp(self):
        db.DB=Path(self.tmp.name)/(uuid.uuid4().hex+'.sqlite3')
        shutil.copyfile(self.seed,db.DB)

    def post(self,path,**data):
        return server.mutate(path,{'request_id':uuid.uuid4().hex,**data})

    def example(self, label, **fields):
        if os.environ.get('TEA_SHOW_SMOKE')=='1':
            print(json.dumps({'example':label,**fields},ensure_ascii=False))

    def test_fact_route_and_new_attribution_task(self):
        thread=self.post('/api/chat/new')['thread']['id']
        fact=self.post('/api/chat',conversation_id=thread,command='ask',text='今天鲜果饮品销售额是多少？')
        message=fact['messages'][-1]
        self.assertEqual(message['kind'],'fact_query')
        self.assertEqual(message['payload']['result']['status'],'ok')
        self.assertIn('鲜果饮品',message['text'])
        self.assertFalse(server.get_api('/api/cases',{}))
        other=self.post('/api/chat',conversation_id=thread,command='ask',text='今天鲜果饮品销售额为什么下降？')
        diagnosis=other['messages'][-1]
        self.assertEqual(diagnosis['kind'],'diagnosis')
        self.assertNotEqual(message['payload']['task_id'],diagnosis['payload']['task_id'])
        self.assertTrue(diagnosis['result']['investigation']['loop_trace'])
        task=server.get_api('/api/task',{'id':[diagnosis['payload']['task_id']]})
        self.assertTrue(any(e['kind']=='diagnosis_revision' for e in task['events']))
        self.assertEqual(diagnosis['result']['sales']['filters'],{'category1':'鲜果饮品'})
        revision=diagnosis['result']
        reply=self.post('/api/chat',conversation_id=thread,command='reply',case_id=revision['case_id'],
                        expected_version=revision['version'],type='supply',day=db.TODAY,
                        start=720,end=870,category='鲜果饮品',channel='全部',note='已确认缺料')['messages'][-1]
        self.assertEqual(reply['payload']['task_id'],diagnosis['payload']['task_id'])
        self.assertEqual(reply['result']['sales']['snapshot_id'],revision['sales']['snapshot_id'])
        self.assertTrue(any(x['skill']=='supply' and x['status']=='supported' for x in reply['result']['candidates']))
        self.example('事实查询与新建归因任务',fact=message['text'],diagnosis=diagnosis['text'],
                     different_task=message['payload']['task_id']!=diagnosis['payload']['task_id'],
                     clarification=revision.get('question'),same_task_revision=reply['result']['version'])

    def test_missing_scope_resumes_fact_task(self):
        thread=self.post('/api/chat/new')['thread']['id']
        first=self.post('/api/chat',conversation_id=thread,command='ask',text='销售额多少？')['messages'][-1]
        self.assertEqual(first['payload']['result']['status'],'awaiting_scope')
        second=self.post('/api/chat',conversation_id=thread,command='ask',text='今天')['messages'][-1]
        self.assertEqual(second['kind'],'fact_query')
        self.assertEqual(first['payload']['task_id'],second['payload']['task_id'])
        self.assertEqual(second['payload']['result']['status'],'ok')
        missing=self.post('/api/chat',conversation_id=thread,command='fact_query',text='今天该商品销售额多少？',
                          period='today',context={'filters':{'product':'模拟数据不存在的商品'}})['messages'][-1]
        self.assertEqual(missing['payload']['result']['status'],'no_data')
        self.example('补周期与空结果',clarification=first['text'],answer=second['text'],
                     same_task=first['payload']['task_id']==second['payload']['task_id'],empty=missing['text'])

    def test_parallel_evidence_updates_same_diagnosis_and_keeps_external_boundary(self):
        self.post('/api/control',scenario='mixed')
        both_lanes=Barrier(2,timeout=4)
        real_call=tools.ToolRunner.call

        def sync_runner(runner,tool_name,**arguments):
            if tool_name in ('get_triage_summary','scan_external_signals'):
                both_lanes.wait()
            return real_call(runner,tool_name,**arguments)

        with patch.object(tools.ToolRunner,'call',new=sync_runner):
            conversation=self.post('/api/chat',text='今天销售额下降是下雨还是缺料造成的？')
        original=conversation['messages'][-1]['result']
        investigation=original['investigation']
        self.assertEqual(len(investigation['lanes']['external']['topics']),7)
        self.assertEqual({row['lane'] for row in investigation['synthesis']['checks']},{'internal','external'})
        self.assertTrue(any(row['kind']=='refine' for row in investigation['loop_trace']))
        self.assertEqual(investigation['synthesis']['assessment'],'supported')
        self.assertIn('mixed:competitor',investigation['synthesis']['contradiction_refs'])
        self.assertFalse(any(k['id'].endswith('late-note') for topic in
                             investigation['lanes']['external']['topics'].values() for k in topic['context']))

        update=self.post('/api/chat',conversation_id=conversation['thread']['id'],command='reply',
                         case_id=original['case_id'],expected_version=original['version'],type='supply',
                         day=db.TODAY,start=720,end=870,category='鲜果饮品',channel='全部',
                         note='已盘点：鲜果缺料，现场停售')['messages'][-1]
        result=update['result']
        self.assertEqual(update['payload']['task_id'],conversation['messages'][-1]['payload']['task_id'])
        self.assertEqual(result['sales']['snapshot_id'],original['sales']['snapshot_id'])
        self.assertEqual(result['investigation']['synthesis']['assessment'],'multiple_supported')
        self.assertFalse(result['investigation']['synthesis']['causal_amount_identified'])
        self.assertIsNone(result['question'])
        checks=result['investigation']['synthesis']['checks']
        self.assertTrue(all(row['result']['snapshot_id']==result['sales']['snapshot_id'] for row in checks))
        with db.connect() as c:
            stored=c.execute("SELECT payload FROM trace_outbox WHERE kind='chat.diagnosis' ORDER BY rowid DESC").fetchone()
        spans=json.loads(stored[0])['resourceSpans'][0]['scopeSpans'][0]['spans']
        self.assertTrue({'attribution.parallel_collection','attribution.cross_validation',
                         'tool.compare_event_windows'}<={span['name'] for span in spans})
        by_id={span['spanId']:span for span in spans}
        by_name={span['name']:span for span in spans}
        def parent_name(span):
            return by_id[span['parentSpanId']]['name']
        self.assertEqual(parent_name(by_name['main_agent.delegate_attribution']),'chat.diagnosis')
        self.assertEqual(parent_name(by_name['attribution.parallel_collection']),'main_agent.delegate_attribution')
        self.assertEqual(parent_name(by_name['attribution.collect.external']),'attribution.parallel_collection')
        self.assertEqual(parent_name(by_name['tool.scan_external_signals']),'attribution.collect.external')
        self.assertEqual(parent_name(by_name['tool.compare_event_windows']),'attribution.react')
        self.assertNotIn('tool.load_skill',by_name)
        self.assertEqual(parent_name(by_name['main_agent.reply']),'chat.diagnosis')
        for span in spans[1:]:
            ancestor=by_id[span['parentSpanId']]
            self.assertLessEqual(int(ancestor['startTimeUnixNano']),int(span['startTimeUnixNano']))
            self.assertGreaterEqual(int(ancestor['endTimeUnixNano']),int(span['endTimeUnixNano']))
        self.example('内外因交叉核验',before=original['summary'],question=original['question'],
                     after=result['summary'],unchanged_snapshot=result['sales']['snapshot_id'],
                     checks=[{'event':x['event_id'],'lane':x['lane'],'status':x['result']['judgment'],
                              'window':x['result']['active']['window'],'delta_fen':x['result']['active']['delta_fen']}
                             for x in checks])

    def test_model_action_is_restricted_to_options(self):
        from backend.react_agent import AttributionLoop
        observations=[]
        actual_choices=AttributionLoop._branch_choices
        def comparable(controller):
            choices=actual_choices(controller)
            if not controller.selected and len(choices)>1:
                return [choices[0],{**choices[1],'priority':choices[0]['priority']}]
            return choices
        def proposed(slot,context):
            observations.append(context['allowed_actions'])
            return {'status':'ok','output':{'action_id':'unregistered'}}
        with patch.object(AttributionLoop,'_branch_choices',new=comparable), \
             patch('backend.react_agent.invoke',side_effect=proposed):
            result=self.post('/api/cases',question='近一小时销售额为什么下降？',period='hour')
        loop=result['investigation']['loop_trace']
        probes=result['investigation']['branch_probes']
        self.assertEqual(len(probes),3)
        self.assertEqual(len(result['investigation']['selected']),1)
        self.assertIn(result['investigation']['selected'][0]['id'],{probe['id'] for probe in probes})
        procedures=[step['tool'] for step in result['trace']]
        self.assertEqual(procedures.count('probe_attribution_branch'),3)
        self.assertTrue(all(i<procedures.index('split_metric_by_dimension') for i,tool in
                            enumerate(procedures) if tool=='probe_attribution_branch'))
        self.assertEqual(loop[0]['decision']['proposed_action_id'],'unregistered')
        self.assertEqual(loop[0]['decision']['selected_by'],'rules')
        self.assertGreater(len(observations[0]),1)
        self.assertLessEqual(len(observations),2)
        self.assertTrue(any(r['decision']['selected_by']=='mandatory' for r in loop))
        self.assertTrue(all(r['action_id'] in r['allowed_action_ids'] for r in loop))
        self.assertTrue(all(x['status']=='ok' for x in result['trace']))
        self.assertLessEqual(len(result['investigation']['selected']),3)
        self.example('归因循环',summary=result['summary'],rounds=len(loop),actions=[
            {'action':r['action_id'],'decision':r['decision']['selected_by']} for r in loop[:5]],
            stop=result['investigation']['stop_reason'])


if __name__=='__main__':
    unittest.main()
