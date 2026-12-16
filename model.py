"""V6 reference solver: exact execution patterns on a fixed routine calendar.
Small-instance prototype; optional start-grid restriction is explicit.
Time units are integer slots. Default solver SciPy/HiGHS; optional CP-SAT.
"""
from dataclasses import dataclass, field
from collections import defaultdict, Counter
from itertools import product
from bisect import bisect_left
from types import SimpleNamespace
import math
import numpy as np
from scipy.optimize import milp, Bounds, LinearConstraint
from scipy.sparse import coo_matrix


def prefix4(code):
    parts=[p.strip().upper() for p in str(code or '').split('-')]
    if len(parts)<4 or not all(parts[:4]):
        raise ValueError(f'Invalid technical location: {code!r}')
    return '-'.join(parts[:4])


def zone(load,capacity):
    if not capacity: return 'NO_CAPACITY' if not load else 'FORBIDDEN'
    if 5*load>4*capacity: return 'FORBIDDEN'
    if 10*load<3*capacity: return 'UNDER'
    return 'GREEN' if 2*load<=capacity else 'ORANGE'

@dataclass(frozen=True)
class Op:
    id:str
    center:str
    location:str
    duration:int
    workers:int=1  # V9 fixed simultaneous team size; duration remains execution slots
    @property
    def installation(self): return prefix4(self.location)

@dataclass
class OT:
    id:str
    ops:list
    priority:float=1.0
    release:int=0
    dependencies:tuple=()
    wait:tuple=() # same-center links allowed to wait for confirmed technical dependency
    # Explicit OT-wide idle exceptions are separately supplied as authorized slots.
    gap_exceptions:frozenset=field(default_factory=frozenset)

DEFAULT_WEIGHTS=dict(useful=20.,priority=3.,under=8.,orange=4.,occupation=.2,span=.1,stability=1.)

class Model:
    def __init__(self, physical, horizon, *, window=None, authorized, routine=None,
                 fixed=(), frozen=0, locked=None, required=(), prior=None,
                 incompat=(), exceptional=False, slots_per_day=1440,
                 start_stride=1, weights=None, max_combinations=2_000_000, stability_slots=None, office_bounds=None, flexible=False):
        self.H=horizon; self.H0=horizon if window is None else window; self.day=slots_per_day
        if not 0<self.H0<=self.H or not 0<=frozen<=self.H0 or start_stride<1: raise ValueError('Invalid horizon or stride')
        self.c={k:set(v) for k,v in physical.items()}; self.B=set(fixed)
        self.office_bounds=office_bounds; self.flexible=flexible
        if office_bounds is not None:
            a,b=office_bounds
            if not 0<=a<b<=self.day:raise ValueError('Invalid office boundaries')
            if any(not a<=t%self.day<b for ss in self.c.values() for t in ss):raise ValueError('Physical availability outside office hours')
            if any(not a<=t%self.day<b for k,t in self.B):raise ValueError('Fixed commitment outside office hours')
        self.A={}
        for code,slots in authorized.items(): self.A.setdefault(prefix4(code),set()).update(slots)
        self.freeze=frozen; self.locked={k:tuple(v) for k,v in (locked or {}).items()}
        self.required=set(required); self.prior={k:tuple(v) for k,v in (prior or {}).items()}
        self.stability_slots=set(stability_slots) if stability_slots is not None else (set(range(frozen or horizon)) if prior else set())
        self.incompat=[tuple(p) for p in incompat]; self.exceptional=exceptional
        self.stride=start_stride; self.max_combinations=max_combinations
        self.w={**DEFAULT_WEIGHTS,**(weights or {})}
        if any(v<0 for v in self.w.values()):raise ValueError('Weights must be nonnegative')
        if weights is None and exceptional:self.w['stability']=20.
        if any(t<0 or t>=self.H for v in self.c.values() for t in v):raise ValueError('Physical calendar outside horizon')
        if any(k not in self.c or t not in self.c[k] for k,t in self.B):raise ValueError('Fixed commitment outside physical availability')
        self.cap=Counter((k,t//self.day) for k,ss in self.c.items() for t in ss)
        self.fixed=Counter((k,t//self.day) for k,t in self.B)
        self.Q={key:4*c//5 for key,c in self.cap.items()}
        self.conflicts=[f'Fixed commitments exceed 80%: {key}' for key,n in self.fixed.items() if n>self.Q.get(key,0)]
        # Default policy: earliest contiguous run of available slots within each day,
        # with a length no greater than the residual daily cap. Engineer can supply routine.
        if routine is None:
            routine={k:set() for k in self.c}
            for k,ss in self.c.items():
                byday=defaultdict(list)
                for t in sorted(ss):
                    if (k,t) not in self.B:byday[t//self.day].append(t)
                for d,ts in byday.items():
                    q=max(0,self.Q[k,d]-self.fixed[k,d]); runs=[]
                    for t in ts:
                        if not runs or runs[-1][-1]+1!=t:runs.append([])
                        runs[-1].append(t)
                    # Prefer the earliest run capable of filling q, otherwise longest.
                    run=next((r for r in runs if len(r)>=q),max(runs,key=len))
                    routine[k].update(run[:q])
        self.gs={k:set(routine.get(k,())) for k in self.c}
        if set(routine)-set(self.c):raise ValueError('Unknown routine work center')
        for k,ss in self.gs.items():
            if not ss<=self.c[k] or any((k,t) in self.B for t in ss):raise ValueError('Routine outside physical/free slots')
            for d,n in Counter(t//self.day for t in ss).items():
                if not flexible and n+self.fixed[k,d]>self.Q[k,d]:raise ValueError('Routine plus fixed commitments exceed 80%')
        self.g={k:tuple(sorted(v)) for k,v in self.gs.items()}
        self.next={k:{t:(v[i+1] if i+1<len(v) else None) for i,t in enumerate(v)} for k,v in self.g.items()}

    def patterns(self,op,release=0):
        if op.duration<=0:raise ValueError(f'Nonpositive duration: {op.id}')
        g=self.g[op.center]; lock=self.locked.get(op.id); avail=self.A.get(op.installation,set())
        # Prefix sum makes availability rejection O(1) for each candidate.
        bad=np.r_[0,np.cumsum([t not in avail for t in g],dtype=np.int64)]
        first={}
        for t in g:first.setdefault(t//self.day,t)
        result=[]
        for a in range(len(g)-op.duration+1):
            t=g[a]; end=a+op.duration
            if t<release or (lock is None and t<self.freeze):continue
            if lock is None and (t-first[t//self.day])%self.stride:continue
            if bad[end]!=bad[a]:continue
            p=g[a:end]
            if lock is not None and p!=lock:continue
            result.append(p)
        return result

    def bundles(self,ot):
        if not ot.ops:return []
        pp=[self.patterns(o,ot.release) for o in ot.ops]
        if not all(pp):return []
        combinations=math.prod(map(len,pp))
        if combinations>self.max_combinations:raise RuntimeError(f'{ot.id}: {combinations:,} combinations exceed prototype limit; reduce sample or explicitly coarsen start grid.')
        prev={}; links=[]
        for i,o in enumerate(ot.ops):
            if o.center in prev:links.append((prev[o.center],i))
            prev[o.center]=i
        ids={o.id:i for i,o in enumerate(ot.ops)}
        omega=sorted(set().union(*(self.gs[o.center] for o in ot.ops)))
        out=[]
        for ps in product(*pp):
            s=min(p[0] for p in ps); f=max(p[-1]+1 for p in ps)
            if s>=self.H0 and not any(o.id in self.locked for o in ot.ops):continue
            if any((ps[b][0]<ps[a][-1]+1 if (ot.ops[a].id,ot.ops[b].id) in ot.wait else ps[b][0]!=self.next[ot.ops[a].center][ps[a][-1]]) for a,b in links):continue
            if any(ps[ids[b]][0]<ps[ids[a]][-1]+1 for a,b in ot.dependencies):continue
            span=omega[bisect_left(omega,s):bisect_left(omega,f)]
            if len(span)>sum(map(len,ps))+len(ot.gap_exceptions):continue
            active=set().union(*map(set,ps))
            if any(t not in active and t not in ot.gap_exceptions for t in span):continue
            ct=[(o.center,t) for o,p in zip(ot.ops,ps) for t in p]
            if len(ct)!=len(set(ct)):continue
            if any(a in ids and b in ids and set(ps[ids[a]])&set(ps[ids[b]]) for a,b in self.incompat):continue
            et={(o.installation,t) for o,p in zip(ot.ops,ps) for t in p}
            change=0
            for o,p in zip(ot.ops,ps):
                if self.stability_slots:
                    old=self.prior.get(o.id,())
                    old_active=set(old)&self.stability_slots; new_active=set(p)&self.stability_slots
                    old_start=set(old[:1])&self.stability_slots; new_start=set(p[:1])&self.stability_slots
                    # Subtract the constant omission baseline for each operation.
                    change+=len(new_active^old_active)+len(new_start^old_start)-len(old_active)-len(old_start)
            out.append(dict(ot=ot.id,ops=ot.ops,patterns=ps,ct=ct,et=et,span=len(span),finish=f,change=change,priority=ot.priority))
        return out

    def solve(self,ots,seconds=30,backend='scipy'):
        if self.conflicts:return SimpleNamespace(status=2,x=None,message='; '.join(self.conflicts),mip_gap=None),[],0
        all_ids=[o.id for j in ots for o in j.ops]
        if len(set(all_ids))!=len(all_ids) or len({j.id for j in ots})!=len(ots):raise ValueError('Duplicate IDs')
        if not set(self.locked)<=set(all_ids) or not self.required<={j.id for j in ots}:raise ValueError('Unknown locked operation or required OT')
        bs=[];byot=defaultdict(list);ct=defaultdict(list);et=defaultdict(list);opactive=defaultdict(list)
        cost=[];lo=[];hi=[];rows=[];rlo=[];rhi=[]
        # All variables/constraints are integer; scaled integer objective for both backends.
        scale=10**8
        def var(c=0,l=0,u=1):
            v=len(cost);cost.append(round(c*scale));lo.append(l);hi.append(u);return v
        def row(d,l=-np.inf,u=np.inf):rows.append(d);rlo.append(l);rhi.append(u)
        total=max(1,sum(o.duration for j in ots for o in j.ops)); n=max(1,len(ots)); w=self.w
        for j in ots:
            for b in self.bundles(j):
                v=var(-w['priority']*b['priority']*(self.H+1-b['finish'])/(self.H+1)/n+w['span']*b['span']/total+w['stability']*b['change']/total)
                bs.append(b);byot[j.id].append(v)
                for key in b['ct']:ct[key].append(v)
                for key in b['et']:et[key].append(v)
                for o,p in zip(b['ops'],b['patterns']):
                    if any(o.id in pair for pair in self.incompat):
                        for t in p:opactive[o.id,t].append(v)
        for j in ots:
            must=j.id in self.required or any(o.id in self.locked for o in j.ops)
            row({v:1 for v in byot[j.id]},int(must),1)
        for vs in ct.values():row({v:1 for v in vs},u=1)
        for a,b in self.incompat:
            for t in range(self.H):
                if (a,t) in opactive and (b,t) in opactive:
                    row(dict(Counter(opactive[a,t]+opactive[b,t])),u=1)
        # Group identical occupation expressions to reduce model size; exact OR.
        for vs,multiplicity in Counter(tuple(vs) for vs in et.values()).items():
            q=var(w['occupation']*multiplicity/total)
            row({**{v:1 for v in vs},q:-len(vs)},u=0)
            row({**{v:-1 for v in vs},q:1},u=0)
        daykeys=[key for key in self.cap if key[1]*self.day<self.H0]; M=max(1,len(daykeys))
        loads=defaultdict(Counter)
        for (k,t),vs in ct.items():loads[k,t//self.day].update(vs)
        for key,cap in self.cap.items():
            fixed=self.fixed[key]; a=dict(loads[key]);row(a,u=self.Q[key]-fixed)
            if key not in daykeys:continue
            # Integer tenths of a slot: useful=min(10*load,5*cap), under=max(0,3*cap-10*load), orange=max(0,10*load-5*cap).
            useful=var(-w['useful']/(10*cap*M),0,5*cap);under=var(w['under']/(10*cap*M),0,3*cap);orange=var(w['orange']/(10*cap*M),0,3*cap)
            row({**{v:-10*x for v,x in a.items()},useful:1},u=10*fixed)
            row({**{v:10*x for v,x in a.items()},under:1},l=3*cap-10*fixed)
            row({**{v:10*x for v,x in a.items()},orange:-1},u=5*cap-10*fixed)
        if not cost:var()
        if backend=='cp-sat':
            from ortools.sat.python import cp_model
            m=cp_model.CpModel(); vv=[m.new_int_var(int(l),int(u),f'v{i}') for i,(l,u) in enumerate(zip(lo,hi))]
            for d,l,u in zip(rows,rlo,rhi):
                expr=sum(int(c)*vv[i] for i,c in d.items())
                if np.isfinite(l):m.add(expr>=int(l))
                if np.isfinite(u):m.add(expr<=int(u))
            m.minimize(sum(c*v for c,v in zip(cost,vv) if c));s=cp_model.CpSolver();s.parameters.max_time_in_seconds=seconds
            s.parameters.num_search_workers=4; st=s.solve(m); valid=st in (cp_model.OPTIMAL,cp_model.FEASIBLE)
            status={cp_model.OPTIMAL:0,cp_model.FEASIBLE:1,cp_model.INFEASIBLE:2,cp_model.MODEL_INVALID:4}.get(st,1)
            obj=s.objective_value if valid else None; bound=s.best_objective_bound if valid else None
            res=SimpleNamespace(status=status,x=np.array([s.value(v) for v in vv]) if valid else None,message=s.status_name(st),mip_gap=abs(obj-bound)/max(1,abs(obj)) if valid else None)
        elif backend=='scipy':
            rr=[];cc=[];values=[]
            for i,d in enumerate(rows):
                for j,v in d.items():rr.append(i);cc.append(j);values.append(v)
            A=coo_matrix((values,(rr,cc)),shape=(len(rows),len(cost))).tocsc()
            res=milp(np.array(cost,dtype=float),integrality=np.ones(len(cost)),bounds=Bounds(lo,hi),constraints=LinearConstraint(A,rlo,rhi),options={'time_limit':seconds,'mip_rel_gap':0.0})
        else:raise ValueError('Unknown backend')
        selected=[] if res.x is None else [b for i,b in enumerate(bs) if res.x[i]>.5]
        return res,selected,len(bs)
