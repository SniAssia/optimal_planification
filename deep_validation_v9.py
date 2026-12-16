"""V9 integration validation. Copy into the project root; no source changes.
Default: all legacy regressions, full SAP generation, independent export audit,
full-scale closure/recovery, and controlled CLI integration scenarios.
--fixtures-only: run deterministic small CLI scenarios without full SAP solve.
"""
import argparse, csv, json, subprocess, sys, time, hashlib
from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict, Counter

P=Path(__file__).resolve().parent
ap=argparse.ArgumentParser(description=__doc__)
ap.add_argument('--backend', choices=['cp-sat','scipy'],default='cp-sat')
ap.add_argument('--seconds',type=int,default=600)
ap.add_argument('--repair-seconds',type=int,default=120)
ap.add_argument('--fixture-seconds',type=int,default=12)
ap.add_argument('--output',default='deep_validation_run')
ap.add_argument('--fixtures-only',action='store_true')
ap.add_argument('--previous',help='Use an existing initial synthetic planning instead of a fresh full solve')
a=ap.parse_args(); root=Path(a.output).resolve();root.mkdir(parents=True,exist_ok=False)
results=[]
def read(p):
    with open(p,newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
def write(p,rows,fields):
    with open(p,'w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
def load(p):return json.loads(p.read_text())
def check(b,msg):
    if not b:raise AssertionError(msg)
def record(name,fn):
    t=time.monotonic();print('RUN',name,flush=True)
    try:fn(); status='PASS';detail=''
    except Exception as e:status='FAIL';detail=str(e)
    results.append(dict(test=name,status=status,seconds=round(time.monotonic()-t,2),detail=detail));print(status,name,detail,flush=True)
    write(root/'results.csv',results,['test','status','seconds','detail'])
    (root/'results.json').write_text(json.dumps(results,indent=2))
def run(name,cmd,ok=True):
    with open(root/(name+'.log'),'w') as f:
        r=subprocess.run([sys.executable,*map(str,cmd)],cwd=P,stdout=f,stderr=subprocess.STDOUT)
    check((r.returncode==0)==ok,f'Unexpected exit code {r.returncode}; see {name}.log')
def digest(folder):return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir() if p.is_file()}
def slots(rows,step):
    out=defaultdict(set)
    for r in rows:
        t=datetime.fromisoformat(r['start']); end=datetime.fromisoformat(r['finish']);key=(r['ot'],r['operation'])
        check(t<end and (end-t).total_seconds()%(60*step)==0,'Bad segment duration')
        while t<end:
            check(t not in out[key],f'Duplicate slot {key}');out[key].add(t);t+=timedelta(minutes=step)
    return dict(out)
def audit(folder,auth=None):
    s=load(folder/'pilot_summary.json');step=s['slot_minutes'];start=datetime.fromisoformat(s.get('planning_start') or min(r['date'] for r in read(folder/'daily_load.csv')));end=start+timedelta(days=s['calendar_days']);h0=start+timedelta(days=s['planning_days'])
    check(s['schedule_generated'] and s['hard_violations']==0,'Solver did not export a validated schedule')
    check(not s.get('calendar_exceptions_supplied'),'Independent audit currently supports nominal workforce only')
    inputs=read(folder/'pilot_input.csv');data={(r['ot'],r['operation']):r for r in inputs};check(len(data)==len(inputs),'Duplicate inputs')
    rows=read(folder/'pilot_schedule.csv');mp=slots(rows,step);head=s['headcounts'];loadslots=Counter();instant=Counter();location=Counter();groups=defaultdict(set);selected={k[0] for k in mp};bycenter=defaultdict(list)
    for k,r in data.items():groups[k[0]].add(k)
    for j in selected:check(groups[j]<=mp.keys(),f'Partial OT {j}')
    allowed=defaultdict(set)
    if auth:
        for r in read(auth):
            t=datetime.fromisoformat(r['start']);f=datetime.fromisoformat(r['finish'])
            while t<f:allowed[r['installation_prefix']].add(t);t+=timedelta(minutes=step)
    for r in rows:
        k=(r['ot'],r['operation']);d=data[k];hours=(datetime.fromisoformat(r['finish'])-datetime.fromisoformat(r['start'])).total_seconds()/3600
        check(r['center']==d['work_center'] and r['installation_prefix']==d['installation_prefix'] and int(float(r['required_workers']))==int(float(d['required_workers'])),f'Changed operation metadata {k}')
        check(abs(float(r['hours'])-hours)<1e-5 and abs(float(r['person_hours'])-hours*float(d['required_workers']))<1e-5,f'Wrong exported hours {k}')
    for k,ts in mp.items():
        d=data[k];n=int(float(d['required_workers']));c=d['work_center'];e=d['installation_prefix'];bycenter[k[0],c].append((int(k[1]),ts))
        check(d['priority'] in ('P2','P3','P4'),f'Ineligible priority {k}')
        check(abs(len(ts)*step/60-float(d['modeled_hours']))<1e-6,f'Wrong execution duration {k}')
        for t in ts:
            check(start<=t<end and t.weekday()<5 and 480<=t.hour*60+t.minute<1080 and t>=datetime.fromisoformat(d['atpl_reference']),f'Calendar/release violation {k} {t}')
            if auth:check(t in allowed[e],f'Unauthorized installation {e} {t}')
            instant[c,t]+=n;location[c,e,t]+=1;loadslots[c,t.date()]+=n
    check(all(v<=head[c] for (c,t),v in instant.items()),'Instantaneous workforce exceeded')
    check(all(v<=1 for v in location.values()),'Same center/prefix overlap')
    for key,ls in bycenter.items():
        ls.sort();check(all(max(x[1])<min(y[1]) for x,y in zip(ls,ls[1:])),f'Sequence error {key}')
    for j in selected:check(min(t for k in groups[j] for t in mp[k])<h0,f'OT starts in look-ahead {j}')
    daily=read(folder/'daily_load.csv');seen=set()
    for r in daily:
        c=r['center'];d=datetime.fromisoformat(r['date']).date();key=(c,d);check(key not in seen,'Duplicate daily row');seen.add(key)
        cap=head[c]*10 if d.weekday()<5 else 0;lh=loadslots[key]*step/60
        check(abs(float(r['capacity_hours'])-cap)<1e-6 and abs(float(r['load_hours'])-lh)<1e-6 and lh<=.8*cap+1e-6,f'Daily capacity/load mismatch {key}')
        check(abs(float(r['reserve_hours'])-(cap-lh))<1e-6,f'Reserve mismatch {key}')
    check(len(seen)==len(head)*s['calendar_days'] and set(loadslots)<=seen,'Missing daily records')
    check(len(selected)==s['selected_ots'] and len(mp)==s['operations'],'Summary mismatch')
    postponed={r['ot'] for r in read(folder/'postponed.csv') if r['category']=='NOT_SELECTED'}
    check(postponed==set(groups)-selected,'Postponed backlog mismatch')
    # Also reconstruct model and run the shipped validator on exported slots, including C2/C8.
    sys.path.insert(0,str(P))
    from model import OT,Op
    from workforce import WorkforceModel
    from workforce_calendar import build_calendar
    from validate_schedule import validate
    D=1440//step;H=s['calendar_days']*D
    idx=lambda t:int((t-start).total_seconds()//(step*60))
    N,B,E=build_calendar(head,start,s['calendar_days'],step)
    A={e:{idx(t) for t in v} for e,v in allowed.items()} if auth else {r['installation_prefix']:set(range(H)) for r in inputs}
    jobs=[]
    for j,keys in groups.items():
        rr=[data[k] for k in sorted(keys,key=lambda k:int(k[1]))]
        jobs.append(OT(j,[Op(j+'-'+r['operation'],r['work_center'],r['full_location'],round(float(r['modeled_hours'])*60/step),int(float(r['required_workers']))) for r in rr],float(rr[0]['global_priority']),max(0,(datetime.fromisoformat(rr[0]['atpl_reference'])-start).days*D)))
    m=WorkforceModel(N,H,window=s['planning_days']*D,authorized=A,fixed=B,external_locations=E,office_bounds=(480//step,1080//step),slots_per_day=D,start_stride=s['start_stride_minutes']//step)
    m.jobs={j.id:j for j in jobs};bundles=[m.bundle(j,{o.id:tuple(sorted(idx(t) for t in mp[j.id,o.id.split('-')[-1]])) for o in j.ops}) for j in jobs if j.id in selected]
    errs=validate(m,jobs,bundles);check(not errs,str(errs[:8]))
    return mp
FIELDS=['installation_prefix','start','finish']; SCHED=['ot','operation','center','installation_prefix','required_workers','start','finish']
START=datetime(2026,12,21); CUT='2026-12-22 12:00'; WED='2026-12-23'; THU='2026-12-24'
def st(t):return t.isoformat(sep=' ',timespec='minutes')
def day(d):return datetime.fromisoformat(d)
def patchfile(p,prefixes,d,closed=()):
    write(p,[dict(installation_prefix=e,start=st(day(d)),finish=st(day(d)+timedelta(days=1))) for e in sorted(set(prefixes)-set(closed))],FIELDS)
def history(prev,cut,path,empty=False):
    rr=[]
    if not empty:
        for r in read(prev/'pilot_schedule.csv'):
            if r['start']<cut:
                x={k:r[k] for k in SCHED};x['finish']=min(x['finish'],cut);rr.append(x)
    write(path,rr,SCHED)
def repair(name,prev,patch,date,cut,*,old=None,actual=None,approve=True,blocked=None,seconds=None):
    out=root/name;before=digest(prev);cmd=['replan.py','--previous',prev,'--updated-availability',patch,'--update-date',date,'--as-of',cut,'--backend',a.backend,'--seconds',seconds or a.fixture_seconds,'--output',out]
    cmd+=['--previous-availability',old] if old else ['--previous-synthetic'];cmd+=['--actual-execution',actual] if actual else ['--assume-executed-as-planned']
    if approve:cmd+=['--approve-exception']
    run(name,cmd,ok=blocked is None);check(before==digest(prev),'Previous plan modified')
    if blocked:
        check(not (out/'pilot_schedule.csv').exists(),'Unsafe schedule exported')
        if approve:
            r=load(out/'recovery_required.json');check(r['approval_status']=='BLOCKED' and not r['schedule_generated'] and blocked.lower() in r['error'].lower(),str(r))
        else:check('approve-exception' in (root/(name+'.log')).read_text(),'Wrong rejection reason')
        return out
    s=load(out/'pilot_summary.json');check(s['approval_status']=='DRAFT_REQUIRES_ENGINEER_VALIDATION','Wrong approval status')
    after=audit(out,out/'installation_availability.csv');beforemp=slots(read(prev/'pilot_schedule.csv'),s['slot_minutes']);boundary=day(cut)
    for k in set(beforemp)|set(after):check({t for t in beforemp.get(k,set()) if t<boundary}=={t for t in after.get(k,set()) if t<boundary},f'Past modified {k}')
    for k,v in beforemp.items():
        if k[0] in s['fixed']:check(after.get(k)==v,f'Fixed OT modified {k}')
    diff={r['ot']:r['action'] for r in read(out/'replan_changes.csv')};expected={}
    for j in {k[0] for k in beforemp}|{k[0] for k in after}:
        b={k:v for k,v in beforemp.items() if k[0]==j};c={k:v for k,v in after.items() if k[0]==j}
        if b!=c:expected[j]='MOVED' if b and c else 'ADDED' if c else 'POSTPONED'
    check(diff==expected,'Incorrect change log');return out

def fixtures():
    prev=root/'fixture_previous';prev.mkdir();A,B,C,M,X=['KS02-SA-FSEC-'+x for x in 'ABCMX'];prefixes=[A,B,C,M,X]
    specs=[('done',C,'EL',2,2,[(0,8,10)]),('ongoing',X,'EL',2,4,[(1,10,14)]),('affected',A,'ME',3,4,[(2,8,12)]),('opened',B,'ME',3,4,[]),('mandatory',M,'ME',3,12,[(1,8,18),(2,8,10)]),('fixed',X,'EL',2,3,[(3,8,11)])]
    inp=[];sched=[]
    for j,e,c,n,d,segments in specs:
        inp.append(dict(ot=j,operation='0010',work_center=c,full_location=e,installation_prefix=e,modeled_hours=d,required_workers=n,priority='P2',atpl_reference='2026-12-20',global_priority=1))
        for i,(dd,lo,hi) in enumerate(segments,1):sched.append(dict(ot=j,operation='0010',center=c,full_location=e,installation_prefix=e,segment=i,required_workers=n,start=st(START+timedelta(days=dd,hours=lo)),finish=st(START+timedelta(days=dd,hours=hi)),hours=hi-lo,person_hours=(hi-lo)*n,period='3-week'))
    write(prev/'pilot_input.csv',inp,list(inp[0]));write(prev/'pilot_schedule.csv',sched,list(sched[0]));(prev/'pilot_summary.json').write_text(json.dumps(dict(planning_start='2026-12-21',slot_minutes=60,start_stride_minutes=60,calendar_days=21,planning_days=21,headcounts={'ME':6,'EL':4},synthetic_availability=False,initial_planning_only=True)))
    old=root/'fixture_old.csv';write(old,[dict(installation_prefix=e,start=st(START),finish=st(START+timedelta(days=21))) for e in prefixes if e!=B],FIELDS)
    patch=root/'fixture_patch.csv';patchfile(patch,prefixes,WED,[A]);act=root/'fixture_actual.csv';history(prev,CUT,act)
    bad=root/'fixture_bad_actual.csv';history(prev,CUT,bad,True)
    noop=root/'fixture_noop.csv';patchfile(noop,prefixes,WED,[B]);block=root/'fixture_block.csv';patchfile(block,prefixes,WED,[M,B]);past=root/'fixture_past.csv';patchfile(past,prefixes,'2026-12-21',[B])
    def both():
        o=repair('fixture_closure_opening',prev,patch,WED,CUT,old=old,actual=act);s=load(o/'pilot_summary.json');check('affected' in s['affected'] and 'opened' in s['newly_available_candidates'],'Missing candidate detection');check({r['change'] for r in read(o/'availability_changes.csv')}=={'1->0','0->1'},'Missing transitions');check(any(r['ot']=='opened' and r['action']=='ADDED' for r in read(o/'replan_changes.csv')),'Feasible isolated opening not inserted')
    record('fixture_closure_and_opening',both)
    def nochange():
        o=repair('fixture_no_change',prev,noop,WED,CUT,old=old,actual=act);check(not read(o/'availability_changes.csv') and not read(o/'replan_changes.csv'),'No-op event changed plan')
    record('fixture_no_change',nochange)
    record('fixture_mandatory_interruption',lambda:repair('fixture_interruption',prev,block,WED,CUT,old=old,actual=act,blocked='already-started'))
    record('fixture_actual_deviation',lambda:repair('fixture_history_mismatch',prev,patch,WED,CUT,old=old,actual=bad,blocked='actual execution differs'))
    record('fixture_missing_approval',lambda:repair('fixture_unapproved',prev,patch,WED,CUT,old=old,actual=act,approve=False,blocked='approval'))
    record('fixture_past_update',lambda:repair('fixture_past_rejected',prev,past,'2026-12-21',CUT,old=old,actual=act,blocked='whole future days'))
    def second():
        p=root/'fixture_closure_opening';patch2=root/'fixture_patch2.csv';patchfile(patch2,prefixes,THU,[B]);actual2=root/'fixture_actual2.csv';history(p,'2026-12-23 12:00',actual2);repair('fixture_second_event',p,patch2,THU,'2026-12-23 12:00',old=p/'installation_availability.csv',actual=actual2)
    record('fixture_second_event_snapshot',second)

if not a.fixtures_only:
    for script in ['run_tests','run_scalability_tests','run_office_tests','run_flexible_tests','run_hybrid_tests','run_workforce_tests','run_replan_tests']:
        record(script,lambda script=script:run(script,[script+'.py','--backend',a.backend]))
fixtures()
if not a.fixtures_only:
    baseline=Path(a.previous).resolve() if a.previous else root/'baseline'
    if not a.previous:
        record('full_SAP_initial_generation',lambda:run('full_initial',['pilot.py','data','--synthetic-availability','--backend',a.backend,'--method','hybrid','--start','2026-12-21','--slot-minutes','6','--start-stride-minutes','60','--seconds',a.seconds,'--iterations','100','--local-seconds','20','--workers','4','--neighborhood-size','24','--pattern-limit','80','--output',baseline]))
    record('full_SAP_export_audit',lambda:audit(baseline))
    def full_events():
        s=load(baseline/'pilot_summary.json');check(s['synthetic_availability'] and s['initial_planning_only'],'Expected initial synthetic plan');base=day(s.get('planning_start') or min(x['date'] for x in read(baseline/'daily_load.csv')));r=read(baseline/'pilot_schedule.csv');prefixes={x['installation_prefix'] for x in read(baseline/'pilot_input.csv')};first={j:min(x['start'] for x in rr) for j,rr in group(r).items()}
        # choose a real unstarted assignment whose closure does not affect already started OTs
        for dd in range(1,5):
            d=(base+timedelta(days=dd)).date().isoformat();cut=d+' 00:00';active=[x for x in r if x['start'][:10]==d];safe={x['installation_prefix'] for x in active if first[x['ot']]>=cut}-{x['installation_prefix'] for x in active if first[x['ot']]<cut}
            if safe:
                e=sorted(safe)[0];patch=root/'full_closure.csv';patchfile(patch,prefixes,d,[e]);act=root/'full_actual.csv';history(baseline,cut,act);repair('full_closure_repair',baseline,patch,d,cut,actual=act,seconds=a.repair_seconds);return
        raise AssertionError('No safe closure scenario found in this baseline')
    def group(rows):
        g=defaultdict(list)
        for r in rows:g[r['ot']].append(r)
        return g
    record('full_SAP_closure_repair',full_events)
    def full_block():
        s=load(baseline/'pilot_summary.json');base=day(s.get('planning_start') or min(x['date'] for x in read(baseline/'daily_load.csv')));r=read(baseline/'pilot_schedule.csv');prefixes={x['installation_prefix'] for x in read(baseline/'pilot_input.csv')};first={j:min(x['start'] for x in rr) for j,rr in group(r).items()}
        for dd in range(1,5):
            d=(base+timedelta(days=dd)).date().isoformat();cut=d+' 00:00';es={x['installation_prefix'] for x in r if x['start'][:10]==d and first[x['ot']]<cut}
            if es:
                patch=root/'full_block.csv';patchfile(patch,prefixes,d,[sorted(es)[0]]);act=root/'full_block_actual.csv';history(baseline,cut,act);repair('full_recovery_block',baseline,patch,d,cut,actual=act,blocked='already-started',seconds=a.repair_seconds);return
        raise AssertionError('No cross-day started OT found in published week')
    record('full_SAP_mandatory_recovery',full_block)
print(f"{sum(r['status']=='PASS' for r in results)}/{len(results)} test groups passed. Reports: {root}")
sys.exit(any(r['status']=='FAIL' for r in results))
