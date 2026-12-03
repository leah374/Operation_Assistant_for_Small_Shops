"""Single authorized end-to-end run. Creates a guard; never retries the workflow or the model."""
import json,sys
from pathlib import Path
from datetime import datetime,timezone,timedelta
from backend import db
from backend.server import scheduled_daily
from backend.daily_data import schedule,update_schedule


def main():
    output=Path(__file__).resolve().parent/'results';output.mkdir(exist_ok=True)
    guard=output/'daily-once.guard'
    with guard.open('x',encoding='utf-8') as f:f.write(datetime.now(timezone(timedelta(hours=8))).isoformat())
    # Database construction is setup; exactly one scheduled_daily invocation follows.
    db.init();result=None;checks={}
    with db.connect() as c:
        old_minute=db.setting(c,'minute');old_scenario=db.setting(c,'scenario');old_schedule=schedule(c)
        try:
            db.set_setting(c,'minute',1330);db.set_setting(c,'scenario','mixed')
            update_schedule(c,{'enabled':True,'trigger_time':'22:10','clock_mode':'replay','model_enabled':True})
            result=scheduled_daily(c)
            if result is None:raise RuntimeError('该营业日已经自动生成过简报；未执行第二次工作流')
            s=result['sales']
            frozen=json.loads(c.execute('SELECT payload FROM daily_evidence WHERE id=?',(result['id']+':ledger',)).fetchone()[0])
            checks['ledger_reconciles']=sum(r['net'] for r in frozen['rows'])==s['actual']
            checks['all_dimensions_reconcile']=all(sum(r['actual'] for r in g['rows'])==s['actual'] and sum(r['delta'] for r in g['rows'])==s['delta'] for g in result['contributors']['groups'])
            checks['future_publications_excluded']=all(e['published_at']<=result['context']['as_of'] for e in result['external']['events']) and not any(e['kind']=='competitor' for e in result['external']['events'])
            f=result['forecast'];checks['forecast_ordered']=f['low_fen']<=f['point_fen']<=f['high_fen']
            checks['no_preorder_double_count']=result['operations']['preorders_add_to_forecast'] is False
            checks['evidence_links_resolve']=all(c.execute('SELECT 1 FROM daily_evidence WHERE id=?',(e['id'],)).fetchone() for e in result['evidence_links'])
            checks['message_delivered']=c.execute("SELECT COUNT(*) FROM messages WHERE kind='daily' AND json_extract(payload,'$.run_id')=?",(result['id'],)).fetchone()[0]==1
            checks['one_model_request']=result['model'].get('attempts')==1
            checks['model_output_valid']=result['model']['status']=='ok'
        finally:
            db.set_setting(c,'minute',old_minute);db.set_setting(c,'scenario',old_scenario)
            update_schedule(c,{'enabled':bool(old_schedule['enabled']),'trigger_time':old_schedule['trigger_time'],
                               'clock_mode':old_schedule['clock_mode'],'model_enabled':bool(old_schedule['model_enabled'])})
    summary={'executions':1,'passed':all(checks.values()),'checks':checks,'report_id':result['id'],
             'model_status':result['model']['status'],'model_attempts':result['model'].get('attempts'),
             'url':'http://127.0.0.1:18765/daily-data.html?report_id='+result['id']}
    (output/'daily-once-result.json').write_text(json.dumps({'test':summary,'report':result},ensure_ascii=False,indent=2),encoding='utf-8')
    (output/'打烊简报-单次结果.txt').write_text('单次端到端测试：'+('通过' if summary['passed'] else '存在失败项')+'\n'+json.dumps(summary,ensure_ascii=False,indent=2)+'\n\n'+result['rendered_text'],encoding='utf-8')
    print(json.dumps(summary,ensure_ascii=False,indent=2));print(result['rendered_text'])
    return 0 if summary['passed'] else 1


if __name__=='__main__':sys.exit(main())
