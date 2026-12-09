"""Initialize the two example conversations shipped with the portable demo."""

import json
from pathlib import Path

from backend import agent, chat, server, wind_daily
from backend.db import connect, dump, set_setting, setting
from backend.external_feed import PUBLIC_SCOPE


SCENARIO = 'promotion'
MINUTE = 870
SEED_KEY = 'delivery_opening_v1'


def _has_activity(connection, scope):
    return connection.execute('''
        SELECT 1 FROM messages m JOIN conversations t ON t.id=m.conversation_id
        WHERE t.scenario=? AND m.kind!='welcome' LIMIT 1
    ''', (scope,)).fetchone() is not None


def _mark_opening(connection, message_id):
    row = connection.execute('SELECT payload FROM messages WHERE id=?', (message_id,)).fetchone()
    payload = {**json.loads(row['payload']), 'delivery_opening': True}
    connection.execute('UPDATE messages SET payload=? WHERE id=?', (dump(payload), message_id))


def seed_opening(result_path: Path, *, first_open=False):
    with connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        if first_open:
            set_setting(connection, 'scenario', SCENARIO)
            set_setting(connection, 'minute', MINUTE)
        if connection.execute('SELECT 1 FROM settings WHERE key=?', (SEED_KEY,)).fetchone():
            return

        if not _has_activity(connection, SCENARIO):
            minute = setting(connection, 'minute')
            set_setting(connection, 'minute', MINUTE)
            poll = agent.poll(connection, SCENARIO, SEED_KEY + ':poll')
            set_setting(connection, 'minute', minute)
            if not poll['main_agent_trace']['delivered']:
                raise RuntimeError('The opening proactive reminder was not delivered')
            _mark_opening(connection, poll['main_agent_trace']['message_id'])

        if not _has_activity(connection, PUBLIC_SCOPE):
            result = json.loads(result_path.read_text(encoding='utf-8'))
            wind_daily._store_items(connection, result['items'])
            conversation = chat.respond(connection, PUBLIC_SCOPE, {
                'command': 'wind_search', 'wind_results': result,
                'text': '帮我查「' + result['query'] + '」的经营风向',
            })
            _mark_opening(connection, conversation['messages'][-1]['id'])

        set_setting(connection, SEED_KEY, '1')


def replay_opening(result_path):
    seed_opening(result_path, first_open=True)

    def read(path, **params):
        return server.get_api('/api/' + path, {key: [value] for key, value in params.items()})

    conversations, tasks = {}, {}
    for scope in ('demo', 'public'):
        index = read('conversations', scope=scope)
        conversation = read('conversation', id=index[0]['id'], scope=scope)
        conversations[SCENARIO if scope == 'demo' else scope] = conversation
        for message in conversation['messages']:
            task_id = message['payload'].get('task_id')
            if task_id and task_id not in tasks:
                tasks[task_id] = read('task', id=task_id, scope=scope)
    scans = read('proactive/runs')
    return {'threads': conversations, 'tasks': tasks, 'scans': scans}
