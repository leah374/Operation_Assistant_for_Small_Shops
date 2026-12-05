"""A small smoke check for durable task traces and OTLP delivery."""
import json
import os
import shutil
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from backend import db, server, observability


class LangfuseSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_db = db.DB
        cls.old_model = os.environ.get('TEA_AGENT_MODEL_ENABLED')
        os.environ['TEA_AGENT_MODEL_ENABLED'] = 'false'
        cls.tmp = tempfile.TemporaryDirectory()
        cls.seed = Path(cls.tmp.name) / 'seed.sqlite3'
        db.DB = cls.seed
        db.init()
        with db.connect() as c:
            c.execute('PRAGMA wal_checkpoint(TRUNCATE)')

    @classmethod
    def tearDownClass(cls):
        db.DB = cls.old_db
        if cls.old_model is None:
            os.environ.pop('TEA_AGENT_MODEL_ENABLED', None)
        else:
            os.environ['TEA_AGENT_MODEL_ENABLED'] = cls.old_model
        cls.tmp.cleanup()

    def setUp(self):
        db.DB = Path(self.tmp.name) / (uuid.uuid4().hex + '.sqlite3')
        shutil.copyfile(self.seed, db.DB)

    def post(self, path, **data):
        return server.mutate(path, {'request_id': uuid.uuid4().hex, **data})

    def test_task_poll_daily_trace_and_delivery(self):
        thread = self.post('/api/chat/new')['thread']['id']
        fact = self.post('/api/chat', conversation_id=thread, command='ask',
                         text='今天鲜果饮品销售额是多少？')['messages'][-1]
        task_id = fact['payload']['task_id']
        self.post('/api/poll')
        with patch('backend.daily_workflow.compose', return_value={'status': 'not_configured', 'output': None}):
            self.post('/api/daily', period='yesterday')
        with db.connect() as c:
            rows = c.execute('SELECT * FROM trace_outbox ORDER BY rowid').fetchall()
            self.assertEqual([r['kind'] for r in rows],
                             ['chat.fact_query', 'proactive.poll', 'daily.workflow'])
            self.assertEqual(rows[0]['task_id'], task_id)
            body = json.loads(rows[0]['payload'])
            spans = body['resourceSpans'][0]['scopeSpans'][0]['spans']
            self.assertTrue(any(s['name'] == 'main_agent.route' for s in spans))
            self.assertTrue(any(s['name'].startswith('tool.') for s in spans))
            self.assertEqual(len({s['traceId'] for s in spans}), 1)
            self.assertEqual(observability._clean('sk-lf-1234567890123456'), '[redacted]')
        cfg = {'configured': True, 'LANGFUSE_PUBLIC_KEY': 'pk-lf-test',
               'LANGFUSE_SECRET_KEY': 'sk-lf-test',
               'LANGFUSE_BASE_URL': 'https://cloud.langfuse.com',
               'LANGFUSE_PROJECT_ID': ''}
        with patch.object(observability, 'config', return_value=cfg), \
             patch.object(observability, '_request', side_effect=[{'data': [{'id': 'project123'}]}, {}]) as request:
            self.assertTrue(observability.deliver_one())
            self.assertEqual(request.call_args_list[1].args[1], '/api/public/otel/v1/traces')
        with db.connect() as c:
            traces = observability.traces(c, task_id=task_id)
            self.assertEqual(traces[0]['status'], 'delivered')
            self.assertIn('/traces/'+traces[0]['trace_id'], traces[0]['url'])


if __name__ == '__main__':
    unittest.main()
