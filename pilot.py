"""Hybrid V9 workforce schedule on the entire eligible SAP backlog (default), or an explicit sample."""
import argparse,csv,json,math,time
from pathlib import Path
from datetime import datetime,timedelta
from collections import Counter
from scalable import Model
from workforce import WorkforceModel
from workforce_calendar import build_calendar,positive_int
from hybrid import solve_hybrid,objective
from model import Op,OT,prefix4,zone
from read_sap import extract,date
from validate_schedule import validate
from office_calendar import bounds
P=Path(__file__).parent
IDS=['4003042115','4003042196','4002882407','4002701780']

def write(path,rows,fields):
    with path.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)

def main(a):
    if a.fixed_reserve or a.method!='hybrid' or a.build_only:raise ValueError('V9 supports flexible workforce hybrid initial planning only')
    tick=time.monotonic();out=Path(a.output);out.mkdir(parents=True,exist_ok=True)
    # Clear only generated result files, never user data, so a failed run cannot be mistaken for an old schedule.
    for f in ['pilot_schedule.csv','daily_load.csv','pilot_summary.json','postponed.csv','backlog_audit.csv','pilot_input.csv','data_quality.csv','lns_trace.csv','hybrid_progress.json']:
        (out/f).unlink(missing_ok=True)
    orders,centers,raw=extract(a.sap_folder)
    start=datetime.fromisoformat(a.start);step=a.slot_minutes
    if step<=0 or 1440%step or a.start_stride_minutes<step or a.start_stride_minutes%step or start.time()!=datetime.min.time() or a.days<21 or a.seconds<=0 or a.workers<1:raise ValueError('Invalid time grid, solver settings or horizon')
    office=bounds(step);D=1440//step;H=a.days*D;H0=21*D;ages={};dates={}
    for j,r in orders.items():
        try:dates[j]=datetime.fromisoformat(date(r['I'])).date();ages[j]=max(0,(start.date()-dates[j]).days)
        except (ValueError,TypeError,KeyError):pass
    routine={j for j,rs in raw.items() if rs and {r.get('E') for r in rs}<={'2','3','4'}}
    maximum=max(1,max((ages[j] for j in routine if j in ages),default=0))
    def prep_priority(j):
        ps={r.get('E') for r in raw.get(j,[]) if 'CONF' not in r.get('K','').split()}
        return .8*max(({2:1,3:2/3,4:1/3}.get(int(p),0) for p in ps if p and p.isdigit()),default=0)+.2*ages.get(j,0)/maximum
    requested=list(dict.fromkeys(a.ots)) if a.ots else sorted(orders,key=lambda j:(-prep_priority(j),j))
    ots=[];physical={};data=[];excluded=[];audit=[];quality=[];eligible_remaining=0
    print(f'Extracted {len(orders)} status/type candidates; {len(routine)} P2–P4 candidates. Preparing {len(requested)} OTs...',flush=True)
    for j in requested:
        rs=[r for r in raw.get(j,[]) if 'CONF' not in r.get('K','').split()]
        issue=[];kind='DATA_QUALITY';localdata=[];localphysical={};ops=[];p=None;priority=None
        if j not in orders:issue.append('OT not in status/type eligible set');kind='NOT_ELIGIBLE'
        elif j not in routine:issue.append('No operation records or priority outside P2–P4');kind='NOT_ELIGIBLE' if raw.get(j) else 'DATA_QUALITY'
        else:
            eligible_remaining+=len(rs)
            if not rs:issue.append('No remaining operations under CONF status rule');kind='NO_REMAINING'
            ps={r.get('E') for r in rs}
            if len(ps)!=1 and rs:issue.append('Mixed priority among remaining operations; engineer review required')
            if j not in ages:issue.append('Missing/invalid Date début planifiée (ATPL reference)')
            if len(ps)==1 and next(iter(ps)) in ('2','3','4'):
                p=int(next(iter(ps)));priority=prep_priority(j)
            try:rs=sorted(rs,key=lambda r:int(r['I']))
            except (ValueError,KeyError,TypeError):issue.append('Invalid SAP operation sequence')
            seen=set()
            for r in rs:
                opid=r.get('I','');opissues=[];d=None;pre=None;team=None;headcount=None;k=r.get('D','');e=r.get('C','')
                try:
                    if not opid or int(opid)<0:raise ValueError()
                    # canonical numeric sequence for duplicate detection (0010 == 10).
                    if int(opid) in seen:opissues.append('Duplicate operation identifier')
                    seen.add(int(opid))
                except (ValueError,TypeError):opissues.append('Invalid operation identifier')
                try:
                    d=float(r.get('H',''))
                    if not math.isfinite(d) or d<=0:raise ValueError()
                except (ValueError,TypeError):opissues.append('Missing/zero/invalid normal duration')
                if r.get('Q') not in ('H','HRE'):opissues.append('Unsupported duration unit')
                try:pre=prefix4(e)
                except ValueError:opissues.append('Invalid installation prefix')
                try:
                    cr=centers[k]
                    try:headcount=positive_int(cr.get('F',''));localphysical[k]=headcount
                    except (ValueError,TypeError,OverflowError):opissues.append('Missing/invalid work-center headcount');headcount=0
                    try:team=positive_int(r.get('G',''))
                    except (ValueError,TypeError,OverflowError):opissues.append('Missing/invalid Nombre (required workers)');team=0
                    if team>headcount:opissues.append('Required team exceeds nominal center headcount')
                    # Legacy SAP shift retained for audit, not used for scheduling.
                    try:
                        x=round(float(cr['D'])*1440);z=round(float(cr['E'])*1440)
                        sap_shift=f'{x//60:02}:{x%60:02}-{z//60:02}:{z%60:02}'
                    except (ValueError,KeyError,TypeError,OverflowError):sap_shift='Unavailable'
                except KeyError:opissues.append('Unknown work center')
                if opissues:
                    issue.extend(opissues);quality.append(dict(ot=j,operation=opid,center=k,raw_required_workers=r.get('G',''),nominal_headcount=headcount,raw_duration=r.get('H',''),issues='; '.join(opissues)));continue
                slots=math.ceil(d*60/step-1e-9)
                ops.append(Op(j+'-'+opid,k,e,slots,team))
                try: sap_work=float(r.get('N',''));work_matches=math.isfinite(sap_work) and r.get('M') in ('H','HRE') and abs(sap_work-d*team)<1e-6
                except (ValueError,TypeError):sap_work=None;work_matches=False
                localdata.append(dict(ot=j,operation=opid,work_center=k,full_location=e,installation_prefix=pre,duration_hours=d,modeled_hours=slots*step/60,required_workers=team,nominal_headcount=headcount,original_person_hours=d*team,modeled_person_hours=slots*step/60*team,sap_work=sap_work,sap_work_unit=r.get('M',''),sap_work_matches_duration_times_team=work_matches,priority=f'P{p}' if p else '',atpl_reference=dates[j].isoformat() if j in dates else '',age_days=ages.get(j,''),global_priority=priority,user_status=orders[j]['B'],nominal_shift='08:00-18:00',sap_original_shift=sap_shift))
        if not issue and not ops:issue.append('No remaining operation');kind='NO_REMAINING'
        if issue:
            reason='; '.join(sorted(set(issue)));excluded.append(dict(ot=j,reason=reason,category=kind));audit.append(dict(ot=j,remaining_operations=len(rs),status=kind,reason=reason));continue
        release=max(0,(dates[j]-start.date()).days*D)
        if a.limit is not None and len(ots)>=a.limit:
            excluded.append(dict(ot=j,reason='Explicit sample limit',category='NOT_IN_SAMPLE'));audit.append(dict(ot=j,remaining_operations=len(rs),status='NOT_IN_SAMPLE',reason='Explicit sample limit'));continue
        ots.append(OT(j,ops,priority,release));data.extend(localdata);physical.update(localphysical);audit.append(dict(ot=j,remaining_operations=len(rs),status='VALID_INPUT',reason=''))
    headcounts=physical;availability,fixed,locations=build_calendar(headcounts,start,a.days,step,a.calendar_exceptions)
    fields=['ot','operation','work_center','full_location','installation_prefix','duration_hours','modeled_hours','required_workers','nominal_headcount','original_person_hours','modeled_person_hours','sap_work','sap_work_unit','sap_work_matches_duration_times_team','priority','atpl_reference','age_days','global_priority','user_status','nominal_shift','sap_original_shift']
    write(out/'pilot_input.csv',data,fields);write(out/'backlog_audit.csv',audit,['ot','remaining_operations','status','reason']);write(out/'data_quality.csv',quality,['ot','operation','center','raw_required_workers','nominal_headcount','raw_duration','issues'])
    base=dict(planning_start=start.date().isoformat(),backend=a.backend,status_type_candidates=len(orders),priority_candidates=len(routine),requested_ots=len(requested),candidate_remaining_operations=eligible_remaining,valid_input_ots=len(ots),valid_input_operations=len(data),excluded_by_category=dict(Counter(r['category'] for r in excluded)),requested_original_hours=round(sum(r['duration_hours'] for r in data),6),requested_modeled_hours=round(sum(r['modeled_hours'] for r in data),6),requested_original_person_hours=round(sum(r['original_person_hours'] for r in data),6),requested_modeled_person_hours=round(sum(r['modeled_person_hours'] for r in data),6),sap_work_mismatch_operations=sum(not r['sap_work_matches_duration_times_team'] for r in data),headcounts=headcounts,capacity_unit='person-hours',duration_unit='execution hours',slot_minutes=step,start_stride_minutes=a.start_stride_minutes,synthetic_availability=a.synthetic_availability,calendar_days=a.days,planning_days=21,preprocessing_seconds=round(time.monotonic()-tick,3),initial_planning_only=True,office_hours='08:00-18:00',reserve_policy='flexible aggregate workforce capacity',default_routine_hours='08:00-18:00 eligible; aggregate daily cap 80%',daily_cap_fraction=0.8,calendar_exceptions_supplied=bool(a.calendar_exceptions),calendar_policy='Monday–Friday office hours; SAP shifts retained for audit only; other holidays/absences not inferred')
    def summary(**kw):
        result={**base,**kw};(out/'pilot_summary.json').write_text(json.dumps(result,indent=2,ensure_ascii=False));print(json.dumps(result,indent=2,ensure_ascii=False),flush=True)
    print(f'Valid input: {len(ots)} OTs / {len(data)} operations; {len(excluded)} excluded or outside sample. Reports saved to {out}.',flush=True)
    if a.preprocess_only or not ots:
        write(out/'postponed.csv',excluded,['ot','reason','category']);summary(solver_message='PREPROCESS_ONLY' if a.preprocess_only else 'NO_VALID_INPUT');return
    prefixes={o.installation for j in ots for o in j.ops}
    if a.synthetic_availability:auth={e:set(range(H)) for e in prefixes}
    else:
        auth={}
        with open(a.availability,newline='',encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                e=prefix4(row['installation_prefix']);x=datetime.fromisoformat(row['start']);z=datetime.fromisoformat(row['finish'])
                if z<=x:raise ValueError(f'Invalid availability: {row}')
                lo=max(0,math.ceil((x-start).total_seconds()/60/step));hi=min(H,math.floor((z-start).total_seconds()/60/step));auth.setdefault(e,set()).update(range(lo,hi))
    # Persist original real authorization and calendar input alongside the plan for repair.
    import shutil
    if not a.synthetic_availability:shutil.copyfile(a.availability,out/'installation_availability.csv')
    if a.calendar_exceptions:shutil.copyfile(a.calendar_exceptions,out/'calendar_exceptions.csv')
    m=WorkforceModel(availability,H,window=H0,authorized=auth,fixed=fixed,external_locations=locations,office_bounds=office,slots_per_day=D,start_stride=a.start_stride_minutes//step,workers=a.workers,log=a.log,pattern_limit=a.pattern_limit)
    meta={}
    if a.method=='hybrid' and not a.build_only:
        print(f"Hybrid V9 workforce, office hours 08:00–18:00, flexible aggregate reserve: {len(ots)} OTs, {len(data)} operations, slot={step} min, start stride={a.start_stride_minutes} min.",flush=True)
        def progress(plan,trace,score,terms):
            if trace:write(out/'lns_trace.csv',trace,list(trace[0]))
            # Checkpoint best exact active slots and objective after every iteration (atomic replace).
            temp=out/'hybrid_progress.tmp';temp.write_text(json.dumps(dict(objective=score,components=terms,iterations=len(trace),selected_ots=len(plan),orders=[dict(ot=b['ot'],operations={o.id:list(p) for o,p in zip(b['ops'],b['patterns'])}) for b in plan]),ensure_ascii=False));temp.replace(out/'hybrid_progress.json')
        r,b,meta=solve_hybrid(m,ots,a.seconds,a.backend,neighborhood_size=a.neighborhood_size,iterations=a.iterations,local_seconds=a.local_seconds,seed=a.seed,callback=progress)
        meta.pop('trace',None)
        source='HYBRID_LNS' if m.stats['accepted_improvements'] else 'GREEDY_VALIDATED_BASELINE'
    else:
        print(f'Building operation-level model: {len(ots)} OTs, {len(data)} operations, slot={step} min, independent start stride={a.start_stride_minutes} min. No Cartesian product.',flush=True)
        r,b,n=m.solve(ots,a.seconds,a.backend,build_only=a.build_only)
        source='SOLVER'
    stats=dict(method=a.method,solver_status=int(r.status),solver_message=str(r.message),gap=getattr(r,'mip_gap',None),objective=getattr(r,'objective',None),best_bound=getattr(r,'best_bound',None),model_stats=m.stats,weights=m.w,installation_prefixes=len(prefixes),prefixes_without_authorization=sorted(prefixes-set(auth)),**meta)
    if r.x is None:
        if not a.build_only and r.status in (1,3) and getattr(m,'seed',[]):
            b=m.seed;source='GREEDY_VALIDATED_FALLBACK';print('Solver returned no incumbent; exporting independently validated greedy seed.',flush=True)
        else:
            write(out/'postponed.csv',excluded,['ot','reason','category']);summary(**stats,schedule_generated=False);return
    errors=validate(m,ots,b)
    if errors:
        summary(**stats,schedule_generated=False,hard_violations=len(errors),validation_errors=errors[:100]);raise RuntimeError(f'Independent validator rejected solution: {errors[:20]}')
    def stamp(t):return (start+timedelta(minutes=t*step)).isoformat(sep=' ',timespec='minutes')
    schedule=[];daily=[];occupied=Counter();execution_slots=0;lookahead_execution_slots=0;installations=set();selected={q['ot'] for q in b}
    for q in b:
        for o,p in zip(q['ops'],q['patterns']):
            runs=[]
            for t in p:
                if not runs or t!=runs[-1][-1]+1 or t//D!=runs[-1][-1]//D:runs.append([])
                runs[-1].append(t)
            for seq,v in enumerate(runs,1):schedule.append(dict(ot=q['ot'],operation=o.id.split('-')[-1],center=o.center,full_location=o.location,installation_prefix=o.installation,segment=seq,start=stamp(v[0]),finish=stamp(v[-1]+1),hours=len(v)*step/60,required_workers=o.workers,person_hours=len(v)*step/60*o.workers,period='3-week' if v[0]<H0 else 'look-ahead'))
            execution_slots+=len(p);lookahead_execution_slots+=sum(t>=H0 for t in p)
            for t in p:occupied[o.center,t]+=o.workers
            installations.update((o.installation,t) for t in p)
    load=Counter(m.fixed)
    for (k,t),n in occupied.items():load[k,t//D]+=n
    for k in sorted(headcounts):
        for day in range(a.days):
            cap=m.cap[k,day];l=load[k,day];daily.append(dict(center=k,date=stamp(day*D)[:10],capacity_hours=cap*step/60,routine_cap_hours=m.Q.get((k,day),0)*step/60,routine_window_hours=len(m.days[k,day])*step/60,nominal_headcount=headcounts[k],capacity_unit='person-hours',reserve_hours=(cap-l)*step/60,fixed_hours=m.fixed[k,day]*step/60,load_hours=l*step/60,load_rate=round(l/cap,6) if cap else '',zone=zone(l,cap),period='3-week' if day<21 else 'look-ahead'))
    postponed=excluded+[dict(ot=j.id,reason=m.empty_reasons.get(j.id,'Not selected; competition, dependencies or objective trade-off not individually diagnosed'),category='NO_CHAIN_START' if j.id in m.empty_reasons else 'NOT_SELECTED') for j in ots if j.id not in selected]
    write(out/'pilot_schedule.csv',schedule,['ot','operation','center','full_location','installation_prefix','segment','start','finish','hours','required_workers','person_hours','period']);write(out/'daily_load.csv',daily,list(daily[0]) if daily else ['center','date']);write(out/'postponed.csv',postponed,['ot','reason','category'])
    summary(**stats,decoded_objective=objective(m,ots,b)[0],schedule_generated=True,schedule_source=source,selected_ots=len(b),postponed_valid_ots=len(ots)-len(b),operations=sum(len(q['ops']) for q in b),hours=execution_slots*step/60,execution_hours=execution_slots*step/60,person_hours=sum(occupied.values())*step/60,lookahead_hours=lookahead_execution_slots*step/60,lookahead_person_hours=sum(n for (k,t),n in occupied.items() if t>=H0)*step/60,peak_simultaneous_workers={k:max((occupied[c,t]+m.B[c,t] for c,t in m.N if c==k),default=0) for k in headcounts},installation_active_hours=len(installations)*step/60,hard_violations=0,office_hour_violations=0,max_daily_rate=max((l/m.cap[key] for key,l in load.items() if m.cap[key]),default=0),zones_regular=dict(Counter(x['zone'] for x in daily if x['period']=='3-week')),postponed_by_category=dict(Counter(x['category'] for x in postponed)),orders=[dict(ot=q['ot'],start=stamp(min(p[0] for p in q['patterns'])),finish=stamp(q['finish'])) for q in b])

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('sap_folder');p.add_argument('--backend',choices=['scipy','cp-sat'],default='cp-sat');p.add_argument('--start',default='2026-12-21');p.add_argument('--days',type=int,default=49);p.add_argument('--slot-minutes',type=int,default=6);p.add_argument('--start-stride-minutes',type=int,default=60);p.add_argument('--seconds',type=int,default=300);p.add_argument('--method',choices=['hybrid','global'],default='hybrid');p.add_argument('--neighborhood-size',type=int,default=24);p.add_argument('--iterations',type=int,default=30);p.add_argument('--local-seconds',type=float,default=12);p.add_argument('--seed',type=int,default=42);p.add_argument('--workers',type=int,default=4);p.add_argument('--ots',nargs='+',help='Optional explicit subset; default is entire eligible backlog');p.add_argument('--limit',type=int,help='Optional priority-sorted cap on valid input OTs');p.add_argument('--output',default=str(P/'outputs'));p.add_argument('--fixed-reserve',action='store_true',help='Legacy fixed earliest routine window');p.add_argument('--pattern-limit',type=int,default=80,help='Maximum candidate OT patterns per free OT (flexible LNS)');p.add_argument('--calendar-exceptions',help='Optional declared UNAVAILABLE/FIXED workforce intervals CSV');p.add_argument('--preprocess-only',action='store_true');p.add_argument('--build-only',action='store_true');p.add_argument('--log',action='store_true');g=p.add_mutually_exclusive_group(required=True);g.add_argument('--availability');g.add_argument('--synthetic-availability',action='store_true');args=p.parse_args();
    if args.limit is not None and args.limit<1:p.error('--limit must be positive')
    main(args)
