"""Scope and handoff regressions for the store memory and FAQ integration."""
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path

from backend import db, knowledge_base, server, shop_memory


class ShopMemoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.previous=db.DB
        cls.seed=Path(cls.temp.name)/'seed.sqlite3'
        db.DB=cls.seed
        db.init()
        knowledge_base.validate()
        with db.connect() as c:
            c.execute('PRAGMA wal_checkpoint(TRUNCATE)')

    @classmethod
    def tearDownClass(cls):
        db.DB=cls.previous
        cls.temp.cleanup()

    def setUp(self):
        db.DB=Path(self.temp.name)/(uuid.uuid4().hex+'.sqlite3')
        shutil.copyfile(self.seed,db.DB)

    def post(self,path,**data):
        return server.mutate(path,{'request_id':uuid.uuid4().hex,**data})

    def test_knowledge_and_memory_are_only_added_to_attribution(self):
        saved=self.post('/api/memory',kind='goal',title='鲜果恢复',note='先稳定可售',category='鲜果饮品')
        facts=self.post('/api/chat',text='今天全店净销售额是多少？')
        message=facts['messages'][-1]
        self.assertEqual(message['kind'],'fact_query')
        self.assertNotIn('memory_recall',message['payload']['result'])
        self.assertNotIn('search_business_knowledge',[step['tool'] for step in message['payload']['result']['trace']])
        run=self.post('/api/chat',text='结合之前的经验解释今天鲜果饮品是否因缺料而下跌？')
        diagnosis=run['messages'][-1]['result']
        self.assertIn('operations-availability-service',[row['article_id'] for row in diagnosis['knowledge_matches']])
        self.assertIn(saved['id'],[row['id'] for row in diagnosis['memory_recall']['policies']])
        self.assertIn('search_business_knowledge',[step['tool'] for step in diagnosis['trace']])
        detail=server.get_api('/api/task',{'id':[run['active_task']['id']]})
        self.assertEqual(detail['events'][-1]['payload']['knowledge_refs'],[row['id'] for row in diagnosis['knowledge_matches']])

    def test_facts_require_both_time_overlap_and_same_replay(self):
        first=self.post('/api/cases',period='hour',question='过去一小时鲜果饮品销售额为什么下降？',
                        filters={'category1':'鲜果饮品'})
        changed=self.post('/api/case/reply',case_id=first['case_id'],expected_version=1,day=db.TODAY,
                          type='supply',category='鲜果饮品',channel='全部',start=800,end=850,note='葡萄缺料')
        old_id=changed['memory_recall']['facts'][0]['id']
        corrected=self.post('/api/case/reply',case_id=first['case_id'],expected_version=2,day=db.TODAY,
                            type='supply_clear',category='鲜果饮品',channel='全部',start=800,end=850,note='核对后正常可售')
        self.assertNotIn(old_id,[item['id'] for item in corrected['memory_recall']['facts']])
        history=server.get_api('/api/memory/versions',{'id':[old_id]})
        self.assertEqual([row['status'] for row in history],['retracted','active'])
        with db.connect() as c:
            self.assertFalse(shop_memory.recall(c,'normal','attribution',period='today',minute=870)['facts'])
            self.assertFalse(shop_memory.recall(c,'supply','attribution',period='today',minute=830)['facts'])

    def test_followup_completion_and_tomorrow_lookup(self):
        saved=self.post('/api/memory',kind='followup',title='复查鲜果',note='观察复售窗口',
                        due_day='2026-12-03',due_time='16:00',verify_metric='净销售额与退款')
        before=self.post('/api/daily',period='today')
        self.assertEqual([item['id'] for item in before['store_followups']],[saved['id']])
        self.post('/api/memory',id=saved['id'],expected_version=1,status='completed',outcome='复售后已复查订单与退款')
        after=self.post('/api/daily',period='today')
        self.assertEqual(after['store_followups'],[])
        versions=server.get_api('/api/memory/versions',{'id':[saved['id']]})
        self.assertEqual([row['version'] for row in versions],[2,1])

    def test_same_scope_experiences_group_without_losing_sources(self):
        a=self.post('/api/cases',period='today',question='今天鲜果饮品为什么下降？',filters={'category1':'鲜果饮品'})
        b=self.post('/api/cases',period='today',question='鲜果饮品今天为什么下降？',filters={'category1':'鲜果饮品'})
        with db.connect() as c:
            selected=shop_memory.recall_experiences(c,'supply',filters={'category1':'鲜果饮品'})
            self.assertEqual(len(selected),1)
            sources={selected[0]['source_id'],*(item['id'] for item in selected[0]['related_case_refs'])}
            self.assertEqual(sources,{a['case_id'],b['case_id']})
            self.assertEqual(shop_memory.recall_experiences(c,'supply',filters={'category1':'原叶茶'}),[])
