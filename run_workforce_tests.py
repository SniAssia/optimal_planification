"""V9 regression cases. Run with --backend scipy or cp-sat."""
import argparse,tempfile
from pathlib import Path
from datetime import datetime
from collections import Counter
from model import OT,Op
from workforce import WorkforceModel,State,validate_workforce
from workforce_calendar import build_calendar
from hybrid import solve_hybrid,objective
from validate_schedule import mapping
D=240;X='KS02-SA-FSEC-FSECH7';Y='KS02-SA-FSEC-FSECH8';Z='KS02-SA-FSEC-FSECH9';START=datetime(2026,12,21)
def main(backend):
    n=0
    def check(name,ok):
        nonlocal n
        assert ok,name;n+=1;print('PASS',name,flush=True)
    def m(headcounts=None,days=7,exceptions=None,auth=None,**kw):
        N,B,E=build_calendar(headcounts or {'A':6},START,days,6,exceptions)
        return WorkforceModel(N,days*D,authorized=auth or {e:range(days*D) for e in (X,Y,Z)},fixed=B,external_locations=E,office_bounds=(80,180),slots_per_day=D,start_stride=10,**kw)
    def j(name,d,r=3,k='A',loc=X):return OT(name,[Op(name+'-1',k,loc,d,r)])
    def b(job,*ps):return dict(ot=job.id,ops=job.ops,patterns=[tuple(p) for p in ps],finish=max(max(p) for p in ps)+1)
    def valid(z,jobs,plan):return not validate_workforce(z,jobs,plan)
    z=m();check('Six workers: 600 worker-slots physical, 480 authorized; full ten hours eligible',z.cap['A',0]==600 and z.Q['A',0]==480 and len(z.days['A',0])==100)
    a=j('a',40);q=j('q',40,loc=Y);plan=[b(a,range(80,120)),b(q,range(80,120))];check('Two different OTs can use 3+3 workers in parallel',valid(z,[a,q],plan))
    q=j('q',40,4,loc=Y);check('Headcount violation 3+4 > 6',not valid(z,[a,q],[plan[0],b(q,range(80,120))]))
    q=j('q',40,loc=X+'-CHILD');check('Same-center same-prefix concurrency forbidden despite spare staff',not valid(z,[a,q],[plan[0],b(q,range(80,120))]))
    a=j('a',100);q=j('q',60,loc=Y);plan=[b(a,range(80,180)),b(q,range(120,180))];check('10h team + 6h team: 48 person-hours, 80% cap',valid(z,[a,q],plan))
    q=j('q',61,loc=Y);check('Exceed 80% aggregate despite no simultaneous overload',not valid(z,[a,q],[plan[0],b(q,range(119,180))]))
    a=j('a',200);p=tuple(range(80,180))+tuple(range(D+80,D+180));check('Three-worker 20h operation completes in two full days',valid(z,[a],[b(a,p)]))
    a=j('a',200,6);p=tuple(range(100,180))+tuple(range(D+80,D+160))+tuple(range(2*D+80,2*D+120));check('All-worker 20h operation: 8+8+4 execution hours',valid(z,[a],[b(a,p)]))
    check('A full team cannot execute 10h on a 10h day',not valid(z,[j('u',100,6)],[b(j('u',100,6),range(80,180))]))
    a=j('a',20);check('Voluntary gap forbidden',not valid(z,[a],[b(a,list(range(80,90))+list(range(100,110)))]))
    a=j('a',20);check('Execution outside office hours rejected',not valid(z,[a],[b(a,range(70,90))]))
    a=OT('a',[Op('a1','A',X,20,3),Op('a2','A',Y,20,3)]);check('Same OT/center may not overlap even with spare workers',not valid(z,[a],[b(a,range(80,100),range(80,100))]));check('Same OT/center successors contiguous',valid(z,[a],[b(a,range(80,100),range(100,120))]));check('Same OT delayed successor rejected',not valid(z,[a],[b(a,range(80,100),range(110,130))]))
    z2=m({'A':6,'B':4});a=OT('a',[Op('a1','A',X,20,3),Op('a2','B',X,20,2)]);check('Different centers same prefix may run in parallel',valid(z2,[a],[b(a,range(80,100),range(80,100))]));check('Strict OT-wide idle gap forbidden',not valid(z2,[a],[b(a,range(80,100),range(110,130))]))
    a=j('a',90,3);q=j('q',70,3,loc=Y);pa=tuple(range(80,170));pq=tuple(range(80,150));check('Aggregate cap supports concurrent continuing teams',valid(z,[a,q],[b(a,pa),b(q,pq)]))
    # At 15:00, three worker-slots left in the daily quota; existing due team
    # may use them, but a new start cannot justify a due-team pause.
    small=WorkforceModel({('A',t):2 for t in range(10)}|{('A',t):2 for t in range(20,30)},40,authorized={e:range(40) for e in (X,Y,Z)},slots_per_day=20,start_stride=1)
    a=j('a',10,1);q=j('q',7,1,loc=Y)
    # Quota=16. At slot 8 earlier load 15, A is due and active, Q is due but paused.
    a=j('a',9,1);q=j('q',8,1,loc=Y);plan=[b(a,range(9)),b(q,list(range(1,8))+[20])]
    check('Due continuation may exhaust final slot quota, causing other due team to resume next day',valid(small,[a,q],plan))
    # At slot 8 prior load 15. A is a new start rather than a due team.
    a=j('a',1,1);q=j('q',10,1,loc=Y);r=j('r',6,1,loc=Z)
    plan=[b(a,[9]),b(q,list(range(9))+[20]),b(r,range(6))];check('New start cannot justify a due-team pause',not valid(small,[a,q,r],plan))
    z=m();a=j('a',80,6);late=b(a,range(100,180));check('Full team 10:00–18:00 valid: no default cutoff',valid(z,[a],[late]))
    a=j('a',100,3);za=m(auth={X:set(range(80,180))-{140}});za.jobs={a.id:a};check('Unannounced installation closure cannot be skipped',za.chain_pattern(a,a.ops,80,State(za)) is None)
    with tempfile.TemporaryDirectory() as tmp:
        f=Path(tmp)/'e.csv';f.write_text('center,start,finish,kind,workers,installation_prefix\nA,2026-12-21 08:00,2026-12-21 10:00,UNAVAILABLE,2,\nA,2026-12-21 12:00,2026-12-21 13:00,FIXED,2,'+X+'\n')
        ze=m(exceptions=f);check('Partial absence reduces daily person-hour capacity, fixed work counts',ze.cap['A',0]==560 and ze.fixed['A',0]==20 and ze.Q['A',0]==448)
        a=j('a',10,3);check('Known fixed commitment at same prefix conflicts',not valid(ze,[a],[b(a,range(120,130))]))
    z=m(auth={X:range(80,120),Y:range(80,120)});a=j('a',40);q=j('q',40,loc=Y)
    r,plan,_=z.solve([a,q],8,backend,incumbent=[],free_ids={'a','q'});check('Local optimizer selects both concurrent OTs, validates weighted loads',r.x is not None and len(plan)==2 and valid(z,[a,q],plan));check('Objective uses person-hour load',abs(objective(z,[a,q],plan)[1]['useful']+20*.4/5)<1e-9)
    z=m({'A':1});a=j('a',60,1);q=j('q',30,1,loc=Y);pa=tuple(range(110,160))+tuple(range(D+80,D+90));seed=[b(q,range(80,110)),b(a,pa)];check('Baseline with quota-supported pause valid',valid(z,[a,q],seed));r,plan,_=z.solve([a,q],8,backend,incumbent=seed,free_ids={'q'});check('Local solver preserves fixed OT quota support',r.x is not None and valid(z,[a,q],plan) and mapping(plan)['q-1']==tuple(range(80,110)))
    z=m(auth={X:range(100,180)});a=j('a',80,6);r,plan,meta=solve_hybrid(z,[a],12,backend,iterations=1,local_seconds=5,neighborhood_size=1);check('Hybrid supports late-only availability',len(plan)==1 and mapping(plan)['a-1']==tuple(range(100,180)) and valid(z,[a],plan))
    print(f'{n}/{n} passed',flush=True)
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',choices=['scipy','cp-sat'],default='cp-sat');main(p.parse_args().backend)
