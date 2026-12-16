"""Independent checks on decoded schedule, not on objective or solver variables."""
from collections import Counter
from model import prefix4,zone

def mapping(bundles):return {o.id:tuple(p) for b in bundles for o,p in zip(b['ops'],b['patterns'])}

def validate(m,ots,bundles):
    if getattr(m,"workforce",False):
        from workforce import validate_workforce
        return validate_workforce(m,ots,bundles)
    if getattr(m,"flexible",False):
        from flexible import validate_flexible
        return validate_flexible(m,ots,bundles)
    mp=mapping(bundles);selected={b['ot'] for b in bundles}; errors=[];occupied=set()
    def require(ok,msg):
        if not ok:errors.append(msg)
    office=getattr(m,'office_bounds',None)
    if office is not None:
        office_start,office_end=office
        require(all(office_start<=t%m.day<office_end for ss in m.c.values() for t in ss),'Office: physical availability outside office hours')
        require(all(office_start<=t%m.day<office_end for ss in m.gs.values() for t in ss),'Office: routine calendar outside office hours')
        require(all(office_start<=t%m.day<office_end for k,t in m.B),'Office: fixed commitment outside office hours')
    jobs={j.id:j for j in ots}
    for b in bundles:
        if b['ot'] not in jobs:errors.append('Unknown selected OT '+b['ot']);continue
        require(list(b['ops'])==jobs[b['ot']].ops and len(b['patterns'])==len(b['ops']),f'Wrong operation list {b["ot"]}')
    require(len(selected)==len(bundles),'Duplicate selected OT')
    require(m.required<=selected,'Required OT missing')
    for j in ots:
        require(all((o.id in mp)==(j.id in selected) for o in j.ops),f'C1: partial OT {j.id}')
        if j.id not in selected:continue
        if not all(o.id in mp and mp[o.id] for o in j.ops):continue
        active=set(); previous={}
        for o in j.ops:
            p=mp[o.id];g=m.g[o.center];s=p[0];f=p[-1]+1
            require(len(p)==o.duration and tuple(t for t in g if s<=t<f)==p,f'C2: invalid continuation {o.id}')
            require(s>=j.release and f<=m.H,f'C2: release/horizon {o.id}')
            require(o.id in m.locked or s>=m.freeze,f'C9: new start in frozen week {o.id}')
            for t in p:
                if office is not None:require(office_start<=t%m.day<office_end,f'Office: operation outside office hours {o.id}@{t}')
                require(t in m.c[o.center] and t in m.gs[o.center] and (o.center,t) not in m.B,f'C5: center unavailable {o.id}@{t}')
                require((o.center,t) not in occupied,f'C5: overlap {o.center}@{t}')
                require(t in m.A.get(prefix4(o.location),set()),f'C6: installation unavailable {o.id}@{t}')
                occupied.add((o.center,t))
            if o.center in previous:
                a=previous[o.center];last=mp[a.id][-1];nxt=next((t for t in g if t>last),None)
                require(s>last if (a.id,o.id) in j.wait else s==nxt,f'C3: sequence {a.id}->{o.id}')
            previous[o.center]=o;active.update(p)
        for a,b in j.dependencies:require(mp[b][0]>mp[a][-1],f'C4: precedence {a}->{b}')
        require(min(active)<m.H0 or any(o.id in m.locked for o in j.ops),f'C9: new OT starts in extension {j.id}')
        first,last=min(active),max(active)
        for t in set().union(*(m.gs[k] for k in previous)):
            if first<=t<=last:require(t in active or t in j.gap_exceptions,f'C8: idle OT {j.id}@{t}')
    for o,p in m.locked.items():require(mp.get(o)==p,f'C9: locked pattern changed {o}')
    for a,b in m.incompat:require(not(set(mp.get(a,()))&set(mp.get(b,()))),f'C5: incompatible operations {a},{b}')
    counts=Counter((k,t//m.day) for k,t in occupied|m.B)
    for key in set(counts)|set(m.cap):require(5*counts[key]<=4*m.cap[key],f'C7: above 80% {key}')
    require(not m.conflicts,'Input calendar conflict')
    return errors
