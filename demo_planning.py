"""Local demo orchestrator for V9: no changes to solver or constraints.
Prepare an event from a validated synthetic baseline, then run actual repair.
"""
import argparse, csv, json, sys, subprocess
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict

ROOT=Path(__file__).resolve().parent
def read(p):
    with Path(p).open(newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
def load(p):return json.loads(Path(p).read_text(encoding='utf-8'))
def dump(p,x):Path(p).write_text(json.dumps(x,indent=2,ensure_ascii=False),encoding='utf-8')
def write(p,rows,fields):
    with Path(p).open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
def stamp(t):return t.isoformat(sep=' ',timespec='minutes')
def summary(folder):
    s=load(folder/'pilot_summary.json')
    if not s.get('schedule_generated') or s.get('hard_violations')!=0:
        raise ValueError(f'No validated exported schedule in {folder}')
    return s
def prepare(previous,out):
    prev=Path(previous).resolve();out=Path(out).resolve();s=summary(prev)
    if not s.get('synthetic_availability') or not s.get('initial_planning_only'):
        raise ValueError('Demo preparation requires an initial synthetic plan')
    if s.get('calendar_exceptions_supplied'):
        raise ValueError('Demo expects nominal calendar, without calendar exceptions')
    data=read(prev/'pilot_schedule.csv')
    prefixes={x['installation_prefix'] for x in read(prev/'pilot_input.csv')}
    first={}
    for r in data:first[r['ot']]=min(first.get(r['ot'],r['start']),r['start'])
    base=datetime.fromisoformat(s['planning_start'])
    chosen=None
    # Close a prefix on a future weekday of the first week, avoiding any started OT.
    for dd in range(1,min(7,s['calendar_days'])):
        t=base+timedelta(days=dd)
        if t.weekday()>=5:continue
        cut=stamp(t);end=stamp(t+timedelta(days=1))
        active=[r for r in data if r['start']<end and r['finish']>cut]
        safe={r['installation_prefix'] for r in active if first[r['ot']]>=cut}-{r['installation_prefix'] for r in active if first[r['ot']]<cut}
        if safe:
            e=sorted(safe)[0];affected=[r for r in active if r['installation_prefix']==e]
            chosen=dict(previous=str(prev),installation=e,date=t.date().isoformat(),as_of=cut,end=end,affected=sorted({r['ot'] for r in affected}),affectedRows=affected)
            break
    if chosen is None:raise ValueError('No safe unstarted OT closure found in first week. Do not force a repair.')
    out.mkdir(parents=True,exist_ok=False)
    write(out/'updated_availability.csv',[dict(installation_prefix=e,start=chosen['as_of'],finish=chosen['end']) for e in sorted(prefixes-{chosen['installation']})],['installation_prefix','start','finish'])
    dump(out/'event.json',chosen)
    render(out)
    print(f"SIMULATED ALERT: {chosen['installation']} closed on {chosen['date']}; affected OTs: {', '.join(chosen['affected'])}")
    print(f"Open {out/'initial.html'}; then run: {sys.executable} demo_planning.py repair --output {out}")

def make_page(folder,path,event,revised=False,has_revised=False):
    s=summary(folder);data=read(folder/'pilot_schedule.csv');loads=read(folder/'daily_load.csv')
    for r in data:
        for k in ['hours','person_hours']:r[k]=float(r[k])
        for k in ['segment','required_workers']:r[k]=int(r[k])
    for r in loads:
        for k in ['capacity_hours','routine_cap_hours','routine_window_hours','fixed_hours','load_hours','load_rate']:
            r[k]=float(r[k]) if r.get(k) not in ('',None) else (None if k=='load_rate' else 0)
    config=dict(origin=s['planning_start'],dayCount=s['calendar_days'],backend=s['backend'],synthetic=s['synthetic_availability'])
    d={**event,'revised':revised,'hasRevised':has_revised,'hardViolations':s['hard_violations'],'maxRate':s['max_daily_rate'],'changes':read(folder/'replan_changes.csv') if revised else []}
    d.pop('previous',None)
    template=(ROOT/'demo_planning_template.html').read_text(encoding='utf-8')
    for key,val in [('__SCHEDULE_JSON__',data),('__LOAD_JSON__',loads),('__CONFIG_JSON__',config),('__DEMO_JSON__',d)]:
        template=template.replace(key,json.dumps(val,ensure_ascii=False,separators=(',',':')).replace('<','\\u003c'))
    path.write_text(template,encoding='utf-8')
def render(out,existing=None):
    out=Path(out).resolve();event=load(out/'event.json');prev=Path(event['previous'])
    rep=Path(existing).resolve() if existing else out/'replanned'
    has=(rep/'pilot_summary.json').exists()
    if has:
        rs=summary(rep)
        if rs.get('approval_status')!='DRAFT_REQUIRES_ENGINEER_VALIDATION' or rs.get('as_of')!=event['as_of']:
            raise ValueError('Repair does not match demo event/as-of')
        changes=read(rep/'availability_changes.csv')
        if len(changes)!=1 or changes[0]['installation_prefix']!=event['installation'] or changes[0]['change']!='1->0' or changes[0]['start']!=event['as_of'] or changes[0]['finish']!=event['end']:
            raise ValueError('Repair availability transition does not match demo event')
        make_page(rep,out/'replanned.html',event,True,True)
    else:
        (out/'replanned.html').unlink(missing_ok=True)
    make_page(prev,out/'initial.html',event,False,has)
    print(f"Dashboard: {out/'initial.html'}")
    if has:print(f"Revised draft: {out/'replanned.html'}")

def repair(out,seconds,backend):
    out=Path(out).resolve();e=load(out/'event.json')
    prev=Path(e['previous'])
    rep=out/'replanned'
    if rep.exists():raise ValueError(f'{rep} exists. Use a new demo output directory.')
    cmd=[sys.executable,str(ROOT/'replan.py'),'--previous',str(prev),'--previous-synthetic',
         '--updated-availability',str(out/'updated_availability.csv'),'--update-date',e['date'],
         '--as-of',e['as_of'],'--assume-executed-as-planned','--approve-exception',
         '--backend',backend,'--seconds',str(seconds),'--output',str(rep)]
    print('Running V9 restricted repair (simulated execution history):',flush=True)
    print(' '.join(cmd),flush=True)
    subprocess.run(cmd,cwd=ROOT,check=True)
    render(out)
if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='action',required=True)
    q=sub.add_parser('prepare');q.add_argument('--previous',required=True);q.add_argument('--output',required=True)
    q=sub.add_parser('repair');q.add_argument('--output',required=True);q.add_argument('--seconds',type=float,default=120);q.add_argument('--backend',choices=['cp-sat','scipy'],default='cp-sat')
    q=sub.add_parser('dashboard');q.add_argument('--output',required=True);q.add_argument('--existing-repair',help='Replay a matching already generated repair, not a new solve')
    a=p.parse_args()
    if a.action=='prepare':prepare(a.previous,a.output)
    elif a.action=='repair':repair(a.output,a.seconds,a.backend)
    else:render(a.output,a.existing_repair)
