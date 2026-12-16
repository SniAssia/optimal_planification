"""V7: greedy construction + explicit OT-level large-neighborhood search.
Every local model uses the original V6 calendars, constraints and full-backlog objective.
Fixed scheduled OTs have a singleton start domain; fixed postponed OTs are omitted.
"""
from collections import Counter, defaultdict
from types import SimpleNamespace
import math,random,time
from scalable import Model, Chain
from validate_schedule import validate, mapping


def objective(m,ots,bundles):
    """Unrounded V6 minimization objective, evaluated from complete decoded plan.
    Stability omits the same constant baseline as the original formulation.
    """
    loads=Counter(m.fixed);occupation=set();priority=span=change=0
    total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));w=m.w
    jobs={j.id:j for j in ots}
    flex=getattr(m,"flexible",False)
    if getattr(m,"workforce",False):
        from workforce import State
        state=State(m,bundles)
    elif flex:
        from flexible import State,span as flex_span
        state=State(m,bundles)
    for b in bundles:
        j=jobs[b['ot']];active=set();omega=set()
        for o,p in zip(b['ops'],b['patterns']):
            active.update(p);omega.update(m.gs[o.center]);loads.update({key:count*(o.workers if getattr(m,"workforce",False) else 1) for key,count in Counter((o.center,t//m.day) for t in p).items()})
            occupation.update((o.installation,t) for t in p)
            if m.stability_slots:
                old=m.prior.get(o.id,());a=set(old)&m.stability_slots;s=set(old[:1])&m.stability_slots
                aa=set(p)&m.stability_slots;ss=set(p[:1])&m.stability_slots
                change+=len(aa^a)+len(ss^s)-len(a)-len(s)
        f=max(active)+1;priority+=j.priority*(m.H+1-f)/(m.H+1)
        first,last=min(active),max(active)
        if getattr(m,'workforce',False):
            prof=state.profiles[j.id]
            span+=len(active)+sum(first<=t<=last and t not in active and any(t in m.gs[k] and state.quota(k,t)-state.due[k,t]>=r for k,r in prof.mins.items()) for t in j.gap_exceptions)
        else:span+=flex_span(m,j,b,state) if flex else sum(first<=t<=last for t in omega)
    rates=[loads[key]/cap for key,cap in m.cap.items() if key[1]*m.day<m.H0];M=max(1,len(rates))
    terms=dict(useful=-w['useful']*sum(min(r,.5) for r in rates)/M,
               under=w['under']*sum(max(0,.3-r) for r in rates)/M,
               orange=w['orange']*sum(max(0,r-.5) for r in rates)/M,
               priority=-w['priority']*priority/n,occupation=w['occupation']*len(occupation)/total,
               span=w['span']*span/total,stability=w['stability']*change/total)
    return sum(terms.values()),terms


def catalog_and_seed(m,ots):
    """Generate chain domains without constructing the global constraint matrix."""
    if getattr(m,"flexible",False):return m.catalog_seed(ots)
    if m.conflicts:raise ValueError('; '.join(m.conflicts))
    ids=[o.id for j in ots for o in j.ops]
    if len(set(ids))!=len(ids) or len({j.id for j in ots})!=len(ots):raise ValueError('Duplicate IDs')
    bad={};catalog={};chains={};empty={}
    for j in ots:
        specs=m.chain_specs(j);aa=[m.candidate_starts(j,c,bad) for c in specs];catalog[j.id]=aa
        if not specs or not all(aa):empty[j.id]='No admissible start for at least one contiguous center chain on modeled grid';continue
        cs=[]
        for ops,starts in zip(specs,aa):
            offsets={};d=0
            for o in ops:offsets[o.id]=d;d+=o.duration
            cs.append(Chain(ops[0].center,ops,m.g[ops[0].center],starts,-1,[],d,offsets))
        chains[j.id]=cs
    _,seed=m.greedy_seed(ots,chains)
    return catalog,empty,seed


def neighborhoods(m,ots,catalog,incumbent,size,rng,iteration,allowed_ids=None):
    """Use whole OTs as the unit of relaxation. Include both scheduled and postponed."""
    eligible=[j for j in ots if catalog[j.id] and all(catalog[j.id])]
    if not eligible:return 'empty',set()
    selected={b['ot'] for b in incumbent};mp=mapping(incumbent)
    movable=[j for j in eligible if (allowed_ids is None or j.id in allowed_ids) and j.id not in m.required and not any(o.id in m.locked for o in j.ops)]
    if not movable:return 'empty',set()
    centers={j.id:{o.center for o in j.ops} for j in movable};prefixes={j.id:{o.installation for o in j.ops} for j in movable}
    priority={j.id:j.priority for j in movable};byid={j.id:j for j in movable};allids=list(byid)
    postponed=[j.id for j in movable if j.id not in selected];scheduled=[j.id for j in movable if j.id in selected]
    mode=['priority','center','installation','time_window','underloaded','random'][iteration%6]
    # Periodically pick a different anchor rather than repeatedly attacking the same bottleneck.
    if postponed:
        ranked=sorted(postponed,key=lambda i:(-priority[i],i));anchor=rng.choice(ranked[:max(1,min(20,len(ranked)))])
    else:anchor=rng.choice(allids)
    ac=centers[anchor];ap=prefixes[anchor]
    window=0
    if mode=='time_window':
        if scheduled:
            jj=byid[rng.choice(scheduled)];window=min(mp[o.id][0] for o in jj.ops)//m.day
        else:window=rng.randrange(max(1,m.H0//m.day))
    loads=Counter(m.fixed)
    if mode=='underloaded':
        for b in incumbent:
            for o,p in zip(b['ops'],b['patterns']):loads.update({key:count*(o.workers if getattr(m,"workforce",False) else 1) for key,count in Counter((o.center,t//m.day) for t in p).items()})
        options=[(loads[k,d]/cap,k,d) for (k,d),cap in m.cap.items() if d*m.day<m.H0 and any(k in centers[i] for i in postponed or allids)]
        if options:
            _,k,window=rng.choice(sorted(options)[:min(12,len(options))]);ac={k}
    if mode=='center':ac={rng.choice(sorted(ac))}
    if mode=='installation':ap={rng.choice(sorted(ap))}
    def rank(i):
        c=len(ac&centers[i]);p=len(ap&prefixes[i]);near=0
        if mode in ('time_window','underloaded') and i in selected:
            near=int(any(abs(t//m.day-window)<=2 for o in byid[i].ops for t in mp[o.id]))
        score={'priority':4*c+2*p+priority[i], 'center':8*c+2*p, 'installation':9*p+2*c,
               'time_window':5*c+3*p+5*near,'underloaded':8*c+2*p+3*near,'random':0}[mode]
        return score+rng.random()*1.1
    # Allocate room for both the work that blocks insertion and work we want to insert.
    q=min(size,len(allids));fixed={anchor};target_post=min(len(postponed),max(1,q//3))
    target_post-=int(anchor in postponed)
    fixed.update(sorted((i for i in postponed if i not in fixed),key=rank,reverse=True)[:max(0,target_post)])
    fixed.update(sorted((i for i in scheduled if i not in fixed),key=rank,reverse=True)[:q-len(fixed)])
    fixed.update(sorted((i for i in allids if i not in fixed),key=rank,reverse=True)[:q-len(fixed)])
    return mode,fixed


def solve_hybrid(m,ots,seconds=300,backend='cp-sat',*,neighborhood_size=24,iterations=30,local_seconds=12,seed=42,callback=None,initial=None,allowed_ids=None):
    """Time budget covers catalog, initialization and loop (best-effort: model build/solve may overrun).
    Return a feasible retained plan; no global bound or optimality gap is claimed.
    An externally supplied initial plan is required for mandatory/locked inputs.
    """
    if seconds<=0 or local_seconds<=0 or iterations<1 or neighborhood_size<1:raise ValueError('Invalid LNS parameters')
    begin=time.monotonic();deadline=begin+seconds;rng=random.Random(seed)
    catalog,empty,greedy=m.catalog_seed(ots,deadline) if getattr(m,"workforce",False) else catalog_and_seed(m,ots)
    current=greedy if initial is None else initial
    errors=validate(m,ots,current)
    if errors:raise ValueError('Cannot initialize feasible hybrid incumbent; provide validated initial schedule: '+str(errors[:5]))
    baseline,components=objective(m,ots,current);best=baseline;trace=[];accepted=0;solved=0
    base_count=len(current);base_ops=sum(len(b['ops']) for b in current);base_slots=sum(len(p) for b in current for p in b['patterns']);base_worker_slots=sum(len(p)*o.workers for b in current for o,p in zip(b['ops'],b['patterns']))
    init_seconds=time.monotonic()-begin
    stats=dict(eligible_input_ots=len(ots),catalog_chain_starts=sum(len(x) for aa in catalog.values() for x in aa),greedy_seed_ots=base_count,initialization_seconds=round(init_seconds,3),neighborhood_size=neighborhood_size,iterations_requested=iterations,local_seconds=local_seconds,seed=seed)
    if getattr(m,'flexible',False):
        stats['catalog_grid_starts']=stats.pop('catalog_chain_starts')
        stats['pattern_limit']=m.pattern_limit
    print(f'Initial feasible plan: {base_count} OTs, {base_ops} operations, objective={baseline:.8f}',flush=True)
    if callback:callback(current,trace,baseline,components)
    for it in range(iterations):
        remaining=deadline-time.monotonic()
        if remaining<=.2:break
        mode,free=neighborhoods(m,ots,catalog,current,neighborhood_size,rng,it,allowed_ids)
        if not free:break
        tick=time.monotonic();old=best
        # The local solver retains the complete original OT list for denominators.
        # Fixed selected OTs are constrained to their prior patterns, fixed postponed omitted.
        r,candidate,_=m.solve(ots,min(local_seconds,remaining),backend,incumbent=current,free_ids=free,catalog=catalog,deadline=deadline)
        row=dict(iteration=it+1,strategy=mode,free_ots=len(free),fixed_ots=len(ots)-len(free),solver_status=r.message,variables=m.stats.get('variables',0),constraints=m.stats.get('linear_constraints',0),hint_variables=m.stats.get('hint_variables',0),before_objective=old,candidate_objective=None,accepted=False,best_objective=best,selected_ots=len(current),elapsed_seconds=round(time.monotonic()-tick,3))
        if r.status in (2,4):
            raise RuntimeError(f"Neighborhood solver reported {r.message} despite a validated incumbent; inspect the model/hint rather than accepting an inconsistent result")
        if r.x is not None:
            solved+=1
            errors=validate(m,ots,candidate)
            # Enforce neighborhood boundary independently, including fixed postponements.
            before={b['ot']:tuple(map(tuple,b['patterns'])) for b in current if b['ot'] not in free}
            after={b['ot']:tuple(map(tuple,b['patterns'])) for b in candidate if b['ot'] not in free}
            if before!=after:errors.append('Fixed neighborhood decisions changed')
            if errors:raise RuntimeError(f'Neighborhood candidate rejected: {errors[:10]}')
            val,terms=objective(m,ots,candidate);row['candidate_objective']=val
            if val<best-1e-9:
                current=candidate;best=val;components=terms;accepted+=1;row['accepted']=True
        row.update(best_objective=best,selected_ots=len(current),elapsed_seconds=round(time.monotonic()-tick,3));trace.append(row)
        print(f"LNS {it+1:02d} {mode}: free={len(free)} {r.message}, accepted={row['accepted']}, best={best:.8f}, OTs={len(current)}, {row['elapsed_seconds']}s",flush=True)
        if callback:callback(current,trace,best,components)
    m.empty_reasons=empty;m.seed=greedy;m.stats={**stats,'iterations_completed':len(trace),'iterations_with_incumbent':solved,'accepted_improvements':accepted,'elapsed_seconds':round(time.monotonic()-begin,3)}
    errors=validate(m,ots,current)
    if errors:raise RuntimeError(f'Final hybrid schedule invalid: {errors[:10]}')
    meta=dict(baseline_objective=baseline,baseline_selected_ots=base_count,baseline_operations=base_ops,baseline_slots=base_slots,baseline_worker_slots=base_worker_slots,best_objective=best,objective_improvement=baseline-best,objective_components=components,global_optimality_proven=False,trace=trace)
    # status 1 means a feasible heuristic result, not a global CP-SAT FEASIBLE certificate.
    return SimpleNamespace(status=1,message='HYBRID_FEASIBLE',x=True,mip_gap=None,objective=best,best_bound=None),current,meta
