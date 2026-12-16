"""V8 flexible reserve. Exact feasibility on a restricted whole-OT pattern domain.
No fixed 16:00 closure. Continuation pauses at declared closures or exhausted
residual daily quota; fixed external commitments are charged in advance.
"""
from bisect import bisect_left, bisect_right
from collections import Counter,defaultdict
from types import SimpleNamespace
import random,time
from scalable import Model as FixedModel, Linear

class State:
    def __init__(self,m,bundles=()):
        self.m=m;self.busy=defaultdict(list);self.inst=set();self.mp={}
        for b in bundles:self.add(b)
    def add(self,b):
        for o,p in zip(b['ops'],b['patterns']):
            self.mp[o.id]=p
            for t in p:self.busy[o.center,t//self.m.day].append(t);self.inst.add((o.installation,t))
        for k in {o.center for o in b['ops']}:
            for d in {t//self.m.day for o,p in zip(b['ops'],b['patterns']) if o.center==k for t in p}:
                self.busy[k,d].sort()
    def prefix(self,k,t):return bisect_left(self.busy[k,t//self.m.day],t)
    def residual(self,k,d):return self.m.Q.get((k,d),0)-self.m.fixed[k,d]
    def exhausted(self,k,t):return self.prefix(k,t)>=self.residual(k,t//self.m.day)


def gaps(m,j,b):
    """Earliest skipped eligible slot per center/day; selected pattern requires
    that the cumulative prior routine load has reached the residual quota there.
    Includes intra-chain continuity (C2/C3) and OT-wide continuity (C8)."""
    ps=dict(zip((o.id for o in b['ops']),b['patterns'])); req={};active=set().union(*map(set,b['patterns']))
    def collect(k,first,last,used,exceptions=()):
        g=m.g[k]; a=bisect_left(g,first); z=bisect_right(g,last)
        for t in g[a:z]:
            if t not in used and t not in exceptions:
                key=(k,t//m.day);req[key]=min(req.get(key,t),t)
    for chain in m.chain_specs(j):
        pp=[ps[o.id] for o in chain];used=set().union(*map(set,pp));collect(chain[0].center,pp[0][0],pp[-1][-1],used)
    # Keep the original union-of-required-centers OT rule, but exclude exhausted days.
    if len(m.chain_specs(j))>1:
        for k in {o.center for o in j.ops}:collect(k,min(active),max(active),active,j.gap_exceptions)
    return req


def span(m,j,b,state):
    active=set().union(*map(set,b['patterns']));a,z=min(active),max(active)
    return len(active)+sum(a<=t<=z and t not in active and any(t in m.gs[k] and not state.exhausted(k,t) for k in {o.center for o in j.ops}) for t in j.gap_exceptions)


def validate_flexible(m,ots,bundles):
    """Independent decoded-plan audit. Never relies on the candidate generator."""
    errors=[];jobs={j.id:j for j in ots};selected=set();mp={};busy=defaultdict(list)
    def need(ok,msg):
        if not ok:errors.append(msg)
    need(not m.conflicts,'Input calendar conflict')
    for b in bundles:
        j=jobs.get(b['ot']);need(j is not None,'Unknown OT '+b['ot'])
        if j is None:continue
        need(j.id not in selected,'Duplicate selected OT '+j.id);selected.add(j.id)
        if list(b['ops'])!=j.ops or len(b['patterns'])!=len(j.ops):errors.append('C1: incomplete operation list '+j.id);continue
        for o,p in zip(j.ops,b['patterns']):
            if not p or len(p)!=o.duration or tuple(p)!=tuple(sorted(set(p))):errors.append('C2: invalid duration/order '+o.id);continue
            p=tuple(p);mp[o.id]=p
            need(p[0]>=j.release and p[-1]<m.H,'C2: release/horizon '+o.id)
            need(o.id in m.locked or p[0]>=m.freeze,'C9: frozen start '+o.id)
            for t in p:
                need(t in m.c[o.center] and t in m.gs[o.center] and (o.center,t) not in m.B,'C5: unavailable center '+o.id+f'@{t}')
                if m.office_bounds:need(m.office_bounds[0]<=t%m.day<m.office_bounds[1],'Office: operation outside office hours '+o.id+f'@{t}')
                need(t in m.A.get(o.installation,set()),'C6: installation unavailable '+o.id+f'@{t}')
                busy[o.center,t//m.day].append(t)
    for key,ts in busy.items():
        need(len(ts)==len(set(ts)),f'C5: center overlap {key}')
        need(len(ts)+m.fixed[key]<=m.Q.get(key,0),f'C7: above 80% {key}')
        ts.sort()
    def usable(k,t):return t in m.gs[k] and bisect_left(busy[k,t//m.day],t)<m.Q.get((k,t//m.day),0)-m.fixed[k,t//m.day]
    need(m.required<=selected,'C9: required OT missing')
    for j in ots:
        need(all((o.id in mp)==(j.id in selected) for o in j.ops),'C1: partial OT '+j.id)
        if j.id not in selected or not all(o.id in mp for o in j.ops):continue
        prev={};active=set()
        for o in j.ops:
            p=mp[o.id];used=set(p);g=m.g[o.center]
            for t in g[bisect_left(g,p[0]):bisect_right(g,p[-1])]:
                need(t in used or not usable(o.center,t),f'C2: voluntary interruption {o.id}@{t}')
            if o.center in prev:
                a=prev[o.center];last=mp[a.id][-1];need(p[0]>last,f'C3: sequence {a.id}->{o.id}')
                if (a.id,o.id) not in j.wait:
                    for t in g[bisect_right(g,last):bisect_left(g,p[0])]:need(not usable(o.center,t),f'C3: voluntary chain gap {a.id}->{o.id}@{t}')
            prev[o.center]=o;active.update(p)
        for a,b in set(j.dependencies)|set(j.wait):need(mp[b][0]>mp[a][-1],f'C4: precedence {a}->{b}')
        need(min(active)<m.H0 or any(o.id in m.locked for o in j.ops),'C9: new OT in extension '+j.id)
        first,last=min(active),max(active)
        for k in prev:
            g=m.g[k]
            for t in g[bisect_left(g,first):bisect_right(g,last)]:need(t in active or t in j.gap_exceptions or not usable(k,t),f'C8: idle OT {j.id}@{t}')
    for o,p in m.locked.items():need(mp.get(o)==p,'C9: locked pattern changed '+o)
    for a,b in m.incompat:need(not(set(mp.get(a,()))&set(mp.get(b,()))),f'C5: incompatible {a},{b}')
    return errors


class FlexibleModel(FixedModel):
    def __init__(self,*args,pattern_limit=80,**kw):
        kw['flexible']=True
        if kw.get('routine') is None:
            # Full physical free clock, not a capped time window.
            physical=args[0] if args else kw['physical'];fixed=set(kw.get('fixed',()))
            kw['routine']={k:{t for t in ss if (k,t) not in fixed} for k,ss in physical.items()}
        super().__init__(*args,**kw)
        if pattern_limit<2:raise ValueError('pattern_limit must be >=2')
        self.pattern_limit=pattern_limit;self.days=defaultdict(tuple);self.grid={}
        for k,g in self.g.items():
            by=defaultdict(list)
            for t in g:by[t//self.day].append(t)
            for d,ts in by.items():self.days[k,d]=tuple(ts)
            # Grid anchored at office opening; no restriction on followers/resumption.
            self.grid[k]=tuple(t for t in g if (t-(self.office_bounds[0] if self.office_bounds else by[t//self.day][0]%self.day))%self.day%self.stride==0)
        self._bad={};self._g_index={k:{t:i for i,t in enumerate(g)} for k,g in self.g.items()}
        self._incompat=defaultdict(set)
        for a,b in self.incompat:self._incompat[a].add(b);self._incompat[b].add(a)
    def chain_pattern(self,j,ops,start,state):
        k=ops[0].center;remaining=sum(o.duration for o in ops);p=[];day=start//self.day
        if start<max(j.release,self.freeze) or start not in self.gs[k]:return None
        for d in range(day,(self.H+self.day-1)//self.day):
            ts=self.days[k,d];a=bisect_left(ts,start) if d==day else 0
            if a==len(ts):continue
            old=state.busy[k,d];quota=state.residual(k,d);before=bisect_left(old,ts[a]);left=quota-before
            if left<=0:
                if d==day:return None
                continue
            n=min(remaining,left,len(ts)-a);part=ts[a:a+n]
            if not part:continue
            # An existing OT is not a calendar closure. Reject rather than jumping over it.
            if bisect_right(old,part[-1])!=bisect_left(old,part[0]) or len(old)+n>quota:return None
            p.extend(part);remaining-=n
            if not remaining:break
        if remaining:return None
        out={};off=0
        for o in ops:
            q=tuple(p[off:off+o.duration]);off+=o.duration
            if any(t not in self.A.get(o.installation,set()) for t in q):return None
            if o.id in self.locked and q!=self.locked[o.id]:return None
            if any(set(q)&set(state.mp.get(other,())) for other in self._incompat[o.id]):return None
            out[o.id]=q
        return out
    def bundle(self,j,ps):return dict(ot=j.id,ops=j.ops,patterns=[ps[o.id] for o in j.ops],finish=max(p[-1]+1 for p in ps.values()))
    def candidates(self,j,state,deadline=None):
        specs=self.chain_specs(j)
        if not specs:return
        # Start with the longest chain; dependent chains are ordered topologically.
        ids={o.id:i for i,ops in enumerate(specs) for o in ops};deps=set(j.dependencies)|set(j.wait);done=set();order=[]
        while len(done)<len(specs):
            ready=[i for i in range(len(specs)) if i not in done and all(ids[a] in done or ids[a]==i for a,b in deps if ids[b]==i)]
            if not ready:return
            i=max(ready,key=lambda i:sum(o.duration for o in specs[i]));order.append(i);done.add(i)
        lead=specs[order[0]];grid=self.grid[lead[0].center];begin=max(j.release,self.freeze)
        for anchor in grid[bisect_left(grid,begin):bisect_left(grid,self.H0)]:
            if deadline is not None and time.monotonic()>deadline:return
            ps={};partial=[];ok=True
            # Each following chain tries nearby aligned starts. Bounded constructive
            # domain, not an exhaustive Cartesian product. Exact incumbent added later.
            for idx,i in enumerate(order):
                ops=specs[i];k=ops[0].center;lower=anchor
                for a,b in deps:
                    if ids[b]==i and a in ps:lower=max(lower,ps[a][-1]+1)
                if idx==0:starts=[anchor]
                else:
                    gg=self.grid[k];ix=bisect_left(gg,lower);starts=gg[ix:ix+12]
                    # Exact precedence boundary or first free slot after it is allowed.
                    gi=bisect_left(self.g[k],lower)
                    if gi<len(self.g[k]):starts=tuple(sorted(set(starts)|{self.g[k][gi]}))
                q=None
                for t in starts:
                    if idx and ps and t>max(p[-1]+1 for p in ps.values())+self.day:break
                    # Use a lightweight overlay for same-center separate chains and safety.
                    st=state
                    if partial:
                        st=State(self);st.busy=defaultdict(list,{key:list(v) for key,v in state.busy.items()});st.mp=dict(state.mp)
                        for po,pv in partial:st.mp[po.id]=pv;[st.busy[po.center,x//self.day].append(x) for x in pv]
                        for v in st.busy.values():v.sort()
                    q=self.chain_pattern(j,ops,t,st)
                    if q is not None and all(q[b][0]>q[a][-1] for a,b in deps if a in q and b in q):break
                    q=None
                if q is None:ok=False;break
                ps.update(q);partial.extend((o,q[o.id]) for o in ops)
            if not ok or len(ps)!=len(j.ops):continue
            if any(ps[b][0]<=ps[a][-1] for a,b in deps):continue
            b=self.bundle(j,ps)
            if min(p[0] for p in ps.values())>=self.H0:continue
            # OT-wide no-idle rule, plus cross-chain safety. Single chains already valid.
            if len(specs)>1:
                if any(set(ps[a])&set(ps[b]) for a,b in self.incompat if a in ps and b in ps):continue
                own=defaultdict(list)
                for o,p in partial:
                    for t in p:own[o.center,t//self.day].append(t)
                if any(len(v)!=len(set(v)) or len(v)+len(state.busy[key])>state.residual(*key) for key,v in own.items()):continue
                if any(state.prefix(k,t)+sum(x<t for x in own[k,d])<state.residual(k,d) for (k,d),t in gaps(self,j,b).items()):continue
            yield b
    def gain(self,j,b,state,total,n,M):
        loads=Counter((o.center,t//self.day) for o,p in zip(j.ops,b['patterns']) for t in p);w=self.w
        value=w['priority']*j.priority*(self.H+1-b['finish'])/(n*(self.H+1))
        for key,d in loads.items():
            if key[1]*self.day>=self.H0:continue
            old=(len(state.busy[key])+self.fixed[key])/self.cap[key];new=old+d/self.cap[key]
            value+=(w['useful']*(min(new,.5)-min(old,.5))+w['under']*(max(0,.3-old)-max(0,.3-new))-w['orange']*(max(0,new-.5)-max(0,old-.5)))/M
        active={(o.installation,t) for o,p in zip(j.ops,b['patterns']) for t in p}
        return value-(w['occupation']*len(active-state.inst)+w['span']*len(set().union(*map(set,b['patterns']))))/total
    def catalog_seed(self,ots):
        if self.conflicts:raise ValueError('; '.join(self.conflicts))
        catalog={j.id:[list(self.grid[c[0].center]) for c in self.chain_specs(j)] for j in ots};seed=[];state=State(self)
        if self.required or self.locked or self.prior:return catalog,{},seed
        total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));M=max(1,sum(d*self.day<self.H0 for k,d in self.cap))
        for j in sorted(ots,key=lambda j:(-j.priority,sum(o.duration for o in j.ops),j.id)):
            best=None;score=0
            for b in self.candidates(j,state):
                v=self.gain(j,b,state,total,n,M)
                if v>score+1e-12:score=v;best=b
            if best is not None:seed.append(best);state.add(best)
        return catalog,{},seed
    def solve(self,ots,seconds=60,backend='cp-sat',build_only=False,*,incumbent=None,free_ids=None,catalog=None,deadline=None):
        if build_only or incumbent is None or free_ids is None:raise ValueError('Flexible reserve uses hybrid local pattern optimization; global/build-only unsupported')
        if validate_flexible(self,ots,incumbent):raise ValueError('Invalid incumbent')
        return self.solve_patterns(ots,seconds,backend,incumbent,free_ids,deadline)
    def solve_patterns(self,ots,seconds,backend,incumbent,free_ids,deadline):
        begin=time.monotonic();fixed=[b for b in incumbent if b['ot'] not in free_ids];old={b['ot']:b for b in incumbent};state=State(self,fixed);jobs={j.id:j for j in ots}
        L=Linear(backend);w=self.w;total=max(1,sum(o.duration for j in ots for o in j.ops));n=max(1,len(ots));M=max(1,sum(d*self.day<self.H0 for k,d in self.cap));groups={};allb={};hint={};busy=defaultdict(list);occ=defaultdict(list);opactive=defaultdict(list);load=defaultdict(Counter);requirements=defaultdict(list);extra_spans=[]
        # Candidate catalog is bounded; always retain exact incumbent. Generate
        # alternatives from fixed-only and incumbent-minus-OT contexts.
        for jid in sorted(free_ids):
            j=jobs[jid];pool={}
            def add(b):pool.setdefault(tuple(map(tuple,b['patterns'])),b)
            if jid in old:add(old[jid])
            context=State(self,[b for b in incumbent if b['ot']!=jid])
            contexts=[state,context] if len(fixed)!=len(incumbent)-(jid in old) else [state]
            for st in contexts:
                if deadline is not None and time.monotonic()>deadline:break
                for b in self.candidates(j,st,deadline):add(b)
            def rank(b):return self.gain(j,b,state,total,n,M)
            candidates=list(pool.values());ranked=sorted(candidates,key=rank,reverse=True);chosen=[];seen=set()
            def keep(b):
                key=tuple(map(tuple,b['patterns']))
                if key not in seen and len(chosen)<self.pattern_limit:chosen.append(b);seen.add(key)
            if jid in old:keep(old[jid])
            for b in ranked[:self.pattern_limit//2]:keep(b)
            # Preserve alternatives from across the entire horizon, not only early days.
            temporal=sorted(candidates,key=lambda b:min(p[0] for p in b['patterns']))
            if temporal:
                for i in range(self.pattern_limit):keep(temporal[round(i*(len(temporal)-1)/max(1,self.pattern_limit-1))])
            for b in ranked:keep(b)
            vs=[]
            for b in chosen:
                v=L.var(name=f'pattern_{jid}_{len(vs)}');vs.append(v);allb[v]=b;hint[v]=int(jid in old and tuple(map(tuple,b['patterns']))==tuple(map(tuple,old[jid]['patterns'])))
                active=set().union(*map(set,b['patterns']));L.obj({v:1},-w['priority']*j.priority*(self.H+1-b['finish'])/(n*(self.H+1))+w['span']*len(active)/total)
                if j.gap_exceptions:extra_spans.extend((v,j,t) for t in j.gap_exceptions if min(active)<=t<=max(active) and t not in active)
                for o,p in zip(j.ops,b['patterns']):
                    for t in p:
                        key=(o.center,t//self.day);busy[o.center,t].append(v);load[key][v]+=1
                        if (o.installation,t) not in state.inst:occ[o.installation,t].append(v)
                        if o.id in self._incompat:opactive[o.id,t].append(v)
                    if self.stability_slots:
                        prior=self.prior.get(o.id,());a=set(prior)&self.stability_slots;s=set(prior[:1])&self.stability_slots;aa=set(p)&self.stability_slots;ss=set(p[:1])&self.stability_slots
                        L.obj({v:1},w['stability']*(len(aa^a)+len(ss^s)-len(a)-len(s))/total)
                for (k,d),t in gaps(self,j,b).items():requirements[k,d,t].append(v)
            groups[jid]=vs;L.row({v:1 for v in vs},lo=1 if jid in self.required or any(o.id in self.locked for o in j.ops) else 0,hi=1)
        for b in fixed:
            for (k,d),t in gaps(self,jobs[b['ot']],b).items():requirements[k,d,t].append(None)
            j=jobs[b['ot']];active=set().union(*map(set,b['patterns']))
            extra_spans.extend((None,j,t) for t in j.gap_exceptions if min(active)<=t<=max(active) and t not in active)
        for (k,t),vs in busy.items():L.row(dict(Counter(vs)),hi=1-int(t in state.busy[k,t//self.day]))
        for a,b in self.incompat:
            for t in set(t for o,t in opactive if o in (a,b)):
                vs=opactive[a,t]+opactive[b,t];L.row(dict(Counter(vs)),hi=1-int(t in state.mp.get(a,()))-int(t in state.mp.get(b,())))
        # Conditional quota exhaustion. Prefix counts include exact fixed work.
        # Reuse threshold expressions for C2, C3, C8 and authorized idle span.
        sat={}
        def saturation(k,d,t):
            key=(k,d,t)
            if key in sat:return sat[key]
            residual=state.residual(k,d)-state.prefix(k,t);e=Counter()
            if residual<=0:sat[key]=(None,1);return sat[key]
            for x in self.days[k,d]:
                if x>=t:break
                e.update(busy.get((k,x),()))
            if not e:sat[key]=(None,0);return sat[key]
            z=L.var();a=dict(e);a[z]=-residual;L.row(a,lo=0)
            # prefix <= residual always by the daily capacity constraint.
            a=dict(e);a[z]=-1;L.row(a,hi=residual-1)
            L.derive(z,lambda h,e=dict(e),r=residual:int(L.value(e,h)>=r));sat[key]=(z,None);return sat[key]
        for (k,d,t),vs in requirements.items():
            z,const=saturation(k,d,t)
            for v in set(vs):
                if z is None:
                    if not const:L.eq({} if v is None else {v:1},1 if v is None else 0)
                elif v is None:L.eq({z:1},1)
                else:L.row({v:1,z:-1},hi=0)
        for v,j,t in extra_spans:
            # An explicitly authorized gap counts toward working-time span only
            # when at least one required center still has usable capacity.
            zs=[];always=False
            for k in {o.center for o in j.ops}:
                if t not in self.gs[k]:continue
                z,c=saturation(k,t//self.day,t)
                if z is None:always|=not c
                else:zs.append(z)
            if always:
                if v is not None:L.obj({v:1},w['span']/total)
            elif zs:
                q=L.var();
                if v is not None:L.row({q:1,v:-1},hi=0)
                for z in zs:
                    e={q:1,z:1}
                    if v is not None:e[v]=-1
                    L.row(e,lo=0 if v is not None else 1)
                e={q:1};e.update(Counter(zs));L.row(e,hi=len(zs))
                L.derive(q,lambda h,v=v,zs=zs:int((v is None or h[v]) and any(not h[z] for z in zs)));L.obj({q:1},w['span']/total)
        # Installation union, grouped identical occupancy expressions.
        for vs,count in Counter(tuple(sorted(set(vs))) for vs in occ.values()).items():
            if len(vs)==1:L.obj({vs[0]:1},w['occupation']*count/total);continue
            q=L.var();L.derive(q,lambda h,vs=vs:int(any(h[v] for v in vs)))
            for v in vs:L.row({v:1,q:-1},hi=0)
            L.row({**{v:-1 for v in vs},q:1},hi=0);L.obj({q:1},w['occupation']*count/total)
        for key,cap in self.cap.items():
            fixed_load=self.fixed[key]+len(state.busy[key]);e=dict(load[key]);L.row(e,hi=self.Q[key]-fixed_load)
            if key[1]*self.day>=self.H0:continue
            # Constant-only center-days do not need variables in local solve.
            if not e:continue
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
