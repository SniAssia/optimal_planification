"""V9 event-driven installation repair. Explicit approval, exact history, strict V9 validation."""
import argparse,csv,json,math,time,shutil
from collections import Counter,defaultdict
from datetime import datetime,timedelta,date
from pathlib import Path
from model import OT,Op,prefix4,zone
from workforce import WorkforceModel,State
from workforce_calendar import build_calendar,positive_int
from office_calendar import bounds
from validate_schedule import validate,mapping
from hybrid import solve_hybrid,objective

class RecoveryRequired(ValueError): pass

def read(path):
    with open(path,newline='',encoding='utf-8-sig') as f:return list(csv.DictReader(f))
def write(path,rows,fields):
    with open(path,'w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
def slot(s,start,step):
    v=(datetime.fromisoformat(s)-start).total_seconds()/(60*step)
    if not v.is_integer():raise ValueError('Timestamp not aligned to slot: '+s)
    return int(v)
def stamp(t,start,step):return (start+timedelta(minutes=t*step)).isoformat(sep=' ',timespec='minutes')
def availability(path,start,step,H):
    a=defaultdict(set)
    for row in read(path):
        e=prefix4(row['installation_prefix']);lo=(datetime.fromisoformat(row['start'])-start).total_seconds()/60/step;hi=(datetime.fromisoformat(row['finish'])-start).total_seconds()/60/step
        if hi<=lo:raise ValueError('Invalid availability interval: '+str(row))
        a[e].update(range(max(0,math.ceil(lo)),min(H,math.floor(hi))))
    return dict(a)
def runs(p,D):
    r=[]
    for t in sorted(p):
        if not r or t!=r[-1][-1]+1 or t//D!=r[-1][-1]//D:r.append([])
        r[-1].append(t)
    return r

def decode(rows,ops,start,step,H):
    mp=defaultdict(set)
    for row in rows:
        oid=row['ot']+'-'+row['operation'];o=ops.get(oid)
        if o is None:raise ValueError('Unknown operation '+oid)
        lo,hi=slot(row['start'],start,step),slot(row['finish'],start,step)
        if not 0<=lo<hi<=H:raise ValueError('Invalid segment '+oid)
        if row.get('center',o.center)!=o.center or positive_int(row.get('required_workers',o.workers))!=o.workers:raise ValueError('Center/team mismatch '+oid)
        if row.get('installation_prefix',o.installation) and prefix4(row.get('installation_prefix',o.installation))!=o.installation:raise ValueError('Prefix mismatch '+oid)
        ts=set(range(lo,hi))
        if mp[oid]&ts:raise ValueError('Duplicate execution slots '+oid)
        mp[oid].update(ts)
    return {k:tuple(sorted(v)) for k,v in mp.items()}

def replace_days(old,patch,days,D,cut,H):
    scope={t for d in days for t in range(d*D,(d+1)*D)}
    if not scope or min(scope)<cut or max(scope)>=H:raise ValueError('Update dates must be whole future days inside horizon')
    if any(set(v)-scope for v in patch.values()):raise ValueError('Updated file must contain intervals only on declared update dates')
    new={e:(set(old.get(e,()))-scope)|set(patch.get(e,())) for e in set(old)|set(patch)}
    removed={e:set(old.get(e,()))-new[e] for e in new};added={e:new[e]-set(old.get(e,())) for e in new}
    return new,removed,added

def repair(m,ots,previous,removed,added,cut,published_end,seconds,backend,*,iterations=5,neighborhood_size=24,local_seconds=8,seed=42):
    """Repair unstarted affected or newly feasible OTs. Started OTs are mandatory and protected.
    No implicit authorization for interruption of an already-started chain.
    """
    begin=time.monotonic();deadline=begin+seconds;m.jobs={j.id:j for j in ots};old=mapping(previous)
    started={b['ot'] for b in previous if any(t<cut for p in b['patterns'] for t in p)}
    affected={b['ot'] for b in previous if any(set(p)&removed.get(o.installation,set()) for o,p in zip(b['ops'],b['patterns']))}
    if started&affected:raise RecoveryRequired('Installation closure conflicts with mandatory already-started OTs: '+', '.join(sorted(started&affected))+'; engineer-approved recovery required. No replacement schedule published.')
    opened={j.id for j in ots if any(added.get(o.installation,set()) & m.gs.get(o.center,set()) for o in j.ops)}
    published={b['ot'] for b in previous if min(p[0] for p in b['patterns'])<published_end}
    protected=started|(published-affected)
    # Provisional assignments stay intact unless affected or associated with a newly open prefix.
    movable=(affected|opened)-protected
    retained=[b for b in previous if b['ot'] not in affected]
    # Every retained assignment outside the authorized repair scope is fixed exactly.
    fixed_ids={b['ot'] for b in retained if b['ot'] not in movable}
    m.required=set(fixed_ids);m.locked={o.id:tuple(p) for b in retained if b['ot'] in fixed_ids for o,p in zip(b['ops'],b['patterns'])}
    m.prior=old;m.stability_slots=set(range(cut,published_end));m.freeze=cut
    # Never introduce a new assignment before the as-of timestamp; eligible newly opened/affected
    # OTs are the explicitly authorized exception to the frozen-week policy.
    for j in ots:
        if j.id in movable:j.release=max(j.release,cut)
    errors=validate(m,ots,retained)
    if errors:raise RecoveryRequired('Retained plan no longer satisfies V9 (e.g. dependent quota continuation). Engineer-approved wider repair required: '+ '; '.join(errors[:12]))
    # Existing V9 candidate generator constructs a feasible repair seed using all retained work.
    current=list(retained);state=State(m,current);total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));M=max(1,sum(d*m.day<m.H0 for k,d in m.cap))
    selected={b['ot'] for b in current}
    # Allocate time for LNS even if many candidates exist.
    seed_deadline=begin+seconds*.45
    for j in sorted((j for j in ots if j.id in movable-selected),key=lambda j:(-j.priority,j.id)):
        if time.monotonic()>=seed_deadline:break
        best=None;gain=0
        for b in m.candidates(j,state,seed_deadline):
            v=m.gain(j,b,state,total,n,M)
            if v>gain+1e-12:gain=v;best=b
        if best is not None:
            candidate=current+[best]
            if not validate(m,ots,candidate):current=candidate;state.add(best)
    score,terms=objective(m,ots,current);meta={'baseline_objective':score,'best_objective':score,'trace':[],'objective_components':terms,'global_optimality_proven':False}
    remain=deadline-time.monotonic()
    if movable and remain>0.3:
        _,current,meta=solve_hybrid(m,ots,remain,backend,initial=current,allowed_ids=movable,iterations=iterations,neighborhood_size=neighborhood_size,local_seconds=local_seconds,seed=seed)
    errors=validate(m,ots,current)
    if errors:raise RecoveryRequired('Final candidate invalid: '+str(errors[:12]))
    final=mapping(current)
    if any(tuple(t for t in final.get(o,()) if t<cut)!=tuple(t for t in old.get(o,()) if t<cut) for o in set(old)|set(final)):raise RecoveryRequired('Actual execution changed')
    return current,dict(affected=sorted(affected),newly_available_candidates=sorted(opened),started=sorted(started),protected=sorted(protected),fixed=sorted(fixed_ids),movable=sorted(movable),**meta)

def main(a):
    prev=Path(a.previous);out=Path(a.output)
    if out.exists():raise ValueError('Output directory already exists; use a new versioned directory')
    if not a.approve_exception:raise ValueError('Explicit --approve-exception is required to propose a repair of the frozen week')
    out.mkdir(parents=True)
    try:
        summary=json.loads((prev/'pilot_summary.json').read_text());step=int(summary['slot_minutes']);D=1440//step;days=int(summary['calendar_days']);H=days*D;H0=int(summary['planning_days'])*D
        start=datetime.fromisoformat(a.start or summary.get('planning_start') or min(r['date'] for r in read(prev/'daily_load.csv')))
        if start.weekday()!=0 or start.time()!=datetime.min.time():raise ValueError('Published horizon must start Monday at midnight')
        cut=slot(a.as_of,start,step);published_end=7*D
        if not 0<=cut<published_end:raise ValueError('This repair CLI covers the current published week only')
        if a.seconds<=0:raise ValueError('Positive time budget required')
        data=read(prev/'pilot_input.csv');groups=defaultdict(list)
        for r in data:groups[r['ot']].append(r)
        ots=[]
        for j,rows in groups.items():
            ops=[Op(j+'-'+r['operation'],r['work_center'],r['full_location'],round(float(r['modeled_hours'])*60/step),positive_int(r['required_workers'])) for r in sorted(rows,key=lambda r:int(r['operation']))]
            release=max(0,(date.fromisoformat(rows[0]['atpl_reference'])-start.date()).days*D)
            ots.append(OT(j,ops,float(rows[0]['global_priority']),release))
        opmap={o.id:o for j in ots for o in j.ops};oldmp=decode(read(prev/'pilot_schedule.csv'),opmap,start,step,H)
        expected={o:tuple(t for t in p if t<cut) for o,p in oldmp.items() if any(t<cut for t in p)}
        if a.actual_execution:
            actual=decode(read(a.actual_execution),opmap,start,step,H)
            if actual!=expected:raise RecoveryRequired('Actual execution differs from published past or includes future slots. This version cannot reconcile deviations; engineer-approved residual recovery required.')
        elif not a.assume_executed_as_planned:raise ValueError('Supply actual execution or explicitly use the demo assumption')
        if a.previous_synthetic:
            if not summary.get('synthetic_availability') or not summary.get('initial_planning_only'):raise ValueError('Synthetic old availability is only valid for an initial synthetic plan; use the saved effective snapshot for later repairs')
            old={o.installation:set(range(H)) for o in opmap.values()}
        else:old=availability(a.previous_availability,start,step,H)
        if summary.get('calendar_exceptions_supplied') and not a.calendar_exceptions:raise ValueError('Provide the same previous calendar exceptions file')
        N,B,E=build_calendar(summary['headcounts'],start,days,step,a.calendar_exceptions)
        kw=dict(window=H0,fixed=B,external_locations=E,office_bounds=bounds(step),slots_per_day=D,start_stride=int(summary['start_stride_minutes'])//step,workers=a.workers,pattern_limit=a.pattern_limit,weights=summary.get('weights'))
        oldmodel=WorkforceModel(N,H,authorized=old,**kw);oldmodel.jobs={j.id:j for j in ots}
        previous=[oldmodel.bundle(j,{o.id:oldmp[o.id] for o in j.ops}) for j in ots if any(o.id in oldmp for o in j.ops)]
        errors=validate(oldmodel,ots,previous)
        if errors:raise ValueError('Previous plan not valid with supplied old input: '+str(errors[:12]))
        patch=availability(a.updated_availability,start,step,H);ds={(date.fromisoformat(d)-start.date()).days for d in a.update_date}
        new,removed,added=replace_days(old,patch,ds,D,cut,H)
        changes=[]
        for e in sorted(new):
            for typ,ss in [('1->0',removed[e]),('0->1',added[e])]:
                for p in runs(ss,D):changes.append(dict(installation_prefix=e,change=typ,start=stamp(p[0],start,step),finish=stamp(p[-1]+1,start,step),slots=len(p)))
        write(out/'availability_changes.csv',changes,['installation_prefix','change','start','finish','slots'])
        # Save the effective authorization snapshot for the next event, not just the patch.
        write(out/'installation_availability.csv',[dict(installation_prefix=e,start=stamp(p[0],start,step),finish=stamp(p[-1]+1,start,step)) for e in sorted(new) for p in runs(new[e],D)],['installation_prefix','start','finish'])
        m=WorkforceModel(N,H,authorized=new,**kw)
        plan,meta=repair(m,ots,previous,removed,added,cut,published_end,a.seconds,a.backend,iterations=a.iterations,neighborhood_size=a.neighborhood_size,local_seconds=a.local_seconds)
        final=mapping(plan);oldids={b['ot'] for b in previous};newids={b['ot'] for b in plan};diff=[]
        for j in ots:
            changed=any(oldmp.get(o.id)!=final.get(o.id) for o in j.ops)
            if not changed:continue
            before=[t for o in j.ops for t in oldmp.get(o.id,())];after=[t for o in j.ops for t in final.get(o.id,())]
            action='MOVED' if j.id in oldids&newids else 'ADDED' if j.id in newids else 'POSTPONED'
            diff.append(dict(ot=j.id,action=action,affected_by_closure=j.id in meta['affected'],newly_available_candidate=j.id in meta['newly_available_candidates'],old_start=stamp(min(before),start,step) if before else '',new_start=stamp(min(after),start,step) if after else '',old_finish=stamp(max(before)+1,start,step) if before else '',new_finish=stamp(max(after)+1,start,step) if after else '',in_current_week=bool(after and min(after)<published_end)))
        write(out/'replan_changes.csv',diff,['ot','action','affected_by_closure','newly_available_candidate','old_start','new_start','old_finish','new_finish','in_current_week'])
        schedule=[];load=Counter(m.fixed)
        for b in plan:
            for o,p in zip(b['ops'],b['patterns']):
                for t in p:load[o.center,t//D]+=o.workers
                for seq,v in enumerate(runs(p,D),1):schedule.append(dict(ot=b['ot'],operation=o.id.split('-')[-1],center=o.center,full_location=o.location,installation_prefix=o.installation,segment=seq,start=stamp(v[0],start,step),finish=stamp(v[-1]+1,start,step),hours=len(v)*step/60,required_workers=o.workers,person_hours=len(v)*step/60*o.workers,period='3-week' if v[0]<H0 else 'look-ahead'))
        write(out/'pilot_schedule.csv',schedule,['ot','operation','center','full_location','installation_prefix','segment','start','finish','hours','required_workers','person_hours','period'])
        daily=[]
        for k in sorted(summary['headcounts']):
            for d in range(days):
                cap=m.cap[k,d];l=load[k,d];daily.append(dict(center=k,date=stamp(d*D,start,step)[:10],capacity_hours=cap*step/60,routine_cap_hours=m.Q.get((k,d),0)*step/60,routine_window_hours=len(m.days[k,d])*step/60,nominal_headcount=summary['headcounts'][k],capacity_unit='person-hours',reserve_hours=(cap-l)*step/60,fixed_hours=m.fixed[k,d]*step/60,load_hours=l*step/60,load_rate=round(l/cap,6) if cap else '',zone=zone(l,cap),period='3-week' if d*D<H0 else 'look-ahead'))
        write(out/'daily_load.csv',daily,list(daily[0]));shutil.copyfile(prev/'pilot_input.csv',out/'pilot_input.csv')
        for name in ['backlog_audit.csv','data_quality.csv']:
            if (prev/name).exists():shutil.copyfile(prev/name,out/name)
        excluded=[r for r in read(prev/'postponed.csv') if r['ot'] not in groups] if (prev/'postponed.csv').exists() else []
        write(out/'postponed.csv',excluded+[dict(ot=j.id,reason='Not selected in restricted repair; not proof of infeasibility',category='NOT_SELECTED') for j in ots if j.id not in newids],['ot','reason','category'])
        # Do not copy stale initial-solver metrics as if they described the repaired plan.
        keep=['headcounts','slot_minutes','start_stride_minutes','calendar_days','planning_days','capacity_unit','duration_unit','weights','office_hours','reserve_policy','calendar_exceptions_supplied']
        report={k:summary[k] for k in keep if k in summary};report.update(planning_start=start.date().isoformat(),backend=a.backend,synthetic_availability=bool(summary.get('synthetic_availability')),initial_planning_only=False,schedule_generated=True,approval_status='DRAFT_REQUIRES_ENGINEER_VALIDATION',as_of=a.as_of,history_assumed=a.assume_executed_as_planned,selected_ots=len(newids),operations=len(final),hard_violations=0,max_daily_rate=max((l/m.cap[key] for key,l in load.items() if m.cap[key]),default=0),changes=dict(Counter(r['action'] for r in diff)),**meta)
        (out/'pilot_summary.json').write_text(json.dumps(report,indent=2,ensure_ascii=False));print(json.dumps({k:report[k] for k in ['selected_ots','changes','hard_violations','max_daily_rate','approval_status']},indent=2))
    except Exception as exc:
        for name in ['pilot_schedule.csv','daily_load.csv','pilot_summary.json','replan_changes.csv']:(out/name).unlink(missing_ok=True)
        (out/'recovery_required.json').write_text(json.dumps(dict(schedule_generated=False,error=str(exc),approval_status='BLOCKED'),indent=2));raise

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--previous',required=True);p.add_argument('--output',required=True);p.add_argument('--start');p.add_argument('--as-of',required=True);p.add_argument('--update-date',action='append',required=True);p.add_argument('--updated-availability',required=True);p.add_argument('--approve-exception',action='store_true');p.add_argument('--calendar-exceptions');g=p.add_mutually_exclusive_group(required=True);g.add_argument('--previous-availability');g.add_argument('--previous-synthetic',action='store_true');g=p.add_mutually_exclusive_group(required=True);g.add_argument('--actual-execution');g.add_argument('--assume-executed-as-planned',action='store_true');p.add_argument('--backend',choices=['scipy','cp-sat'],default='cp-sat');p.add_argument('--seconds',type=float,default=120);p.add_argument('--workers',type=int,default=4);p.add_argument('--pattern-limit',type=int,default=80);p.add_argument('--iterations',type=int,default=5);p.add_argument('--neighborhood-size',type=int,default=24);p.add_argument('--local-seconds',type=float,default=8);main(p.parse_args())
