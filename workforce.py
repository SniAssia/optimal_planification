"""V9 pooled workforce, flexible aggregate reserve. Restricted whole-OT patterns.
All quantities internal to the model are integer slots or worker-slots.
C2/C3/C8 conditional continuity is enforced against the *combined* chosen plan.
"""
from bisect import bisect_left,bisect_right
from collections import Counter,defaultdict
from types import SimpleNamespace
from math import inf
import time
from scalable import Linear,Model as FixedModel
from model import DEFAULT_WEIGHTS,prefix4


def predecessors(j):
    prev={}; result={}
    for o in j.ops:
        if o.center in prev and (prev[o.center],o.id) not in j.wait:result[o.id]=prev[o.center]
        prev[o.center]=o.id
    return result


def profile(m,j,b):
    """Compute required gap conditions (center,slot,team), and active/due workforce.
    A gap is allowed iff earlier load + other active due load >= quota-team+1.
    For C8 the OT has no active operations in the gap; for C2/C3 same-center
    OT sequencing implies no other active operation of its own center there.
    """
    ps={o.id:p for o,p in zip(b['ops'],b['patterns'])};prev=predecessors(j)
    work=Counter();due=Counter();inst=Counter();occ=set();active=set();req={};opslots=set()
    def need(k,t,r):req[k,t]=min(req.get((k,t),r),r)
    for o,p in zip(b['ops'],b['patterns']):
        begin=ps[prev[o.id]][-1]+1 if o.id in prev else p[0]+1
        used=set(p);g=m.g[o.center]
        for t in p:
            work[o.center,t]+=o.workers;inst[o.center,o.installation,t]+=1;occ.add((o.installation,t));active.add(t);opslots.add((o.id,t))
            if t>=begin:due[o.center,t]+=o.workers
        for t in g[bisect_left(g,begin):bisect_right(g,p[-1])]:
            if t not in used:need(o.center,t,o.workers)
    mins={k:min(o.workers for o in j.ops if o.center==k) for k in {o.center for o in j.ops}}
    for k,r in mins.items():
        g=m.g[k]
        for t in g[bisect_left(g,min(active)):bisect_right(g,max(active))]:
            if t not in active and t not in j.gap_exceptions:need(k,t,r)
    return SimpleNamespace(work=work,due=due,inst=inst,occ=occ,active=active,req=req,opslots=opslots,mins=mins)


class State:
    def __init__(self,m,bundles=()):
        self.m=m;self.work=Counter();self.due=Counter();self.inst=Counter();self.occ=set();self.mp={};self.daily=Counter();self.prefixes={};self.profiles={}
        for b in bundles:self.add(b)
    def add(self,b):
        j=self.m.jobs[b['ot']];p=profile(self.m,j,b);self.profiles[j.id]=p
        self.work.update(p.work);self.due.update(p.due);self.inst.update(p.inst);self.occ.update(p.occ)
        self.mp.update((o.id,tuple(s)) for o,s in zip(b['ops'],b['patterns']))
        keys=set()
        for (k,t),r in p.work.items():
            key=k,t//self.m.day;self.daily[key]+=r;keys.add(key)
        for k,d in keys:
            start=d*self.m.day; a=[0];s=0
            for t in range(start,start+self.m.day):s+=self.work[k,t];a.append(s)
            self.prefixes[k,d]=a
    def prefix(self,k,t):
        a=self.prefixes.get((k,t//self.m.day));return a[t%self.m.day] if a is not None else 0
    def residual(self,k,d):return self.m.Q.get((k,d),0)-self.m.fixed[k,d]
    def quota(self,k,t):return self.residual(k,t//self.m.day)-self.prefix(k,t)


def validate_workforce(m,ots,bundles):
    """Independent decoded-plan audit: reconstruct all active, due, quota and conflict slots.
    Does not use constructive pattern generator or solver variables.
    """
    errors=[];jobs={j.id:j for j in ots};m.jobs=jobs;selected=set();mp={};byjob={};work=Counter();due=Counter();inst=Counter();daily=Counter(m.fixed)
    def need(ok,msg):
        if not ok:errors.append(msg)
    need(not m.conflicts,'Input calendar conflict')
    for b in bundles:
        j=jobs.get(b['ot']);need(j is not None,'Unknown OT '+b['ot'])
        if j is None:continue
        need(j.id not in selected,'Duplicate OT '+j.id);selected.add(j.id)
        if list(b['ops'])!=j.ops or len(b['patterns'])!=len(j.ops):errors.append('C1 incomplete OT '+j.id);continue
        if any(not p or len(p)!=o.duration or tuple(p)!=tuple(sorted(set(p))) for o,p in zip(j.ops,b['patterns'])):errors.append('C2 invalid duration/order '+j.id);continue
        byjob[j.id]={o.id:tuple(p) for o,p in zip(j.ops,b['patterns'])};mp.update(byjob[j.id]);prev={}
        for o,p in zip(j.ops,b['patterns']):
            need(o.workers>0 and isinstance(o.workers,int),'Invalid team size '+o.id)
            need(p[0]>=j.release and p[-1]<m.H,'C2 release/horizon '+o.id)
            need(o.id in m.locked or p[0]>=m.freeze,'C9 frozen start '+o.id)
            before=prev.get(o.center);begin=p[0]+1
            if before is not None:
                need(p[0]>mp[before][-1],'C3 same OT/center sequence '+o.id)
                if (before,o.id) not in j.wait:begin=mp[before][-1]+1
            prev[o.center]=o.id
            for t in p:
                need(t in m.gs.get(o.center,set()),f'Office/closure {o.id}@{t}')
                need(t in m.A.get(o.installation,set()),f'C6 installation unavailable {o.id}@{t}')
                work[o.center,t]+=o.workers;daily[o.center,t//m.day]+=o.workers;inst[o.center,o.installation,t]+=1
                if t>=begin:due[o.center,t]+=o.workers
        for a,c in set(j.dependencies)|set(j.wait):need(mp[c][0]>mp[a][-1],f'C4 precedence {a}->{c}')
        need(min(p[0] for p in b['patterns'])<m.H0 or any(o.id in m.locked for o in j.ops),'C9 new OT in extension '+j.id)
    for (k,t),v in work.items():need(v+m.B[k,t]<=m.N[k,t],f'C5 workforce exceeded {k}@{t}')
    for (k,e,t),v in inst.items():need(v+int((k,e,t) in m.external_locations)<=1,f'C5 same-center/same-prefix conflict {k}/{e}@{t}')
    for key,v in daily.items():need(v<=m.Q.get(key,0),f'C7 above 80% {key}')
    pref={};used=Counter()
    for k,g in m.g.items():
        for t in g:
            key=k,t//m.day;pref[k,t]=used[key];used[key]+=work[k,t]
    def fits(k,t,r):return m.Q.get((k,t//m.day),0)-m.fixed[k,t//m.day]-pref.get((k,t),0)-due[k,t]>=r
    for j in ots:
        if j.id not in byjob:continue
        ps=byjob[j.id];prev={};active=set()
        for o in j.ops:
            p=ps[o.id];used=set(p);begin=p[0]+1
            if o.center in prev and (prev[o.center],o.id) not in j.wait:begin=ps[prev[o.center]][-1]+1
            prev[o.center]=o.id;g=m.g[o.center]
            for t in g[bisect_left(g,begin):bisect_right(g,p[-1])]:
                need(t in used or not fits(o.center,t,o.workers),f'C2/C3 voluntary interruption or delayed successor {o.id}@{t}')
            active.update(p)
        for k in prev:
            r=min(o.workers for o in j.ops if o.center==k);g=m.g[k]
            for t in g[bisect_left(g,min(active)):bisect_right(g,max(active))]:
                need(t in active or t in j.gap_exceptions or not fits(k,t,r),f'C8 idle OT {j.id}@{t}')
    need(m.required<=selected,'C9 mandatory OT missing')
    for o,p in m.locked.items():need(mp.get(o)==p,'C9 locked pattern changed '+o)
    for a,b in m.incompat:need(not(set(mp.get(a,()))&set(mp.get(b,()))),f'C5 incompatible {a},{b}')
    return errors


class WorkforceModel:
    chain_specs=FixedModel.chain_specs
    flexible=True;workforce=True
    def __init__(self,availability,horizon,*,window=None,authorized,fixed=None,external_locations=(),office_bounds=None,slots_per_day=240,start_stride=10,workers=4,log=False,pattern_limit=80,weights=None,frozen=0,locked=None,required=(),prior=None,incompat=(),stability_slots=None):
        self.H=horizon;self.H0=window if window is not None else horizon;self.day=slots_per_day;self.office_bounds=office_bounds;self.stride=start_stride;self.workers=workers;self.log=log;self.pattern_limit=pattern_limit;self.w={**DEFAULT_WEIGHTS,**(weights or {})}
        if not 0<self.H0<=self.H or pattern_limit<2 or start_stride<1:raise ValueError('Invalid horizon or pattern limit')
        self.N=Counter(availability);self.B=Counter(fixed or {});self.external_locations=set(external_locations);self.freeze=frozen;self.locked={k:tuple(v) for k,v in (locked or {}).items()};self.required=set(required);self.prior={k:tuple(v) for k,v in (prior or {}).items()};self.stability_slots=set(stability_slots or ());self.incompat=list(incompat);self.A={}
        for e,ss in authorized.items():self.A.setdefault(prefix4(e),set()).update(ss)
        self.gs=defaultdict(set);self.cap=Counter();self.fixed=Counter();self.conflicts=[];self.empty_reasons={};self.stats={};self.jobs={}
        for (k,t),n in self.N.items():
            if not isinstance(n,int) or n<0 or not 0<=t<horizon or (n and office_bounds and not office_bounds[0]<=t%self.day<office_bounds[1]):raise ValueError('Invalid workforce calendar')
            if n:self.gs[k].add(t);self.cap[k,t//self.day]+=n
        for (k,t),n in self.B.items():
            if not isinstance(n,int) or not 0<=n<=self.N[k,t]:raise ValueError('Invalid fixed workforce commitment')
            self.fixed[k,t//self.day]+=n
        self.Q={key:4*n//5 for key,n in self.cap.items()};self.conflicts=[str(key) for key,n in self.fixed.items() if n>self.Q.get(key,0)]
        if self.conflicts:raise ValueError('Fixed commitments exceed daily cap: '+str(self.conflicts))
        self.g={k:tuple(sorted(ss)) for k,ss in self.gs.items()};self.grid={k:tuple(t for t in g if (t%self.day-(office_bounds[0] if office_bounds else 0))%self.stride==0) for k,g in self.g.items()};self.days=defaultdict(tuple)
        for k,g in self.g.items():
            d=defaultdict(list)
            for t in g:d[t//self.day].append(t)
            for day,ts in d.items():self.days[k,day]=tuple(ts)
        self._incompat=defaultdict(set)
        for a,b in self.incompat:self._incompat[a].add(b);self._incompat[b].add(a)
    def bundle(self,j,ps):return dict(ot=j.id,ops=j.ops,patterns=[ps[o.id] for o in j.ops],finish=max(p[-1]+1 for p in ps.values()))
    def chain_pattern(self,j,ops,start,state):
        k=ops[0].center;g=self.g.get(k,());pos=bisect_left(g,start);p={};own=Counter();prior=None
        if pos>=len(g) or g[pos]!=start or start<max(j.release,self.freeze):return None
        for o in ops:
            r=o.workers;cur=[];av=self.A.get(o.installation,set());conf=set().union(*(set(state.mp.get(other,())) for other in self._incompat[o.id]))
            while len(cur)<o.duration:
                if pos>=len(g):return None
                t=g[pos];pos+=1;d=t//self.day;remain=state.quota(k,t)-own[d]
                isstart=prior is None and not cur
                if remain-state.due[k,t]<r:
                    if isstart:return None
                    # A due team may pause only on a quota shortage. The quota
                    # cannot grow until next day; skip to next eligible day.
                    pos=bisect_left(g,(d+1)*self.day,pos);continue
                if state.work[k,t]+r+self.B[k,t]>self.N[k,t] or t not in av or state.inst[k,o.installation,t] or (k,o.installation,t) in self.external_locations or t in conf:return None
                if own[d]+r+state.daily[k,d]>state.residual(k,d):return None
                cur.append(t);own[d]+=r
            p[o.id]=tuple(cur)
            if o.id in self.locked and p[o.id]!=self.locked[o.id]:return None
            prior=o.id
        return p
    def compatible(self,j,b,state):
        p=profile(self,j,b);own=Counter()
        for (k,t),n in p.work.items():
            if n+state.work[k,t]+self.B[k,t]>self.N[k,t]:return False
            own[k,t//self.day]+=n
        if any(n+state.daily[key]>state.residual(*key) for key,n in own.items()):return False
        if any(n+state.inst[key]+int(key in self.external_locations)>1 for key,n in p.inst.items()):return False
        if any((a,t) in p.opslots and (b,t) in p.opslots for a,b in self.incompat for t in p.active):return False
        # A requirement is conditional on a skipped slot. Prior own load is
        # reconstructed only when needed, not for every candidate slot.
        if p.req:
            prefix=Counter()
            for k,t in sorted(set(p.req)|set(p.work),key=lambda x:(x[0],x[1])):
                key=k,t//self.day;r=p.req.get((k,t))
                if r is not None and state.quota(k,t)-prefix[key]-state.due[k,t]>=r:return False
                prefix[key]+=p.work[k,t]
        return True
    def candidates(self,j,state,deadline=None):
        specs=self.chain_specs(j)
        if not specs or any(not self.grid.get(c[0].center) for c in specs):return
        ids={o.id:i for i,c in enumerate(specs) for o in c};deps=set(j.dependencies)|set(j.wait);done=set();order=[]
        while len(done)<len(specs):
            ready=[i for i in range(len(specs)) if i not in done and all(ids[a] in done or ids[a]==i for a,b in deps if ids[b]==i)]
            if not ready:return
            i=max(ready,key=lambda i:sum(o.duration for o in specs[i]));order.append(i);done.add(i)
        lead=specs[order[0]];grid=self.grid[lead[0].center];begin=max(j.release,self.freeze)
        for anchor in grid[bisect_left(grid,begin):bisect_left(grid,self.H0)]:
            if deadline is not None and time.monotonic()>deadline:return
            ps={};ok=True
            for idx,i in enumerate(order):
                ops=specs[i];k=ops[0].center;lower=anchor
                for a,b in deps:
                    if ids[b]==i and a in ps:lower=max(lower,ps[a][-1]+1)
                gg=self.grid[k];ix=bisect_left(gg,lower);gi=bisect_left(self.g[k],lower)
                starts=[anchor] if idx==0 else sorted(set(gg[ix:ix+12])|set(self.g[k][gi:gi+1]))
                q=None
                for t in starts:
                    # Same-center chains separated by explicit wait are supported conservatively;
                    # reject if the combined pattern overlaps or exceeds capacity.
                    q=self.chain_pattern(j,ops,t,state)
                    if q is not None and all(q[b][0]>q[a][-1] for a,b in deps if a in q and b in q):break
                    q=None
                if q is None:ok=False;break
                ps.update(q)
            if not ok or len(ps)!=len(j.ops) or any(ps[b][0]<=ps[a][-1] for a,b in deps):continue
            prev={}
            for o in j.ops:
                if o.center in prev and ps[o.id][0]<=ps[prev[o.center]][-1]:ok=False;break
                prev[o.center]=o.id
            if not ok:continue
            b=self.bundle(j,ps)
            if self.compatible(j,b,state):yield b
    def gain(self,j,b,state,total,n,M):
        loads=Counter();occ=set();active=set();w=self.w
        for o,p in zip(b['ops'],b['patterns']):
            for t in p:loads[o.center,t//self.day]+=o.workers;occ.add((o.installation,t));active.add(t)
        value=w['priority']*j.priority*(self.H+1-b['finish'])/(n*(self.H+1))
        for key,d in loads.items():
            if key[1]*self.day>=self.H0:continue
            old=(state.daily[key]+self.fixed[key])/self.cap[key];new=old+d/self.cap[key]
            value+=(w['useful']*(min(new,.5)-min(old,.5))+w['under']*(max(0,.3-old)-max(0,.3-new))-w['orange']*(max(0,new-.5)-max(0,old-.5)))/M
        return value-(w['occupation']*len(occ-state.occ)+w['span']*len(active))/total
    def catalog_seed(self,ots,deadline=None):
        self.jobs={j.id:j for j in ots};catalog={j.id:[self.grid.get(c[0].center,()) for c in self.chain_specs(j)] for j in ots};seed=[];state=State(self)
        if self.required or self.locked or self.prior:return catalog,{},seed
        total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));M=max(1,sum(d*self.day<self.H0 for k,d in self.cap))
        for j in sorted(ots,key=lambda j:(-j.priority,sum(o.duration for o in j.ops),j.id)):
            if deadline is not None and time.monotonic()>=deadline:break
            best=None;score=0
            for b in self.candidates(j,state,deadline):
                v=self.gain(j,b,state,total,n,M)
                if v>score+1e-12:score=v;best=b
            if best is not None:seed.append(best);state.add(best)
        return catalog,{},seed
    def solve(self,ots,seconds=60,backend='cp-sat',build_only=False,*,incumbent=None,free_ids=None,catalog=None,deadline=None):
        if build_only or incumbent is None or free_ids is None:raise ValueError('V9 supports hybrid local pattern optimization only')
        if validate_workforce(self,ots,incumbent):raise ValueError('Invalid incumbent')
        return self.solve_patterns(ots,seconds,backend,incumbent,free_ids,deadline)
    def solve_patterns(self,ots,seconds,backend,incumbent,free_ids,deadline):
        begin=time.monotonic();fixed=[b for b in incumbent if b['ot'] not in free_ids];old={b['ot']:b for b in incumbent};state=State(self,fixed);jobs=self.jobs
        L=Linear(backend);w=self.w;total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));M=max(1,sum(d*self.day<self.H0 for k,d in self.cap));allb={};hint={};busy=defaultdict(Counter);due=defaultdict(Counter);inst=defaultdict(Counter);occ=defaultdict(set);opactive=defaultdict(Counter);load=defaultdict(Counter);requirements=defaultdict(list);extra_spans=[]
        for jid in sorted(free_ids):
            j=jobs[jid];pool={}
            def add(b):pool.setdefault(tuple(map(tuple,b['patterns'])),b)
            if jid in old:add(old[jid])
            context=State(self,[b for b in incumbent if b['ot']!=jid])
            for st in (state,context):
                if deadline is not None and time.monotonic()>deadline:break
                for b in self.candidates(j,st,deadline):add(b)
            ranked=sorted(pool.values(),key=lambda b:self.gain(j,b,state,total,n,M),reverse=True);chosen=[];seen=set()
            def keep(b):
                key=tuple(map(tuple,b['patterns']))
                if key not in seen and len(chosen)<self.pattern_limit:chosen.append(b);seen.add(key)
            if jid in old:keep(old[jid])
            for b in ranked[:self.pattern_limit//2]:keep(b)
            temporal=sorted(ranked,key=lambda b:min(p[0] for p in b['patterns']))
            if temporal:
                for i in range(self.pattern_limit):keep(temporal[round(i*(len(temporal)-1)/max(1,self.pattern_limit-1))])
            for b in ranked:keep(b)
            vs=[]
            for b in chosen:
                p=profile(self,j,b);v=L.var(name=f'pattern_{jid}_{len(vs)}');vs.append(v);allb[v]=b;hint[v]=int(jid in old and tuple(map(tuple,b['patterns']))==tuple(map(tuple,old[jid]['patterns'])))
                L.obj({v:1},-w['priority']*j.priority*(self.H+1-b['finish'])/(n*(self.H+1))+w['span']*len(p.active)/total)
                for key,r in p.work.items():busy[key][v]+=r;load[key[0],key[1]//self.day][v]+=r
                for key,r in p.due.items():due[key][v]+=r
                for key,r in p.inst.items():inst[key][v]+=r
                for key in p.occ-state.occ:occ[key].add(v)
                for o,t in p.opslots:
                    if o in self._incompat:opactive[o,t][v]+=1
                for key,r in p.req.items():requirements[key].append((v,r))
                if self.stability_slots:
                    for o,s in zip(b['ops'],b['patterns']):
                        prior=self.prior.get(o.id,());a=set(prior)&self.stability_slots;ss=set(prior[:1])&self.stability_slots;aa=set(s)&self.stability_slots;bb=set(s[:1])&self.stability_slots
                        L.obj({v:1},w['stability']*(len(aa^a)+len(bb^ss)-len(a)-len(ss))/total)
                extra_spans.extend((v,j,p,t) for t in j.gap_exceptions if min(p.active)<=t<=max(p.active) and t not in p.active)
            L.row({v:1 for v in vs},lo=1 if jid in self.required or any(o.id in self.locked for o in j.ops) else 0,hi=1)
        for b in fixed:
            p=state.profiles[b['ot']];j=jobs[b['ot']]
            for key,r in p.req.items():requirements[key].append((None,r))
            extra_spans.extend((None,j,p,t) for t in j.gap_exceptions if min(p.active)<=t<=max(p.active) and t not in p.active)
        for key,e in busy.items():L.row(e,hi=self.N[key]-self.B[key]-state.work[key])
        for key,e in inst.items():L.row(e,hi=1-state.inst[key]-int(key in self.external_locations))
        for a,b in self.incompat:
            for t in {t for o,t in opactive if o in (a,b)}:
                e=opactive[a,t]+opactive[b,t];L.row(e,hi=1-int(t in state.mp.get(a,()))-int(t in state.mp.get(b,())))
        # Exact combined continuation conditions; due load excludes new starts.
        # No active operation of the same OT/center can occur at its own gap.
        want=set(requirements)
        for v,j,p,t in extra_spans:want.update((k,t) for k in p.mins if t in self.gs[k])
        byday=defaultdict(list)
        for k,t in want:byday[k,t//self.day].append(t)
        expressions={}
        for (k,d),ts in byday.items():
            pref=Counter();ix=0;g=self.days[k,d]
            for t in sorted(set(ts)):
                while ix<len(g) and g[ix]<t:pref.update(busy.get((k,g[ix]),{}));ix+=1
                e=pref+due.get((k,t),Counter());const=state.prefix(k,t)+state.due[k,t];expressions[k,t]=(e,state.residual(k,d)-const)
                for v,r in set(requirements.get((k,t),())):
                    threshold=state.residual(k,d)-const-r+1
                    if threshold<=0:continue
                    if v is None:L.row(e,lo=threshold)
                    else:
                        a=dict(e);a[v]=a.get(v,0)-threshold;L.row(a,lo=0)
        # Authorized C8 gap may contribute to usable-time span. Reify exact
        # quota fit; this is usually empty in initial SAP planning.
        for v,j,p,t in extra_spans:
            usable=[];always=False
            for k,r in p.mins.items():
                if t not in self.gs[k]:continue
                e,res=expressions[k,t];th=res-r+1
                if th<=0:continue
                if not e:always=True;continue
                z=L.var();a=dict(e);a[z]=a.get(z,0)+th;L.row(a,lo=th)
                a=dict(e);a[z]=a.get(z,0)+self.Q[k,t//self.day];L.row(a,hi=th-1+self.Q[k,t//self.day]); # replaced below with exact upper implication
                # z=1 means e<=th-1, z=0 means e>=th.
                L.derive(z,lambda h,e=dict(e),th=th:int(L.value(e,h)<th));usable.append(z)
            if always:
                if v is not None:L.obj({v:1},w['span']/total)
            elif usable:
                q=L.var();L.derive(q,lambda h,v=v,us=usable:int((v is None or h[v]) and any(h[z] for z in us)))
                if v is not None:L.row({q:1,v:-1},hi=0)
                for z in usable:
                    e={q:1,z:-1};
                    if v is not None:e[v]=-1
                    L.row(e,lo=-1 if v is not None else 0)
                L.row({q:1,**{z:-1 for z in usable}},hi=0);L.obj({q:1},w['span']/total)
        for vs,count in Counter(tuple(sorted(vs)) for vs in occ.values()).items():
            if len(vs)==1:L.obj({vs[0]:1},w['occupation']*count/total);continue
            q=L.var();L.derive(q,lambda h,vs=vs:int(any(h[v] for v in vs)))
            for v in vs:L.row({v:1,q:-1},hi=0)
            L.row({**{v:-1 for v in vs},q:1},hi=0);L.obj({q:1},w['occupation']*count/total)
        for key,cap in self.cap.items():
            fixed_load=self.fixed[key]+state.daily[key];e=dict(load[key]);L.row(e,hi=self.Q[key]-fixed_load)
            if key[1]*self.day>=self.H0 or not e:continue
            for label,upper,weight in [('useful',5*cap,-w['useful']),('under',3*cap,w['under']),('orange',3*cap,w['orange'])]:
                q=L.var(0,upper);L.obj({q:1},weight/(10*cap*M))
                if label=='useful':L.row({**{v:-10*x for v,x in e.items()},q:1},hi=10*fixed_load);L.derive(q,lambda h,e=e,f=fixed_load,c=cap:min(5*c,10*(f+L.value(e,h))))
                elif label=='under':L.row({**{v:10*x for v,x in e.items()},q:1},lo=3*cap-10*fixed_load);L.derive(q,lambda h,e=e,f=fixed_load,c=cap:max(0,3*c-10*(f+L.value(e,h))))
                else:L.row({**{v:10*x for v,x in e.items()},q:-1},hi=5*cap-10*fixed_load);L.derive(q,lambda h,e=e,f=fixed_load,c=cap:max(0,10*(f+L.value(e,h))-5*c))
        self.stats=dict(variables=len(L.cost),linear_constraints=L.rows,candidate_bundles=len(allb),build_seconds=round(time.monotonic()-begin,3))
        if not L.cost:return SimpleNamespace(status=1,x=True,message='FEASIBLE'),fixed,len(allb)
        L.complete_hint(hint);self.stats['hint_variables']=len(L.cost)
        budget=seconds if deadline is None else min(seconds,deadline-time.monotonic())
        if budget<=0:return SimpleNamespace(status=3,x=None,message='BUDGET_EXHAUSTED'),[],len(allb)
        r=L.solve(budget,self.workers,self.log);plan=fixed+[b for v,b in allb.items() if r.x is not None and r.x[v]>.5]
        return r,plan,len(allb)
