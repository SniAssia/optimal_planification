"""Generate an offline interactive dashboard from a completed V9 workforce run."""
import argparse,csv,json
from pathlib import Path
from datetime import date,datetime,timedelta

def generate(folder,output=None):
    folder=Path(folder)
    def read(name):
        with (folder/name).open(newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
    summary=json.loads((folder/'pilot_summary.json').read_text())
    if not summary.get('schedule_generated'):raise ValueError('No exported schedule')
    rows=read('pilot_schedule.csv');loads=read('daily_load.csv')
    for r in rows:r['hours']=float(r['hours']);r['segment']=int(r['segment']);r['required_workers']=int(r['required_workers']);r['person_hours']=float(r['person_hours'])
    for r in loads:
        for k in ('capacity_hours','routine_cap_hours','routine_window_hours','fixed_hours','load_hours','load_rate'):
            r[k]=float(r[k]) if r.get(k) not in ('',None) else (None if k=='load_rate' else 0)
    origin=min(date.fromisoformat(r['date']) for r in loads)
    last=max([origin+timedelta(days=20)]+[(datetime.fromisoformat(r['finish'])-timedelta(microseconds=1)).date() for r in rows])
    config=dict(origin=origin.isoformat(),dayCount=(last-origin).days+1,backend=summary['backend'],synthetic=summary['synthetic_availability'],reservePolicy=summary.get('reserve_policy','flexible aggregate workforce capacity'))
    s=(Path(__file__).parent/'planning_template.html').read_text()
    for key,value in [('__SCHEDULE_JSON__',rows),('__LOAD_JSON__',loads),('__CONFIG_JSON__',config)]:
        s=s.replace(key,json.dumps(value,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c'))
    path=Path(output) if output else folder/'planning_interactive.html';path.write_text(s,encoding='utf-8');return path

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('folder');p.add_argument('--output');a=p.parse_args();print(generate(a.folder,a.output))
