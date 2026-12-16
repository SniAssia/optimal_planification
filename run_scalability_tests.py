"""Additional V6 tests for the non-enumerative formulation."""
import argparse,json
from pathlib import Path
from collections import Counter
from model import Model as Reference, Op, OT
from scalable import Model
from validate_schedule import validate,mapping
X='KS02-SA-FSEC-FSECH7';Y='KS02-SA-FSEC-FSECH8'

def main(backend):
    tests=[]
    def check(name,physical,H,ots,expect,**kw):
        m=Model(physical,H,authorized={X:set(range(H)),Y:set(range(H))},slots_per_day=24,**kw)
        r,b,_=m.solve(ots,30,backend)
        assert r.status==0,(name,r.message)
        assert not validate(m,ots,b);assert expect(mapping(b),m,b),name
        tests.append(name);print('PASS',name,flush=True)
    # 12 operations with many possible independent starts: old Cartesian product is unnecessary.
    g={d*24+t for d in range(5) for t in range(8,18)}
    j=OT('chain',[Op(f'a{i}','A',X,1) for i in range(12)])
    check('12-operation OT compressed into one exact contiguous chain',{'A':g},120,[j],lambda p,m,b:len(p)==12 and m.stats['chains']==1 and m.stats['candidate_chain_starts']<50,required=['chain'])
    # The first independent start is on-grid; a mandatory successor may be off-grid.
    j=OT('offgrid',[Op('a','A',X,3),Op('b','A',X,2)])
    check('Off-grid successor preserved under coarse independent start grid',{'A':set(range(8,18))},24,[j],lambda p,m,b:p['b'][0]==p['a'][-1]+1 and (p['b'][0]-8)%2==1,required=['offgrid'],start_stride=2)
    j=OT('parallel',[Op('a','A',X,2),Op('b','B',X+'-CHILD',2)])
    check('Same OT, different centers, shared installation prefix',{'A':set(range(8,18)),'B':set(range(8,18))},24,[j],lambda p,m,b:p['a']==p['b'],required=['parallel'])
    # C8 must see gaps in the UNION of calendars, even if one center is closed.
    j=OT('mismatch',[Op('a','A',X,2),Op('b','B',Y,1)])
    m=Model({'A':{8,9,10,11,12},'B':{14,15,16,17,18}},24,authorized={X:{8,9},Y:{16}},slots_per_day=24,required=['mismatch'])
    r,b,_=m.solve([j],15,backend);assert r.status==2,(r.message,b);tests.append('C8 unequal calendars: idle routine gap rejected');print('PASS',tests[-1])
    # Exact full-grid cross-check of chosen objective against exhaustive small reference.
    for idx in range(3):
        physical={'A':set(range(8,14)),'B':set(range(8+idx,14+idx))};auth={X:set(range(24)),Y:set(range(24))}
        ots=[OT('j',[Op('a','A',X,1),Op('b','B',X,1)],.9),OT('k',[Op('c','A',Y,2)],.8),OT('l',[Op('d','B',X,2)],.7)]
        ref=Reference(physical,24,authorized=auth,slots_per_day=24);new=Model(physical,24,authorized=auth,slots_per_day=24)
        r0,b0,_=ref.solve(ots,30,backend);r1,b1,_=new.solve(ots,30,backend)
        assert r0.status==r1.status==0 and not validate(new,ots,b1)
        # Independent evaluation, without relying on solver-specific rounding.
        def score(m,bb):
            occ=set();loads=Counter(m.fixed);span=0;priority=0;total=sum(o.duration for j in ots for o in j.ops);w=m.w;J={j.id:j for j in ots}
            for z in bb:
                j=J[z['ot']];active=set();omega=set().union(*(m.gs[o.center] for o in j.ops))
                for o,p in zip(z['ops'],z['patterns']):
                    occ.update((o.installation,t) for t in p);loads.update((o.center,t//m.day) for t in p);active.update(p)
                span+=sum(min(active)<=t<=max(active) for t in omega);priority+=j.priority*(m.H-max(active))/(m.H+1)
            rates=[loads[k]/c for k,c in m.cap.items()];M=len(rates)
            return (-w['useful']*sum(min(r,.5) for r in rates)+w['under']*sum(max(0,.3-r) for r in rates)+w['orange']*sum(max(0,r-.5) for r in rates))/M-w['priority']*priority/len(ots)+w['occupation']*len(occ)/total+w['span']*span/total
        assert abs(score(ref,b0)-score(new,b1))<1e-6,(idx,score(ref,b0),score(new,b1))
        tests.append(f'Full-grid exhaustive reference objective agrees, scenario {idx+1}');print('PASS',tests[-1])
    out=Path(__file__).parent/'outputs';out.mkdir(exist_ok=True);(out/'scalability_tests.json').write_text(json.dumps({'backend':backend,'passed':len(tests),'tests':tests},indent=2));print(f'{len(tests)}/{len(tests)} passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',choices=['cp-sat','scipy'],default='cp-sat');main(p.parse_args().backend)
