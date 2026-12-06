"""Run: python -m unittest discover -s tests -v. Uses an isolated temporary database."""
import json, shutil, tempfile, unittest, uuid
from pathlib import Path
from unittest.mock import patch
from backend import db, tools, agent, server
from backend.skills import install_skills, CATALOG
from backend.model_gateway import invoke, validate_model_output

class ProductTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.previous=db.DB
        cls.seed=Path(cls.temp.name)/'seed.sqlite3';db.DB=cls.seed
        db.init();install_skills()
        c=db.connect();c.execute('PRAGMA wal_checkpoint(TRUNCATE)');c.close()
    @classmethod
    def tearDownClass(cls):
        db.DB=cls.previous;cls.temp.cleanup()
    def setUp(self):
        db.DB=Path(self.temp.name)/(uuid.uuid4().hex+'.sqlite3');shutil.copyfile(self.seed,db.DB)
    def post(self,path,**data):return server.mutate(path,{'request_id':uuid.uuid4().hex,**data})
    def scenario(self,name):self.post('/api/control',scenario=name)
    def create(self,**extra):return self.post('/api/cases',question='今天销售额为什么下降？',period='hour',**extra)
    def reply(self,r,typ,**extra):
        return self.post('/api/case/reply',case_id=r['case_id'],expected_version=r['version'],type=typ,day=db.TODAY,start=720,end=960,category='鲜果饮品',channel='全部',note='测试店主确认 '+typ,**extra)

    def test_all_scenarios_periods_reconcile_every_dimension(self):
        with db.connect() as c:
            for sc in db.SCENARIOS:
                for p in tools.PERIODS:
                    s=tools.query_sales(c,sc,p)
                    for dim,rows in s['dimensions'].items():
                        with self.subTest(sc=sc,period=p,dimension=dim):
                            self.assertEqual(sum(r['actual'] for r in rows),s['actual'])
                            self.assertEqual(sum(r['baseline'] for r in rows),s['baseline'])
                            self.assertEqual(sum(r['delta'] for r in rows),s['delta'])
                            if rows and rows[0]['score'] is not None:self.assertAlmostEqual(sum(r['score'] for r in rows),1)
                    if s['decomposition']:self.assertAlmostEqual(sum(s['decomposition'].values()),s['delta'])

    def test_line_amount_and_refund_integrity(self):
        with db.connect() as c:
            bad=c.execute('SELECT o.id FROM orders o JOIN lines l ON l.order_id=o.id GROUP BY o.id HAVING o.paid!=SUM(l.paid)').fetchall()
            self.assertEqual(bad,[])
            self.assertFalse(c.execute('SELECT l.id FROM lines l JOIN refunds r ON r.line_id=l.id GROUP BY l.id HAVING SUM(r.amount)>l.paid').fetchall())

    def test_polls_cover_scenarios_and_keep_stable_simple(self):
        with db.connect() as c:
            expected={'normal':'stable','stale':'unavailable','promotion':'high','supply':'low','demand':'low','channel':'low','price':'low','service':'low','mixed':'low'}
            for sc,status in expected.items():
                r=agent.poll(c,sc,'test:'+sc);self.assertEqual(r['status'],status,sc)
                if status=='stable':self.assertEqual(r['title'],'平稳');self.assertEqual(r['groups'],[])

    def test_watermark_and_no_future_transactions(self):
        with db.connect() as c:
            s=tools.query_sales(c,'stale');self.assertEqual(s['quality'],'delayed')
            rows=tools.ledger(c,'normal',[db.TODAY],480,870,870,'today')
            self.assertTrue(all(r['minute']<870 and r['available_minute']<=870 for r in rows))
            self.assertTrue(all(r['refund']<=r['line_paid'] for r in rows))
            self.assertIsNone(tools.query_sales(c,'normal',minute=480)['pct'])

    def test_footfall_forecast_board_matches_chat_at_replay_cutoff(self):
        self.post('/api/control',scenario='promotion',minute=987)
        before=server.get_api('/api/dashboard',{})['footfall']
        self.assertEqual(before['window'],[987,1047])
        self.assertEqual(len(before['sample_days']),8)
        self.assertEqual(sum(slot['expected'] for slot in before['segments']),before['expected'])
        self.assertEqual(before['recent']['window'],[915,975])
        self.assertTrue(any(item['kind']=='district' for item in before['hints']))
        with db.connect() as c:
            c.execute("""UPDATE footfall_counts SET entry_count=99999
                WHERE scenario='promotion' AND day=? AND available_minute>987""",(db.TODAY,))
            c.execute("""UPDATE external_snapshots SET published_at=? WHERE id=?""",
                      (db.TODAY+'T16:28:00+08:00',f'ext:promotion:{db.TODAY}:district'))
        after=server.get_api('/api/dashboard',{})['footfall']
        self.assertFalse(any(item['kind']=='district' for item in after['hints']))
        self.assertEqual(after['expected'],before['expected'])
        thread=self.post('/api/chat/new')['thread']['id']
        message=self.post('/api/chat',conversation_id=thread,
                          text='未来一小时预计有多少到店客流？')['messages'][-1]
        self.assertEqual(message['kind'],'fact_query')
        self.assertEqual(message['payload']['result']['data'],after)

    def test_footfall_forecast_clips_at_close_and_handles_missing_data(self):
        self.post('/api/control',scenario='stale',minute=1313)
        forecast=server.get_api('/api/dashboard',{})['footfall']
        self.assertEqual(forecast['window'],[1313,1320])
        self.assertIsNone(forecast['recent'])
        self.assertEqual(forecast['adjustment_pct'],0)
        self.post('/api/control',minute=1320)
        self.assertEqual(server.get_api('/api/dashboard',{})['footfall']['status'],'closed')
        self.post('/api/control',minute=870)
        with db.connect() as c:
            c.execute("DELETE FROM footfall_counts WHERE scenario='base'")
        self.assertEqual(server.get_api('/api/dashboard',{})['footfall']['status'],'insufficient_history')

    def test_merchandising_board_attributes_only_visible_offer_lines(self):
        self.post('/api/control',scenario='promotion',minute=870)
        board=server.get_api('/api/dashboard',{})['merchandising']
        launch=board['launches']['rows'][0]
        offer=board['promotions']['rows'][0]
        self.assertEqual(launch['net_fen'],sum(bucket['net_fen'] for bucket in launch['trend']))
        self.assertEqual(offer['elapsed_goal_orders'],offer['goal_orders']/2)
        self.assertEqual(offer['elapsed_goal_net_fen'],offer['goal_net_fen']/2)
        with db.connect() as c:
            available={row['line_id']:row for row in tools.ledger(c,'promotion',[db.TODAY],720,870,870,'today')}
            links=[row for row in c.execute('SELECT * FROM offer_lines WHERE offer_id=?',(offer['id'],))
                   if row['line_id'] in available]
            self.assertEqual(offer['discount_fen'],sum(row['merchant_discount_fen'] for row in links))
            self.assertEqual(offer['orders'],len({available[row['line_id']]['id'] for row in links}))
            self.assertTrue(all(not c.execute('SELECT 1 FROM offer_runs WHERE day=?',(row['day'],)).fetchone()
                                for row in offer['control']))
        self.post('/api/control',scenario='stale')
        stale=server.get_api('/api/dashboard',{})['merchandising']
        self.assertEqual(stale['promotions']['rows'][0]['status'],'partial')
        self.assertIsNone(stale['promotions']['rows'][0]['compare_pct'])

    def test_merchandising_specialists_route_and_produce_a_review(self):
        self.scenario('promotion')
        thread=self.post('/api/chat/new')['thread']['id']
        message=self.post('/api/chat',conversation_id=thread,text='复盘近28天新品和优惠活动效果，有哪些下一步建议？')['messages'][-1]
        self.assertEqual(message['kind'],'diagnosis')
        result=message['result']
        review=result['merchandising']
        self.assertEqual(len(review['launches']['rows']),2)
        self.assertGreaterEqual(review['promotions']['finished'],3)
        self.assertTrue({'launch-review','promotion-review'}<=set(result['skills']))
        calls={entry['tool'] for entry in result['trace']}
        self.assertTrue({'get_launch_performance','get_promotion_review'}<=calls)
        skills={action['skill'] for action in result['actions']}
        self.assertTrue({'launch-review','promotion-review'}<=skills)

    def test_external_feed_respects_publication_window_and_reuses_evidence(self):
        self.post('/api/control',scenario='normal',minute=870)
        feed=server.get_api('/api/external/feed',{})
        ids={item['id'] for item in feed['items']}
        self.assertEqual({item['kind'] for item in feed['items']},set(feed['categories']))
        self.assertNotIn('wind:normal:late-note',ids)
        self.assertNotIn('wind:normal:budget',ids)
        self.assertIn('wind:normal:budget',{item['id'] for item in server.get_api('/api/external/feed',{'days':['30']})['items']})
        self.assertTrue(all(item['available_at']<=db.TODAY+'T14:30:00+08:00' for item in feed['items']))
        item=next(row for row in feed['items'] if row['id']=='wind:normal:market')
        thread=self.post('/api/chat/new')['thread']['id']
        first=self.post('/api/chat',conversation_id=thread,command='external_brief',text='市集前怎么准备？',
                        context={'external_id':item['id']})['messages'][-1]
        self.assertEqual(first['payload']['result']['data'],item)
        follow=self.post('/api/chat',conversation_id=thread,command='diagnose',period='today',
                         text='核查市集对销售额的关系',source_task_id=first['payload']['task_id'],
                         context={'external_id':item['id'],'as_of':870,'filters':{}})['messages'][-1]
        self.assertTrue(follow['result']['external_context']['future'])
        self.assertFalse(follow['result']['external_context']['overlap'])
        self.assertIn('get_external_evidence',{entry['tool'] for entry in follow['result']['trace']})
        self.post('/api/control',minute=950)
        self.assertIn('wind:normal:late-note',{row['id'] for row in server.get_api('/api/external/feed',{})['items']})

    def test_public_wind_sources_are_independent_of_sales_replay(self):
        public=server.get_api('/api/external/feed',{'mode':['public']})
        self.assertIn('观畴园',public['shop']['name'])
        self.assertEqual(public['mode'],'public')
        self.assertTrue(all(row['source_url'].startswith('https://') for row in public['items']))
        self.assertTrue({'image','video','bars'}<={row['media']['type'] for row in public['items'] if 'media' in row})
        self.post('/api/control',scenario='stale',minute=480)
        self.assertEqual(public,server.get_api('/api/external/feed',{'mode':['public']}))
        thread=self.post('/api/chat/new',scope='public')['thread']['id']
        public_id='public:mixue-chain'
        response=self.post('/api/chat',conversation_id=thread,command='external_brief',
                           text='了解供应链',scope='public',context={'external_id':public_id})['messages'][-1]
        self.assertEqual(response['payload']['result']['source_refs'],[public_id])
        self.assertEqual(response['payload']['result']['data']['origin'],'public')
        self.assertEqual(server.get_api('/api/conversations',{}) ,[])
        self.assertIn(thread,{item['id'] for item in server.get_api('/api/conversations',{'scope':['public']})})
        with self.assertRaises(ValueError):
            self.post('/api/chat',conversation_id=thread,command='diagnose',period='today',
                      text='供应链消息是否影响门店销售额',context={'external_id':public_id})

    def test_baseline_shared_across_filtered_dimensions(self):
        with db.connect() as c:
            all=tools.query_sales(c,'supply','today')
            sliced=tools.query_sales(c,'supply','today',{'category1':'鲜果饮品'})
            self.assertEqual(all['baseline_dates'],sliced['baseline_dates'])
            row=next(r for r in all['dimensions']['category1'] if r['name']=='鲜果饮品')
            self.assertEqual(row['delta'],sliced['delta'])

    def test_every_dimension_can_drill_to_its_exact_slice(self):
        with db.connect() as c:
            all=tools.query_sales(c,'supply','hour')
            for dim,rows in all['dimensions'].items():
                for r in rows[:2]:
                    s=tools.query_sales(c,'supply','hour',{dim:r['name']})
                    self.assertEqual(s['actual'],r['actual'],(dim,r['name']))
                    self.assertEqual(s['baseline'],r['baseline'],(dim,r['name']))

    def test_idempotent_write_and_poll(self):
        request={'request_id':'repeat_123'}
        a=server.mutate('/api/poll',request);b=server.mutate('/api/poll',request)
        self.assertEqual(a['id'],b['id'])
        with db.connect() as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM runs WHERE kind='poll'").fetchone()[0],1)

    def test_scope_clarification_resumes_same_case(self):
        a=self.post('/api/cases',question='最近生意差了');self.assertEqual(a['status'],'awaiting_scope')
        b=self.post('/api/case/reply',case_id=a['case_id'],expected_version=1,period='week')
        self.assertEqual(b['case_id'],a['case_id']);self.assertEqual(b['version'],2);self.assertEqual(b['sales']['period'],'week')

    def test_supply_confirmation_then_correction_preserves_history(self):
        a=self.create();self.assertEqual(a['status'],'awaiting_input')
        b=self.reply(a,'supply');self.assertEqual(b['status'],'completed');self.assertTrue(any(x['skill']=='supply' and x['status']=='supported' for x in b['candidates']))
        self.assertFalse(any(m['source_id']==a['case_id'] for m in b['memory_matches']['rows']))
        c=self.reply(b,'supply_clear');self.assertFalse(any(x['skill']=='supply' and x['status']=='supported' for x in c['candidates']))
        self.assertIsNone(c['question'])
        case=server.get_api('/api/case',{'id':[a['case_id']]});self.assertEqual(len(case['revisions']),3)
        self.assertTrue(any(x['status']=='review' for x in case['actions']))

    def test_unknown_does_not_become_proof_of_normality(self):
        a=self.create();b=self.reply(a,'unknown');self.assertIsNone(b['question'])
        self.assertTrue(any(x['status']=='hypothesis' and x['skill']=='supply' for x in b['candidates']))

    def test_future_competitor_is_refuted(self):
        a=self.create()
        x=next(x for x in a['candidates'] if '竞品' in x['fact']);self.assertEqual(x['status'],'refuted')

    def test_mixed_causes_and_peers_are_not_causal_proof(self):
        self.scenario('mixed');a=self.create();b=self.reply(a,'supply')
        self.assertTrue({'supply','external-demand'}<={x['skill'] for x in b['candidates'] if x['status']=='supported'})
        self.assertTrue(any('商圈' in x['fact'] and x['status']=='hypothesis' for x in b['candidates']))

    def test_daily_workflow_and_owner_fact_close_feedback_step(self):
        self.post('/api/daily/schedule',model_enabled=False)
        conversation=self.post('/api/chat/new')['thread']['id']
        a=self.post('/api/chat',command='daily',period='today',conversation_id=conversation)['messages'][-1]['result']
        self.assertEqual(a['status'],'provisional')
        self.assertEqual(a['forecast']['status'],'unavailable')
        b=self.post('/api/chat',command='daily_reply',conversation_id=conversation,report_id=a['id'],
                    expected_version=1,answer=a['options'][0],note='补货时间已核对')['messages'][-1]['result']
        self.assertEqual(b['version'],2)
        self.assertEqual(b['sales'],a['sales'])
        self.assertEqual(b['owner_answer']['answer'],a['options'][0])

    def test_diagnosis_freezes_shared_snapshot_and_bounds_alternating_branches(self):
        original=self.create()
        graph=original['investigation']['graph']
        by_id={node['id']:node for node in graph}
        self.assertLessEqual(len(original['investigation']['selected']),3)
        self.assertTrue(original['investigation']['unexplored'])
        self.assertTrue(any(n['type']=='horizontal' and n['parent_id']
                            and by_id[n['parent_id']]['type']=='vertical' for n in graph))
        self.assertAlmostEqual(sum(r['effect'] for r in original['factor_decomposition']['components']),
                               original['sales']['delta'])
        self.assertTrue(all(t['status']=='ok' for t in original['trace']))
        with db.connect() as c:
            c.execute("UPDATE lines SET paid=paid+100 WHERE order_id IN (SELECT id FROM orders WHERE scenario='supply')")
        revised=self.reply(original,'supply')
        self.assertEqual(revised['sales']['snapshot_id'],original['sales']['snapshot_id'])
        self.assertEqual(revised['sales']['actual'],original['sales']['actual'])
        self.assertEqual(revised['sales']['baseline_dates'],original['sales']['baseline_dates'])

    def test_unregistered_branch_from_model_cannot_override_tool_scope(self):
        with patch('backend.react_agent.invoke',return_value={'status':'ok','output':{'branch_ids':['unknown']}}):
            result=self.create()
        self.assertEqual(result['investigation']['routing']['selected_by'],'rules')
        self.assertTrue(result['investigation']['selected'])

    def test_shared_order_factor_and_non_additive_multi_item_orders(self):
        result=self.create()
        with db.connect() as c:
            case=dict(c.execute('SELECT * FROM cases WHERE id=?',(result['case_id'],)).fetchone())
            runner=tools.ToolRunner(c,case['scenario'],case['as_of'],case=case)
            runner.call('get_analysis_context')
            channel=runner.call('split_metric_by_dimension',node={},dimension='channel',metric='paid_orders_effect')
            self.assertEqual(channel['edge'],'additive')
            self.assertEqual(channel['reconciliation_error'],0)
            self.assertAlmostEqual(sum(r['delta'] for r in channel['rows']),channel['parent_delta'])
            product=runner.call('split_metric_by_dimension',node={},dimension='product',metric='paid_orders')
            self.assertEqual(product['edge'],'association')
            self.assertIsNone(product['reconciliation_error'])
            self.assertTrue(all(r['share'] is None for r in product['rows']))
            for formula in ('net-sales-v1','paid-sales-order-ticket-v1','ticket-items-price-v1',
                            'average-price-mix-v1','refund-count-amount-v1'):
                split=runner.call('decompose_metric',node={},formula=formula)
                self.assertEqual(split['reconciliation_error'],0,formula)
                self.assertAlmostEqual(sum(r['effect'] for r in split['components']),split['delta'],places=7)

    def test_specialist_paths_keep_partial_evidence_separate(self):
        self.scenario('promotion')
        ads=self.post('/api/cases',question='今天广告与老客复购如何影响销售额？',period='today')
        self.assertEqual(ads['ads']['metric'],'platform_attributed_voucher_sales')
        links=ads['ads']['store_links']
        self.assertEqual(links['status'],'partial')
        self.assertGreater(links['linked_orders'],0)
        self.assertLess(links['linked_orders'],links['eligible_store_orders'])
        self.assertIn('customer-retention',ads['skills'])
        self.assertTrue(any(r['tool']=='get_customer_cohorts' for r in ads['trace']))
        self.scenario('service')
        service=self.post('/api/cases',question='出杯慢和退款影响销售额吗？',period='today')
        profile=next(x['result'] for x in service['trace'] if x['tool']=='get_fulfillment_experience')
        self.assertGreater(profile['current']['wait_p90_minutes'],profile['baseline']['wait_p90_minutes'])
        self.assertLess(profile['current']['coverage'],1)
        self.assertIn('未支付取消与流失',profile['missing'])

    def test_action_comparison_requires_a_complete_post_action_window(self):
        result=self.reply(self.create(),'supply')
        action=server.get_api('/api/case',{'id':[result['case_id']]})['actions'][0]
        self.post('/api/action',id=action['id'],status='done',note='恢复可售')
        self.assertEqual(self.post('/api/action/compare',id=action['id'],minutes=30)['status'],'awaiting_window')
        self.post('/api/control',minute=905)
        comparison=self.post('/api/action/compare',id=action['id'],minutes=30)
        self.assertEqual(comparison['status'],'ok')
        self.assertEqual(comparison['after_window'],[870,900])

    def test_ads_and_historical_funnel_do_not_mix_periods(self):
        with db.connect() as c:
            for period in tools.PERIODS:
                a=tools.ad_performance(c,'promotion',period=period)
                self.assertFalse(a['mapped_to_store']);self.assertEqual(a['period'],period)
            self.assertEqual(tools.funnel(c,'promotion','yesterday')['status'],'unmatched')
            a=tools.ad_performance(c,'promotion');self.assertTrue(all(r['ctr'] is not None for r in a['groups']['creative']))

    def test_missing_data_and_tool_failure_preserve_safe_result(self):
        self.scenario('stale');a=self.create();self.assertEqual(a['status'],'data_blocked');self.assertEqual(a['actions'],[])
        self.scenario('supply')
        with patch('backend.tools.get_events',side_effect=RuntimeError('模拟工具失败')):
            b=self.create();self.assertEqual(b['status'],'awaiting_input');self.assertTrue(any(t['status']=='failed' for t in b['trace']))

    def test_actions_and_memory_are_persistent_and_version_checked(self):
        a=self.create();b=self.reply(a,'supply');case=server.get_api('/api/case',{'id':[a['case_id']]})
        act=next(x for x in case['actions'] if x['revision']==2)
        self.post('/api/action',id=act['id'],status='done',note='已恢复可售，等待下一完整窗口核查')
        mem=next(x for x in server.get_api('/api/memories',{}) if x['source_id']==a['case_id'])
        self.post('/api/memory',id=mem['id'],expected_version=mem['version'],status='verified',valid_until='2026-12-20',note='已核对来源和适用条件')
        with self.assertRaises(ValueError):self.post('/api/memory',id=mem['id'],expected_version=mem['version'],status='archived')
        new=self.post('/api/case/recheck',case_id=a['case_id'])
        latest=next(x for x in server.get_api('/api/memories',{}) if x['id']==mem['id'])
        self.assertGreater(latest['version'],mem['version']+1);self.assertEqual(latest['status'],'tentative')

    def test_memory_expiry_symptom_and_retraction_filters(self):
        a=self.create();self.reply(a,'supply')
        with db.connect() as c:
            c.execute("UPDATE memories SET valid_until='2026-12-01'")
            self.assertEqual(tools.memories(c,'supply','drop')['rows'],[])
            c.execute("UPDATE memories SET valid_until='2026-12-31',symptom='growth'")
            self.assertEqual(tools.memories(c,'supply','drop')['rows'],[])
            c.execute("UPDATE memories SET symptom='drop',status='retracted'")
            self.assertEqual(tools.memories(c,'supply','drop')['rows'],[])

    def test_model_placeholder_and_references_are_guarded(self):
        self.assertIsNone(invoke('planner',{})['output'])
        with self.assertRaises(ValueError):validate_model_output({'evidence_ids':['invented']},[],[])
        with self.assertRaises(ValueError):validate_model_output({'numeric_field_refs':['invented']},[],[])
        with db.connect() as c:
            runner=tools.ToolRunner(c,'supply',870)
            for sk in CATALOG:self.assertTrue(runner.call('load_skill',name=sk['name'])['instructions'])

    def test_invalid_facts_and_concurrent_case_reply_are_rejected(self):
        a=self.create();self.reply(a,'supply')
        with self.assertRaises(ValueError):self.reply(a,'supply_clear')
        with self.assertRaises(ValueError):self.post('/api/fact',type='supply',start=900,end=960,note='尚未发生')
        with self.assertRaises(ValueError):self.post('/api/fact',type='supply',start=800,end=700,note='错误时段')

    def test_conversation_keeps_daily_diagnosis_and_memory_in_one_thread(self):
        t=self.post('/api/chat/new');id=t['thread']['id']
        a=self.post('/api/chat',conversation_id=id,text='帮我整理今日晚报',command='ask')
        self.assertEqual(a['messages'][-1]['kind'],'daily')
        b=self.post('/api/chat',conversation_id=id,text='最近生意差了',command='ask')
        r=b['messages'][-1]['result'];self.assertEqual(r['status'],'awaiting_scope')
        c=self.post('/api/chat',conversation_id=id,text='近一小时',command='ask')
        m=c['messages'][-1];self.assertEqual(m['result']['case_id'],r['case_id'])
        d=self.post('/api/chat',conversation_id=id,text='确认这个时段缺料',command='reply',case_id=r['case_id'],expected_version=2,type='supply',day=db.TODAY,start=810,end=870,category='鲜果饮品',channel='全部',note='这个小时确实缺料')
        self.assertEqual(d['messages'][-1]['result']['status'],'completed')
        e=self.post('/api/chat',conversation_id=id,text='查看以前的经验',command='ask')
        self.assertEqual(e['messages'][-1]['kind'],'memory');self.assertEqual(e['thread']['id'],id)
        self.assertEqual(server.get_api('/api/conversation',{'id':[id]})['messages'][-1]['id'],e['messages'][-1]['id'])

    def test_chat_context_preserves_slice_and_observation_time(self):
        t=self.post('/api/chat/new')
        a=self.post('/api/chat',conversation_id=t['thread']['id'],command='diagnose',text='这类商品为什么下降',context={'period':'hour','filters':{'category2':'葡萄果茶'},'as_of':855})
        m=a['messages'][-1];self.assertEqual(m['case']['as_of'],855)
        self.assertEqual(m['result']['sales']['filters'],{'category2':'葡萄果茶'})
        self.assertEqual([r['name'] for r in m['result']['sales']['dimensions']['category2']],['葡萄果茶'])

    def test_proactive_chat_dedupes_repeated_signal(self):
        with db.connect() as c:
            agent.poll(c,'supply','one');agent.poll(c,'supply','two')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM messages WHERE kind='poll'").fetchone()[0],1)
            db.set_setting(c,'minute',885);agent.poll(c,'supply','three')
            self.assertEqual(c.execute("SELECT COUNT(*) FROM messages WHERE kind='poll'").fetchone()[0],1)

    def test_chat_rejects_old_reply_and_idempotently_retries(self):
        t=self.post('/api/chat/new');id=t['thread']['id'];req={'request_id':'chat_retry_001','conversation_id':id,'command':'diagnose','period':'hour','text':'销售额怎么了'}
        a=server.mutate('/api/chat',req);b=server.mutate('/api/chat',req)
        self.assertEqual(len(a['messages']),len(b['messages']))
        r=a['messages'][-1]['result'];self.post('/api/chat',conversation_id=id,command='recheck',case_id=r['case_id'])
        with self.assertRaises(ValueError):self.post('/api/chat',conversation_id=id,command='reply',case_id=r['case_id'],expected_version=1,type='unknown',note='记不清')

    def test_product_scope_does_not_ask_about_unrelated_fruit_supply(self):
        a=self.create(filters={'product':'茉莉奶绿'})
        self.assertFalse(any(x['skill']=='supply' for x in a['candidates']))

    def test_optional_planner_only_dispatches_registered_read_tools(self):
        from backend.model_gateway import plan_tools
        with db.connect() as c:
            runner=tools.ToolRunner(c,'supply',870)
            with patch('backend.model_gateway.invoke',return_value={'status':'configured','output':{'tool':'delete_orders','arguments':{}}}):
                self.assertEqual(plan_tools({},runner)['status'],'rejected_tool')
            with patch('backend.model_gateway.invoke',return_value={'status':'configured','output':{'tool':'query_sales','arguments':{'period':'hour'}}}):
                self.assertEqual(plan_tools({},runner)['status'],'duplicate_call')
                self.assertEqual(len(runner.trace),1)

    def test_record_note_in_chat_requests_scope_instead_of_inventing_it(self):
        t=self.post('/api/chat/new')
        a=self.post('/api/chat',conversation_id=t['thread']['id'],command='ask',text='记住：今天葡萄原料供应不足')
        self.assertEqual(a['messages'][-1]['kind'],'fact_draft')
        with db.connect() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM onsite').fetchone()[0],0)

    def test_proactive_scan_preserves_revenue_units_recipe_and_ad_boundaries(self):
        self.scenario('promotion');r=self.post('/api/poll')
        kinds={e['kind'] for e in r['scanner']['candidates']}
        self.assertTrue({'product_growth','category_growth','ingredient_velocity','ad_plan_surge'}<=kinds)
        product=next(e for e in r['scanner']['candidates'] if e['kind']=='product_growth')
        self.assertGreater(product['metric']['delta_fen'],0)
        self.assertGreater(product['metric']['sold_units'],0)
        ingredient=next(e for e in r['scanner']['candidates'] if e['kind']=='ingredient_velocity')
        self.assertIsNone(ingredient['metric']['inventory_on_hand'])
        self.assertEqual(ingredient['claim_level'],'estimated_usage')
        self.assertFalse(ingredient['operation_offer']['execution_available'])
        self.assertTrue(ingredient['operation_offer']['requires_owner_confirmation'])
        ad=next(e for e in r['scanner']['candidates'] if e['kind']=='ad_plan_surge')
        self.assertFalse(ad['metric']['mapped_to_store'])
        self.assertEqual(ad['metric']['cutoff_minute'],840)

    def test_proactive_decline_points_to_sales_slice_and_asks_for_store_fact(self):
        with db.connect() as c:r=agent.poll(c,'supply','decline_scan')
        self.assertTrue({'product_decline','category_decline'}<={e['kind'] for e in r['scanner']['candidates']})
        self.assertTrue(r['main_agent_trace']['delivered'])
        self.assertIn('下降',r['main_agent_trace']['rendered']['title'])
        self.assertIn('正常可售',r['main_agent_trace']['rendered']['question'])
        self.assertTrue(all(e['metric']['delta_fen']<0 for e in r['scanner']['candidates'] if e['kind'].endswith('decline')))

    def test_proactive_main_selection_rendering_and_trace_are_queryable(self):
        self.scenario('promotion')
        with patch('backend.model_gateway.invoke',return_value={'status':'not_configured','output':None}):
            first=self.post('/api/poll')
        main=first['main_agent_trace']
        self.assertTrue(main['delivered'])
        self.assertTrue(main['selected_event_ids'])
        self.assertIn('销售额',main['rendered']['title'])
        self.assertTrue(main['rendered']['body'])
        self.assertTrue(main['rendered']['question'])
        self.assertTrue(main['rendered']['operation_offers'])
        self.assertEqual(main['model']['status'],'not_configured')
        second=self.post('/api/poll')
        self.assertFalse(second['main_agent_trace']['delivered'])
        self.assertTrue(any('冷却' in x['reason'] for x in second['main_agent_trace']['rejected']))
        rows=server.get_api('/api/proactive/runs',{})
        self.assertEqual(rows[0]['id'],second['id'])
        self.assertEqual(server.get_api('/api/proactive/run',{'id':[first['id']]})['id'],first['id'])
        self.assertGreater(len(first['trace']),1)

    def test_proactive_unchanged_facts_do_not_realert_after_cooldown(self):
        self.scenario('promotion');first=self.post('/api/poll')
        with db.connect() as c:
            c.execute("UPDATE messages SET created_at='2026-12-01T00:00:00+08:00' WHERE id=?",
                      (first['main_agent_trace']['message_id'],))
        second=self.post('/api/poll')
        self.assertFalse(second['main_agent_trace']['delivered'])
        self.assertTrue(any('事实数据未更新' in x['reason'] for x in second['main_agent_trace']['rejected']))

    def test_proactive_stable_and_delayed_do_not_invent_business_events(self):
        with db.connect() as c:
            normal=agent.poll(c,'normal','normal_scan')
            delayed=agent.poll(c,'stale','stale_scan')
            self.assertEqual(normal['scanner']['candidates'],[])
            self.assertEqual(delayed['scanner']['candidates'],[])
            self.assertFalse(normal['main_agent_trace']['delivered'])

    def test_board_refresh_has_no_proactive_side_effects(self):
        self.scenario('promotion')
        config=self.post('/api/proactive/settings',enabled=True,interval_minutes=15)
        with patch('backend.agent.prepare_proactive_scan',side_effect=AssertionError('dashboard started a scan')), \
             patch('backend.chat.publish_poll',side_effect=AssertionError('dashboard dispatched a message')):
            today=server.get_api('/api/dashboard',{'period':['today']})
            recent=server.get_api('/api/dashboard',{'period':['hour']})
        self.assertEqual(today['live_summary'],recent['live_summary'])
        self.assertEqual(recent['snapshot']['as_of'],recent['sales']['scope']['as_of'])
        self.assertEqual(today['footfall']['as_of'],today['snapshot']['as_of'])
        self.assertNotIn('poll',today)
        self.assertEqual(server.get_api('/api/proactive/settings',{}),config)
        self.assertFalse(server.get_api('/api/proactive/runs',{}))
        self.assertFalse(server.get_api('/api/conversations',{}))

    def test_dashboard_trend_uses_five_minute_counter_watermarks(self):
        self.post('/api/control',scenario='promotion',minute=870)
        board=server.get_api('/api/dashboard',{'period':['hour']})
        trend=board['trends']['footfall']
        self.assertEqual(trend['window'],[810,870])
        self.assertEqual([row['start'] for row in trend['segments']],list(range(810,870,5)))
        self.assertTrue(all(row['baseline'] is not None for row in trend['segments']))
        self.assertIsNone(trend['segments'][-1]['actual'])
        with db.connect() as c:
            count=c.execute("""SELECT entry_count FROM footfall_counts
                WHERE scenario='promotion' AND day=? AND start_minute=810""",(db.TODAY,)).fetchone()[0]
        self.assertEqual(sum(row['actual'] for row in trend['segments'][:3]),count)
        self.assertEqual(board['trends']['sales']['scope']['start'],480)
        self.post('/api/control',minute=872)
        newer=server.get_api('/api/dashboard',{})['trends']['footfall']
        self.assertIsNotNone(newer['segments'][-1]['actual'])
        self.post('/api/control',scenario='stale',minute=870)
        stale=server.get_api('/api/dashboard',{})['trends']['footfall']
        self.assertTrue(all(row['actual'] is None for row in stale['segments'] if row['end']>825))

    def test_dashboard_names_offer_only_when_window_has_linked_growth(self):
        self.post('/api/control',scenario='promotion',minute=870)
        summary=server.get_api('/api/dashboard',{})['live_summary']
        self.assertEqual(summary['offer']['name'],'午后双杯优惠')
        self.assertGreater(summary['offer']['orders'],0)
        self.assertGreater(summary['offer']['scope_change_fen'],0)
        self.assertIn('推测「午后双杯优惠」拉动增长',summary['action'])
        with db.connect() as c:
            c.execute('UPDATE offer_runs SET known_minute=871 WHERE id=?',(summary['offer']['id'],))
        without_offer=server.get_api('/api/dashboard',{})['live_summary']
        self.assertEqual(without_offer['status'],'high')
        self.assertNotIn('offer',without_offer)

    def test_scheduled_scan_records_candidates_and_dispatches_independently(self):
        self.scenario('promotion')
        self.post('/api/proactive/settings',enabled=True,interval_minutes=15)
        with db.connect() as c:
            db.set_setting(c,'poll_due_at',1)
            result=server.scheduled_proactive(c)
            self.assertTrue(result['scanner']['candidates'])
            self.assertTrue(result['main_agent_trace']['delivered'])
            self.assertIsNone(server.scheduled_proactive(c))
        runs=server.get_api('/api/proactive/runs',{})
        self.assertEqual([run['id'] for run in runs],[result['id']])
        config=server.get_api('/api/proactive/settings',{})
        board=server.get_api('/api/dashboard',{})
        self.assertNotIn('main_agent_trace',board)
        self.assertEqual(server.get_api('/api/proactive/settings',{}),config)

    def test_existing_database_receives_recipe_table_without_reseeding_orders(self):
        with db.connect() as c:
            before=c.execute('SELECT COUNT(*) FROM orders').fetchone()[0]
            c.execute('DELETE FROM recipe_ingredients')
        db.init()
        with db.connect() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],before)
            self.assertGreater(c.execute('SELECT COUNT(*) FROM recipe_ingredients').fetchone()[0],20)
        state=server.get_api('/api/state',{})
        self.assertFalse(state['auto'])
        self.assertEqual(state['poll_interval_minutes'],15)

if __name__=='__main__':unittest.main()
