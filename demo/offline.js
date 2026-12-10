/* Replay the packaged API responses when the demo is opened directly from disk. */
(() => {
  const fixtures = window.demoReplay;
  const networkFetch = window.fetch.bind(window);
  const opening = fixtures.opening || {threads: {}, tasks: {}, scans: []};
  const threads = new Map(Object.values(opening.threads).map(row => [row.thread.id, row]));
  const tasks = new Map(Object.entries(opening.tasks));
  const favorites = new Set();
  const state = { ...fixtures.state };
  let sequence = 0;

  const compose = (role, text, payload = {}) => ({
    id: 'replay-message-' + ++sequence, role, kind: 'text', text, payload,
    created_at: new Date().toISOString(),
  });
  const publicScope = 'public-tsinghua';
  const scopeOf = scope => scope === 'public' ? publicScope : state.scenario;
  const newThread = scope => {
    const thread = { id: 'replay-thread-' + ++sequence, title: '离线演示对话',
      scenario: scope, updated_at: new Date().toISOString() };
    const welcome = compose('assistant', scope === publicScope
      ? '可浏览和搜索随包附带的经营风向资料。'
      : '可体验查今日销售额，或在 14:30 点击近 7 天归因、查涨跌原因和今日晚报。');
    const result = { thread, messages: [welcome], active_task: null };
    threads.set(thread.id, result);
    return result;
  };

  function dashboard(period = 'today') {
    return fixtures.board[state.scenario][state.minute][period];
  }

  function chat(data) {
    const thread = threads.get(data.conversation_id) ?? newThread(scopeOf(data.scope));
    const text = String(data.text || '继续处理');
    const query = text.replace(/[？?！!。\s]/g, '');
    const filters = data.context?.filters ?? {};
    const scoped = Object.values(filters).some(value => value && value !== '全部');
    const shortcut = data.shortcut_id;
    let key;
    if (!scoped && data.scope !== 'public') {
      if (shortcut === 'daily' || data.command === 'daily' || /晚报|打烊简报/.test(query)) key = 'daily';
      else if (shortcut === 'week' || (/近[七7]天/.test(query) && /归因|原因|分析|为什么/.test(query))) key = 'week';
      else if ((data.period === 'hour' || data.context?.period === 'hour' || /(?:一|1)小时/.test(query)) &&
               /原因|为什么|归因/.test(query)) key = 'hour';
    }
    const sample = key && state.minute === fixtures.times[0] ? fixtures.answers[state.scenario][key] : null;
    const user = compose('user', sample?.question || text, {context: data.context});
    let reply;
    if (sample) {
      reply = structuredClone(sample.message);
      reply.id = 'replay-message-' + ++sequence;
      if (sample.task) {
        const task = structuredClone(sample.task);
        task.task.id = 'replay-task-' + ++sequence;
        task.task.conversation_id = thread.thread.id;
        task.messages.at(-1).id = reply.id;
        reply.payload.task_id = task.task.id;
        tasks.set(task.task.id, task);
        thread.active_task = task.task;
      }
    } else if (!scoped && data.scope !== 'public' && (shortcut === 'sales' ||
               /^(?:查)?(?:今天|今日)(?:全店)?(?:净)?销售额(?:是多少|多少)?$/.test(query))) {
      const cents = dashboard().pulse.today.actual;
      const formatted = new Intl.NumberFormat('zh-CN',{style:'currency',currency:'CNY'}).format(cents / 100);
      const hour = String(Math.floor(state.minute / 60)).padStart(2, '0');
      const minute = String(state.minute % 60).padStart(2, '0');
      reply = compose('assistant', '回放数据截至 ' + hour + ':' + minute + '，全店净销售额为 ' +
        formatted + '。口径为商品实收减成功退款。');
    } else {
      const note = key
        ? '这条问答已录制在 14:30，切回该时点即可回放。'
        : '这条请求需要运行随包的 Python 后端。';
      reply = compose('assistant', note + ' 可通过「启动完整Demo.cmd」进行自定义提问和澄清。');
    }
    thread.messages.push(user, reply);
    thread.thread.updated_at = new Date().toISOString();
    return thread;
  }

  function feed(days) {
    const value = fixtures.wind[days] || fixtures.wind[30];
    const items = Object.values(fixtures.wind).flatMap(edition => edition.items);
    return { ...value, favorites: items.filter(item => favorites.has(item.id)).filter(
      (item, i, rows) => rows.findIndex(other => item.id === other.id) === i) };
  }

  function get(path, params) {
    const id = params.get('id');
    switch (path) {
      case '/api/state': return state;
      case '/api/dashboard': return dashboard(params.get('period'));
      case '/api/assistant/shortcuts': return fixtures.shortcuts[params.get('view') || 'board'];
      case '/api/external/feed': return feed(params.get('days'));
      case '/api/wind/sections': return fixtures.sections;
      case '/api/wind/sources': return [];
      case '/api/conversations': return [...threads.values()].map(row=>row.thread)
        .filter(thread => thread.scenario === scopeOf(params.get('scope'))).reverse();
      case '/api/conversation': return threads.get(id) ?? newThread(scopeOf(params.get('scope')));
      case '/api/registry': return fixtures.registry;
      case '/api/knowledge': return fixtures.knowledge;
      case '/api/memory/profile': return fixtures.profile;
      case '/api/memories': return [];
      case '/api/tasks': return [...tasks.values()].map(value => value.task)
        .filter(task => task.scenario === scopeOf(params.get('scope')));
      case '/api/task': return tasks.get(id);
      case '/api/daily/model': return fixtures.model;
      case '/api/daily/schedule': return fixtures.schedule;
      case '/api/daily/report': return fixtures.dailies[id]?.report;
      case '/api/daily/evidence': return fixtures.dailies[params.get('report_id')]?.evidence[params.get('evidence_id')];
      case '/api/proactive/settings': return { enabled: false, interval_minutes: 15, next_due_at: null };
      case '/api/proactive/activity': return {};
      case '/api/proactive/runs': return opening.scans.filter(scan => scan.scenario === state.scenario);
      case '/api/proactive/run': return opening.threads[state.scenario]?.messages.find(
        message => message.kind === 'poll' && message.payload.run_id === id)?.result;
      case '/api/langfuse/traces': return [];
      default: return undefined;
    }
  }

  function post(path, data) {
    switch (path) {
      case '/api/control': {
        if (data.scenario && fixtures.board[data.scenario]) state.scenario = data.scenario;
        if ('minute' in data) {
          if (!fixtures.times.includes(data.minute)) throw new Error('离线回放时点为 14:30–15:30，每 15 分钟一档。');
          state.minute = data.minute;
        }
        return {ok: true};
      }
      case '/api/chat/new': return newThread(scopeOf(data.scope));
      case '/api/chat': return chat(data);
      case '/api/wind/favorites': {
        if (data.saved === false) favorites.delete(data.id);
        else favorites.add(data.id);
        return {favorite: favorites.has(data.id)};
      }
      case '/api/wind/search': {
        const query = String(data.query || '').trim();
        if (query.length < 2) throw new Error('请输入至少两个字的关键词。');
        const items = fixtures.wind[90].items.filter(item =>
          [item.title, item.fact, item.source].join(' ').toLowerCase().includes(query.toLowerCase()));
        return { query, status: 'sources_only', items };
      }
      default: return undefined;
    }
  }

  window.fetch = async (input, options = {}) => {
    if (typeof input !== 'string' || !input.startsWith('/api/')) return networkFetch(input, options);
    const { pathname, searchParams } = new URL(input, 'http://demo.invalid');
    try {
      const result = options.method === 'POST' ? post(pathname, JSON.parse(options.body)) : get(pathname, searchParams);
      if (result === undefined) throw new Error('该操作需要先运行「启动完整Demo.cmd」。');
      return Response.json(result);
    } catch (error) {
      return Response.json({error: error.message}, {status: 400});
    }
  };
})();
