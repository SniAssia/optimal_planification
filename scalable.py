"""Operation-level V6 solver: chain elimination, cumulative start selectors, event sweeps.
No Cartesian product of start choices across operations. Both backends share linear constraints.
CP-SAT additionally uses native optional intervals in each center's compressed routine clock.
"""
from bisect import bisect_left,bisect_right
from collections import defaultdict,Counter
from dataclasses import dataclass
from types import SimpleNamespace
import math,time
import numpy as np
from model import Model as ReferenceModel


def add_to(dst,src,scale=1):
    for k,v in src.items():
        z=dst.get(k,0)+v*scale
        if z:dst[k]=z
        elif k in dst:del dst[k]
    return dst

def combine(*terms):
    out={}
    for e,s in terms:add_to(out,e,s)
    return out

class Linear:
    def __init__(self,backend):
        self.derived=[];self.backend=backend;self.lo=[];self.hi=[];self.cost=[];self.rows=0;self.nnz=0
        if backend=='cp-sat':
            from ortools.sat.python import cp_model
            self.cp=cp_model;self.m=cp_model.CpModel();self.v=[]
        elif backend=='scipy':
            from array import array
            self.rr=array('i');self.cc=array('i');self.values=array('d');self.rlo=[];self.rhi=[]
        else:raise ValueError('Unknown backend')
    def var(self,lo=0,hi=1,name=''):
        i=len(self.cost);self.lo.append(lo);self.hi.append(hi);self.cost.append(0.)
        if self.backend=='cp-sat':
            self.v.append(self.m.new_bool_var(name or f'b{i}') if (lo,hi)==(0,1) else self.m.new_int_var(lo,hi,name or f'v{i}'))
        return i
    def expr(self,e):
        return self.cp.LinearExpr.weighted_sum([self.v[i] for i in e],list(e.values())) if e else 0
    def row(self,e,lo=None,hi=None):
        e={k:int(v) for k,v in e.items() if v}
        if not e and (lo is None or lo<=0) and (hi is None or hi>=0):return
        self.nnz+=len(e)
        if self.backend=='cp-sat':
            x=self.expr(e)
            if lo is not None and hi is not None and lo==hi:self.m.add(x==int(lo))
            elif lo is not None and hi is not None:self.m.add_linear_constraint(x,int(lo),int(hi))
            elif lo is not None:self.m.add(x>=int(lo))
            elif hi is not None:self.m.add(x<=int(hi))
        else:
            self.rr.extend([self.rows]*len(e));self.cc.extend(e);self.values.extend(e.values());self.rlo.append(-np.inf if lo is None else lo);self.rhi.append(np.inf if hi is None else hi)
        self.rows+=1
    def eq(self,e,n=0):self.row(e,n,n)
    def obj(self,e,coef):
        if coef:
            for i,v in e.items():self.cost[i]+=coef*v
    @staticmethod
    def value(e,h):return sum(c*h[i] for i,c in e.items())
    def derive(self,i,fn):self.derived.append((i,fn))
    def complete_hint(self,h):
        h=dict(h)
        for i,fn in self.derived:h[i]=int(fn(h))
        if set(h)!=set(range(len(self.cost))):raise RuntimeError(f'Incomplete hint: {len(h)}/{len(self.cost)}')
        if any(not lo<=h[i]<=hi for i,(lo,hi) in enumerate(zip(self.lo,self.hi))):raise RuntimeError('Hint outside variable bounds')
        if self.backend=='cp-sat':
            for i,v in enumerate(self.v):self.m.add_hint(v,h[i])
        else:
            # Also verify all linear rows on the exact completed assignment in the SciPy tests.
            arr=np.array([h[i] for i in range(len(self.cost))],dtype=np.int64)
            vals=np.bincount(np.frombuffer(self.rr,dtype=np.int32),weights=np.frombuffer(self.values,dtype=np.float64)*arr[np.frombuffer(self.cc,dtype=np.int32)],minlength=self.rows)
            if np.any(vals<np.array(self.rlo)-1e-7) or np.any(vals>np.array(self.rhi)+1e-7):raise RuntimeError('Completed hint violates linear rows')
        return h
    def logic_or(self,es,y):
        # each expression is Boolean, zero or a threshold; y is OT presence.
        es=list({tuple(sorted(e.items())):e for e in es if e}.values())
        if not es:return {}
        if {y:1} in es:return {y:1}
        if len(es)==1:return es[0]
        q=self.var();qe={q:1}
        self.derive(q,lambda h,es=es: max(self.value(e,h) for e in es))
        for e in es:self.row(combine((qe,1),(e,-1)),lo=0)
        total={}
        for e in es:add_to(total,e)
        self.row(combine((qe,1),(total,-1)),hi=0)
        return qe
    def solve(self,seconds,workers,log):
        if not self.cost:self.var()
        # Match the reference solver's normalized objective, scaled for integer CP-SAT.
        scale=10**8;c=np.rint(np.array(self.cost)*scale).astype(np.int64)
        if self.backend=='cp-sat':
            self.m.minimize(self.expr({i:int(v) for i,v in enumerate(c) if v}))
            s=self.cp.CpSolver();s.parameters.max_time_in_seconds=seconds;s.parameters.num_search_workers=workers;s.parameters.log_search_progress=log
            st=s.solve(self.m);valid=st in (self.cp.OPTIMAL,self.cp.FEASIBLE)
            status={self.cp.OPTIMAL:0,self.cp.FEASIBLE:1,self.cp.INFEASIBLE:2,self.cp.MODEL_INVALID:4}.get(st,3)
            obj=s.objective_value if valid else None;bound=s.best_objective_bound if valid else None
            return SimpleNamespace(status=status,message=s.status_name(st),x=np.array([s.value(v) for v in self.v],dtype=np.int64) if valid else None,mip_gap=abs(obj-bound)/max(1,abs(obj)) if valid else None,objective=obj/scale if valid else None,best_bound=bound/scale if valid else None)
        from scipy.optimize import milp,Bounds,LinearConstraint
        from scipy.sparse import coo_matrix
        A=coo_matrix((np.frombuffer(self.values,dtype=np.float64),(np.frombuffer(self.rr,dtype=np.int32),np.frombuffer(self.cc,dtype=np.int32))),shape=(self.rows,len(c))).tocsc()
        s=milp(c.astype(float),integrality=np.ones(len(c)),bounds=Bounds(self.lo,self.hi),constraints=LinearConstraint(A,self.rlo,self.rhi),options={'time_limit':seconds,'mip_rel_gap':0.,'disp':log})
        return SimpleNamespace(status=s.status,message='OPTIMAL' if s.status==0 else ('FEASIBLE' if s.x is not None else str(s.message)),x=s.x,mip_gap=getattr(s,'mip_gap',None),objective=s.fun/scale if s.x is not None else None,best_bound=getattr(s,'mip_dual_bound',None)/scale if getattr(s,'mip_dual_bound',None) is not None else None)

@dataclass
class Chain:
    center:str
    ops:list
    g:tuple
    starts:list
    y:int
    b:list
    duration:int
    offsets:dict
    def prefix(self,index):
        n=bisect_right(self.starts,index)
        return {} if not n else {self.b[n-1]:1}
    def clock_prefix(self,t,offset=0,duration=0):
        # Start clock <= t, or finish boundary <= t (duration>0).
        index=bisect_right(self.g,t if not duration else t-1)-1-offset
        if duration:index-=duration-1
        return self.prefix(index)
    def values(self,vs):
        # E[value(choice)] = sum_r value_r*(b_r-b_{r-1}); b_last=y.
        out={}
        for i,v in enumerate(vs):
            if i:out[self.b[i-1]]=out.get(self.b[i-1],0)-int(v)
            out[self.b[i]]=out.get(self.b[i],0)+int(v)
        return {k:v for k,v in out.items() if v}
    def idx(self,offset=0):return self.values([a+offset for a in self.starts])
    def start(self,offset=0):return self.values([self.g[a+offset] for a in self.starts])
    def finish(self,offset=0,duration=None):
        duration=self.duration if duration is None else duration
        return self.values([self.g[a+offset+duration-1]+1 for a in self.starts])
    def segments(self,offset=0,duration=None):
        """Exact active expression on maximal constant clock segments. O(starts+calendar runs)."""
        if not self.starts:return
        duration=self.duration if duration is None else duration
        a=self.starts[0]+offset;z=self.starts[-1]+offset+duration
        cuts={a,z};cuts.update(i+offset for i in self.starts);cuts.update(i+offset+duration for i in self.starts)
        # Routine clock gaps split active intervals; also split midnight for daily loads.
        cuts.update(i for i in range(a+1,z) if self.g[i]!=self.g[i-1]+1)
        cuts=sorted(cuts)
        for l,r in zip(cuts,cuts[1:]):
            e=combine((self.prefix(l-offset),1),(self.prefix(l-offset-duration),-1))
            if e:yield self.g[l],self.g[r-1]+1,e

class Sweep:
    def __init__(self):self.events=defaultdict(dict)
    def add(self,l,r,e):
        if l<r and e:add_to(self.events[l],e);add_to(self.events[r],e,-1)
    def walk(self,extra=()):
        ts=sorted(set(self.events)|set(extra));cur={}
        for l,r in zip(ts,ts[1:]):
            add_to(cur,self.events.get(l,{}));yield l,r,cur

class Model(ReferenceModel):
    def __init__(self,*args,workers=4,log=False,**kwargs):
        super().__init__(*args,**kwargs);self.workers=workers;self.log=log;self.stats={};self.pattern_counts={};self.empty_reasons={}
    def chain_specs(self,j):
        prev={};chains=[]
        for o in j.ops:
            old=prev.get(o.center)
            if old is None or (old[0].id,o.id) in j.wait:
                c=[];chains.append(c)
            else:c=old[1]
            c.append(o);prev[o.center]=(o,c)
        return chains
    def candidate_starts(self,j,ops,bad_cache):
        k=ops[0].center;g=self.g[k];N=len(g);d=sum(o.duration for o in ops)
        if d>N:return []
        if any(o.duration<=0 for o in ops):raise ValueError('Nonpositive duration')
        ga=np.asarray(g,dtype=np.int64);a=np.arange(N-d+1,dtype=np.int64);valid=np.ones(len(a),dtype=bool);first={}
        for t in g:first.setdefault(t//self.day,t)
        # Only a chain's independently chosen start is restricted to the declared grid.
        # Followers are exact offsets in routine time, including off-grid starts.
        if not any(o.id in self.locked for o in ops):
            valid &= np.asarray([(t-first[t//self.day])%self.stride==0 for t in g[:len(a)]])
        off=0
        for o in ops:
            x=a+off;key=(k,o.installation)
            if key not in bad_cache:
                av=self.A.get(o.installation,set());bad_cache[key]=np.r_[0,np.cumsum([t not in av for t in g],dtype=np.int64)]
            bad=bad_cache[key];valid &= (bad[x+o.duration]==bad[x]);valid &= ga[x]>=j.release
            if o.id in self.locked:
                lock=self.locked[o.id];i=bisect_left(g,lock[0]) if lock else N
                if len(lock)!=o.duration or tuple(g[i:i+o.duration])!=lock:return []
                valid &= x==i
            else:valid &= ga[x]>=self.freeze
            off+=o.duration
        return a[valid].tolist()
    def greedy_seed(self,ots,all_chains):
        """Feasible initial-plan seed: independently start single-center contiguous chains.
        Multi-chain OTs are left for optimization. No mandatory/locked or safety cases.
        Never overrides hard rules. Decoded seed must pass the independent validator.
        """
        if self.required or self.locked or self.prior or self.incompat or any(j.dependencies or j.wait for j in ots):return {},[]
        busy={k:np.zeros(len(g),dtype=np.int8) for k,g in self.g.items()};load=Counter(self.fixed)
        chosen={};bundles=[];M=max(1,sum(d*self.day<self.H0 for k,d in self.cap));n=max(1,len(ots));total=max(1,sum(o.duration for j in ots for o in j.ops));w=self.w
        day_bounds={k:{d:(bisect_left(g,d*self.day),bisect_left(g,(d+1)*self.day)) for kk,d in self.cap if kk==k} for k,g in self.g.items()}
        for j in sorted(ots,key=lambda j:(-j.priority,sum(o.duration for o in j.ops),j.id)):
            cs=all_chains.get(j.id,[])
            if len(cs)!=1:continue
            c=cs[0];k=c.center;aa=np.array(c.starts,dtype=np.int64);ga=np.asarray(c.g);bb=aa+c.duration;prefix=np.r_[0,np.cumsum(busy[k])]
            valid=(prefix[bb]==prefix[aa])&(ga[aa]<self.H0)
            if not valid.any():continue
            aa=aa[valid];bb=bb[valid];finish=ga[bb-1]+1
            score=w['priority']*j.priority*(self.H+1-finish)/(n*(self.H+1))-(w['span']+w['occupation'])*c.duration/total
            for d,(l,r) in day_bounds[k].items():
                if d*self.day>=self.H0:continue
                cap=self.cap[k,d];over=np.maximum(0,np.minimum(bb,r)-np.maximum(aa,l));old=load[k,d]/cap;new=old+over/cap
                score+=(w['useful']*(np.minimum(new,.5)-min(old,.5))+w['under']*(max(0,.3-old)-np.maximum(0,.3-new))-w['orange']*(np.maximum(0,new-.5)-max(0,old-.5)))/M
            ix=int(np.argmax(score));a=int(aa[ix]);b=a+c.duration
            if score[ix]<=0:continue
            busy[k][a:b]=1;load.update((k,t//self.day) for t in c.g[a:b]);chosen[j.id]=a
            decoded={o.id:c.g[a+c.offsets[o.id]:a+c.offsets[o.id]+o.duration] for o in c.ops};ps=[decoded[o.id] for o in j.ops]
            bundles.append(dict(ot=j.id,ops=j.ops,patterns=ps,finish=max(p[-1]+1 for p in ps)))
        from validate_schedule import validate
        errors=validate(self,ots,bundles)
        if errors:raise RuntimeError(f'Greedy seed invalid: {errors[:10]}')
        return chosen,bundles

    def solve(self,ots,seconds=60,backend='cp-sat',build_only=False,*,incumbent=None,free_ids=None,catalog=None,deadline=None):
        begin=time.monotonic();self.stats={};self.pattern_counts={};self.empty_reasons={};self.seed=[]
        def failure(msg):return SimpleNamespace(status=2,x=None,message=msg,mip_gap=None),[],0
        if self.conflicts:return failure('; '.join(self.conflicts))
        ids=[o.id for j in ots for o in j.ops]
        if len(set(ids))!=len(ids) or len({j.id for j in ots})!=len(ots):raise ValueError('Duplicate IDs')
        if not set(self.locked)<=set(ids) or not self.required<={j.id for j in ots}:raise ValueError('Unknown locked operation or required OT')
        L=Linear(backend);w=self.w;total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));bad_cache={};groups={};all_chains={};byop={};center_sweeps=defaultdict(Sweep);center_intervals=defaultdict(list);native_indices={};loads=defaultdict(dict);inst_sweeps=defaultdict(Sweep);inst_centers=defaultdict(set);inst_durations=defaultdict(dict);incompat_ids={x for pair in self.incompat for x in pair};op_segs={};candidate_count=0
        from validate_schedule import mapping,validate
        local=free_ids is not None
        incumbent_patterns=mapping(incumbent or []);selected_old={b['ot'] for b in (incumbent or [])}
        if local:
            if incumbent is None or validate(self,ots,incumbent):raise ValueError('Neighborhood requires valid incumbent')
            free_ids=set(free_ids)
            if not free_ids<={j.id for j in ots}:raise ValueError('Unknown neighborhood OT')
            fixed_busy=defaultdict(set)
            for j in ots:
                if j.id not in free_ids and j.id in selected_old:
                    for o in j.ops:fixed_busy[o.center].update(incumbent_patterns[o.id])
            busy_prefix={k:np.r_[0,np.cumsum([t in fixed_busy[k] for t in g],dtype=np.int64)] for k,g in self.g.items()}
        for j in ots:
            if local and j.id not in free_ids and j.id not in selected_old:continue
            specs=self.chain_specs(j)
            starts=[list(a) for a in catalog[j.id]] if catalog is not None else [self.candidate_starts(j,c,bad_cache) for c in specs]
            fixed_here=local and j.id not in free_ids
            if fixed_here:
                starts=[[bisect_left(self.g[c[0].center],incumbent_patterns[c[0].id][0])] for c in specs]
            elif local:
                starts=[[a for a in aa if bp[a+duration]==bp[a]] for c,aa in zip(specs,starts) for bp,duration in [(busy_prefix[c[0].center],sum(o.duration for o in c))]]
            must=fixed_here or j.id in self.required or any(o.id in self.locked for o in j.ops)
            self.pattern_counts[j.id]=sum(map(len,starts))
            if not specs or not all(starts):
                self.empty_reasons[j.id]='No admissible start for at least one contiguous center chain on modeled grid'
                if must:return failure(f'Mandatory OT {j.id}: {self.empty_reasons[j.id]}')
                continue
            y=L.var(name=f'select_{j.id}');groups[j.id]=y
            if must:L.eq({y:1},1)
            chains=[]
            for ci,(ops,aa) in enumerate(zip(specs,starts)):
                bs=[L.var(name=f'prefix_{j.id}_{ci}_{i}') for i in range(len(aa)-1)]+[y];candidate_count+=len(aa)
                for a,b in zip(bs,bs[1:]):L.row({a:1,b:-1},hi=0)
                offsets={};d=0
                for o in ops:offsets[o.id]=d;d+=o.duration
                c=Chain(ops[0].center,ops,self.g[ops[0].center],aa,y,bs,d,offsets);chains.append(c)
                for o in ops:byop[o.id]=(c,offsets[o.id],o)
                if backend=='cp-sat':
                    # A separate start-index variable keeps the interval expression affine.
                    si=L.var(0,len(c.g),f'index_{j.id}_{ci}');L.eq(combine(({si:1},1),(c.idx(),-1)))
                    iv=L.m.new_optional_fixed_size_interval_var(L.v[si],d,L.v[y],f'chain_{j.id}_{ci}')
                    center_intervals[c.center].append(iv);native_indices[id(c)]=si
                chain_segments=list(c.segments())
                for l,r,e in chain_segments:
                    if backend=='scipy':center_sweeps[c.center].add(l,r,e)
                    # exact daily loads; midnight split even for consecutive 24h calendars
                    t=l
                    while t<r:
                        day=t//self.day;end=min(r,(day+1)*self.day);add_to(loads[c.center,day],e,end-t);t=end
                for o in ops:
                    off=offsets[o.id];pre=o.installation;inst_centers[pre].add(c.center);add_to(inst_durations[pre],{y:o.duration})
                    segments=list(c.segments(off,o.duration)) if len(ops)>1 else chain_segments
                    for l,r,e in segments:inst_sweeps[pre].add(l,r,e)
                    if o.id in incompat_ids:op_segs[o.id]=segments
                    if self.stability_slots and w['stability']:
                        old=self.prior.get(o.id,());oldactive=set(old)&self.stability_slots;oldstart=set(old[:1])&self.stability_slots
                        mask=np.array([int(t in self.stability_slots)-2*int(t in oldactive) for t in c.g],dtype=np.int64);cs=np.r_[0,np.cumsum(mask)]
                        v=[int(cs[a+off+o.duration]-cs[a+off])+int(c.g[a+off] in self.stability_slots)-2*int(c.g[a+off] in oldstart) for a in aa]
                        L.obj(c.values(v),w['stability']/total)
            all_chains[j.id]=chains
            # C4 and explicitly authorized C3 wait links, on real clock boundaries.
            for a,b in set(j.dependencies)|set(j.wait):
                ca,oa,op=byop[a];cb,ob,_=byop[b];L.row(combine((cb.start(ob),1),(ca.finish(oa,op.duration),-1)),lo=0)
            # C9: at least one operation starts before H0 (unless already committed).
            if not any(o.id in self.locked for o in j.ops):
                e={y:-1}
                for c in chains:add_to(e,c.clock_prefix(self.H0-1))
                L.row(e,lo=0)
            # Exact latest finish (max across chains).
            finishes=[c.finish() for c in chains]
            if len(chains)==1:F=finishes[0]
            else:
                f=L.var(0,self.H,f'finish_{j.id}');F={f:1};L.row({f:1,y:-self.H},hi=0);pick=[]
                L.derive(f,lambda h,fs=finishes:max(L.value(e,h) for e in fs))
                for ix,e in enumerate(finishes):
                    p=L.var();pick.append(p);L.derive(p,lambda h,ix=ix,fs=finishes,y=y:int(bool(h[y]) and ix==max(range(len(fs)),key=lambda z:L.value(fs[z],h))));diff=combine((F,1),(e,-1));L.row(diff,lo=0);L.row(combine((diff,1),({p:self.H},1)),hi=self.H)
                L.eq(combine(({p:1 for p in pick},1),({y:1},-1)))
            L.obj({y:1},-w['priority']*j.priority/n);L.obj(F,w['priority']*j.priority/(n*(self.H+1)))
            # C8: on union routine clock, exact span = any started - all finished.
            if len(chains)==1:L.obj({y:chains[0].duration},w['span']/total)
            else:
                sw=Sweep()
                for c in chains:
                    for l,r,e in c.segments():sw.add(l,r,e)
                omega=sorted(set().union(*(self.gs[c.center] for c in chains)));runs=[]
                for t in omega:
                    if not runs or t!=runs[-1][1]:runs.append([t,t+1])
                    else:runs[-1][1]=t+1
                extra={t for a,b in runs for t in (a,b)}
                extra.update(t for x in j.gap_exceptions for t in (x,x+1))
                # Chain start/finish boundaries are also activity-event boundaries.
                for l,r,active in sw.walk(extra):
                    if l not in self.gs[chains[0].center] and not any(l in self.gs[c.center] for c in chains[1:]):continue
                    begun=L.logic_or([c.clock_prefix(l) for c in chains],y)
                    unfinished=L.logic_or([combine(({y:1},1),(c.clock_prefix(l,duration=c.duration),-1)) for c in chains],y)
                    # span = begun + unfinished - y; both zero if unselected.
                    span=combine((begun,1),(unfinished,1),({y:1},-1))
                    if l not in j.gap_exceptions:L.row(combine((active,1),(span,-1)),lo=0)
                    L.obj(span,w['span']*(r-l)/total)
            if len(groups)%100==0 and self.log:print(f'Built {len(groups)} OTs, {len(L.cost):,} vars',flush=True)
        # C5: exclusive center usage (on compressed working time).
        if backend=='cp-sat':
            for ivs in center_intervals.values():L.m.add_no_overlap(ivs)
        else:
            for sw in center_sweeps.values():
                for l,r,e in sw.walk():L.row(e,hi=1)
        # Safety incompatibilities between individual ops, including different centers.
        for a,b in self.incompat:
            if a not in op_segs or b not in op_segs:continue
            sw=Sweep()
            for l,r,e in op_segs[a]+op_segs[b]:sw.add(l,r,e)
            for l,r,e in sw.walk():L.row(e,hi=1)
        # C10: exact union by installation prefix. A single center cannot overlap itself.
        # For multiple centers the union indicator is exact at optimum when weight > 0;
        # enforce lower/upper bounds so it cannot undercount any active operation.
        if w['occupation']:
            for pre,sw in inst_sweeps.items():
                K=len(inst_centers[pre])
                if K==1:L.obj(inst_durations[pre],w['occupation']/total);continue
                for l,r,e in sw.walk():
                    if not e:continue
                    q=L.var();L.derive(q,lambda h,e=dict(e):int(L.value(e,h)>0));L.row(combine((e,1),({q:K},-1)),hi=0);L.row(combine(({q:1},1),(e,-1)),hi=0);L.obj({q:1},w['occupation']*(r-l)/total)
        # C7, including look-ahead and fixed commitments. Objective only inside H0.
        M=max(1,sum(d*self.day<self.H0 for k,d in self.cap))
        for key,cap in self.cap.items():
            e=loads[key];fixed=self.fixed[key];L.row(e,hi=self.Q[key]-fixed)
            if key[1]*self.day>=self.H0:continue
            u=L.var(0,5*cap);under=L.var(0,3*cap);orange=L.var(0,3*cap)
            L.derive(u,lambda h,e=e,fixed=fixed,cap=cap:min(5*cap,10*(fixed+L.value(e,h))))
            L.derive(under,lambda h,e=e,fixed=fixed,cap=cap:max(0,3*cap-10*(fixed+L.value(e,h))))
            L.derive(orange,lambda h,e=e,fixed=fixed,cap=cap:max(0,10*(fixed+L.value(e,h))-5*cap))
            L.row(combine(({u:1},1),(e,-10)),hi=10*fixed)
            L.row(combine(({under:1},1),(e,10)),lo=3*cap-10*fixed)
            L.row(combine((e,10),({orange:1},-1)),hi=5*cap-10*fixed)
            L.obj({u:1},-w['useful']/(10*cap*M));L.obj({under:1},w['under']/(10*cap*M));L.obj({orange:1},w['orange']/(10*cap*M))
        self.stats=dict(eligible_input_ots=len(ots),candidate_chain_starts=candidate_count,chains=sum(map(len,all_chains.values())),variables=len(L.cost),linear_constraints=L.rows,linear_nonzeros=L.nnz,native_center_intervals=sum(map(len,center_intervals.values())),build_seconds=round(time.monotonic()-begin,3),ots_with_chain_candidates=len(groups))
        if build_only:return SimpleNamespace(status=5,x=None,message='BUILD_ONLY',mip_gap=None),[],candidate_count
        if incumbent is None:
            _,self.seed=self.greedy_seed(ots,all_chains)
        else:self.seed=incumbent
        self.stats['greedy_seed_ots']=len(self.seed)
        if self.seed or incumbent is not None:
            # Exact complete assignment, including union, finish, load and span auxiliaries.
            mp=mapping(self.seed);sel={b['ot'] for b in self.seed};h={}
            if not sel<=set(groups):raise RuntimeError('Incumbent absent from neighborhood model')
            for j,chains in all_chains.items():
                present=j in sel;h[groups[j]]=int(present)
                for c in chains:
                    a=bisect_left(c.g,mp[c.ops[0].id][0]) if present else 0
                    if present and a not in c.starts:raise RuntimeError('Incumbent start absent from candidates')
                    for z,v in zip(c.starts,c.b):h[v]=int(present and z>=a)
                    if backend=='cp-sat':h[native_indices[id(c)]]=a if present else 0
            hint=L.complete_hint(h)
            self.stats['hint_variables']=len(hint)
        if self.log:print('Model built:',self.stats,flush=True)
        tick=time.monotonic();budget=seconds if deadline is None else min(seconds,deadline-tick)
        if budget<=0:return SimpleNamespace(status=3,x=None,message="BUDGET_EXHAUSTED",mip_gap=None),[],candidate_count
        res=L.solve(budget,self.workers,self.log);self.stats['solve_seconds']=round(time.monotonic()-tick,3);selected=[]
        if res.x is not None:
            for j in ots:
                if j.id not in groups or res.x[groups[j.id]]<.5:continue
                decoded={}
                for c in all_chains[j.id]:
                    a=next(a for a,b in zip(c.starts,c.b) if res.x[b]>.5)
                    for o in c.ops:
                        off=c.offsets[o.id];decoded[o.id]=c.g[a+off:a+off+o.duration]
                ps=[decoded[o.id] for o in j.ops];selected.append(dict(ot=j.id,ops=j.ops,patterns=ps,finish=max(p[-1]+1 for p in ps)))
        return res,selected,candidate_count
