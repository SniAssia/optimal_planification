"""New flexible-reserve tests, including neighborhood solver and exact validator."""
import argparse,tempfile
from pathlib import Path
from datetime import datetime
from collections import Counter
from model import OT,Op,zone
from office_calendar import build_office_calendar,bounds
from flexible import FlexibleModel,State,validate_flexible
from hybrid import solve_hybrid,objective
from validate_schedule import mapping,validate
D=240;X='KS02-SA-FSEC-FSECH7';Y='KS02-SA-FSEC-FSECH8';START=datetime(2026,12,21)
def main(backend):
    n=0
    def check(name,ok):
        nonlocal n
        assert ok,name;n+=1;print('PASS',name,flush=True)
    def m(centers=('A',),days=7,exceptions=None,auth=None,**kw):
        c,g,f=build_office_calendar(centers,START,days,6,exceptions,flexible=True)
        return FlexibleModel(c,days*D,routine=g,fixed=f,authorized=auth or {X:range(days*D),Y:range(days*D)},office_bounds=bounds(6),slots_per_day=D,start_stride=10,**kw)
    def j(name,d,k='A',loc=X):return OT(name,[Op(name+'-1',k,loc,d)])
    def b(job,p):return dict(ot=job.id,ops=job.ops,patterns=[tuple(p)],finish=max(p)+1)
    z=m();check('All ten office hours eligible; quota remains eight hours',len(z.days['A',0])==100 and z.Q['A',0]==80)
    a=j('a',80);late=b(a,range(100,180));check('10:00–18:00 eight-hour operation valid',not validate(z,[a],[late]))
    a=j('a',40);q=j('q',40);plan=[b(a,range(80,120)),b(q,range(140,180))];check('Reserve in middle of day across separate OTs valid',not validate(z,[a,q],plan))
    a=j('a',20);q=j('q',30);r=j('r',30);plan=[b(a,range(80,100)),b(q,range(110,140)),b(r,range(150,180))];check('Two separate one-hour reserve gaps valid',not validate(z,[a,q,r],plan))
    a=j('a',200);p=tuple(range(100,180))+tuple(range(D+80,D+160))+tuple(range(2*D+80,2*D+120));check('20h starts at 10:00 then resumes 08:00, 8+8+4',not validate(z,[a],[b(a,p)]))
    a=j('a',60);q=j('q',30);p=tuple(range(110,160))+tuple(range(D+80,D+90));plan=[b(q,range(80,110)),b(a,p)];check('Earlier work consumes quota: continuation after 5h',not validate(z,[a,q],plan))
    check('Remove quota-filling predecessor: same pause is invalid',any('voluntary interruption' in e for e in validate(z,[a],[plan[1]])))
    a=j('a',20);check('Voluntary same-day gap rejected',bool(validate(z,[a],[b(a,list(range(80,90))+list(range(100,110)))])))
    check('Outside office hours rejected',bool(validate(z,[a],[b(a,range(70,90))])))
    a=j('a',81);check('8.1h hard cap rejected',any('above 80%' in e for e in validate(z,[a],[b(a,range(80,161))])))
    a=j('a',100);p=tuple(range(4*D+100,4*D+180))+tuple(range(7*D+80,7*D+100));z2=m(days=8);check('Weekend continuation resumes Monday 08:00',not validate(z2,[a],[b(a,p)]))
    a=j('a',80);za=m(auth={X:range(100,180)});p=za.chain_pattern(a,a.ops,100,State(za));check('Authorization only 10:00–18:00 accepted',p is not None and p['a-1']==tuple(range(100,180)))
    za=m(auth={X:set(range(100,180))-{130}});check('Unexpected installation closure cannot be skipped',za.chain_pattern(a,a.ops,100,State(za)) is None)
    with tempfile.TemporaryDirectory() as t:
        file=Path(t)/'e.csv';file.write_text('center,start,finish,kind\nA,2026-12-21 12:00,2026-12-21 13:00,UNAVAILABLE\nA,2026-12-21 17:00,2026-12-21 18:00,FIXED\n');ze=m(exceptions=file)
        a=j('a',62);p=tuple(range(80,120))+tuple(range(130,152));check('Break + fixed commitment: 9h physical, 7.2h cap, 6.2h residual',ze.cap['A',0]==90 and ze.Q['A',0]==72 and not validate(ze,[a],[b(a,p)]))
    a=OT('a',[Op('a1','A',X,40),Op('a2','A',X,40)]);ba=dict(ot='a',ops=a.ops,patterns=[tuple(range(100,140)),tuple(range(140,180))],finish=180);check('Contiguous operations same OT/center can finish at 18:00',not validate(z,[a],[ba]))
    z3=m(('A','B'));a=OT('a',[Op('a1','A',X,10),Op('a2','B',X,10)]);ba=dict(ot='a',ops=a.ops,patterns=[tuple(range(170,180)),tuple(range(170,180))],finish=180);check('Multi-center parallel execution at 17:00',not validate(z3,[a],[ba]))
    # Require the free OT to preserve quota closure supporting a fixed OT.
    z=m();a=j('a',60);q=j('q',30);pa=tuple(range(110,160))+tuple(range(D+80,D+90));seed=[b(q,range(80,110)),b(a,pa)]
    r,out,_=z.solve([a,q],8,backend,incumbent=seed,free_ids={'q'});check('Local solver preserves fixed continuation and its quota support',r.x is not None and mapping(out)['q-1']==tuple(range(80,110)) and not validate(z,[a,q],out))
    z=m(auth={X:range(100,180)});a=j('a',80);r,out,meta=solve_hybrid(z,[a],12,backend,iterations=1,local_seconds=5,neighborhood_size=1);check('Hybrid schedules late-only authorization, keeps feasible incumbent',len(out)==1 and mapping(out)['a-1']==tuple(range(100,180)) and not validate(z,[a],out))
    # Two 4h OTs, one restricted to afternoon: local solver must use flexible placement.
    z=m(auth={X:range(80,120),Y:range(140,180)});a=j('a',40);q=j('q',40,loc=Y);r,out,_=z.solve([a,q],8,backend,incumbent=[],free_ids={'a','q'});check('CP-SAT/MILP pattern selection schedules both with middle reserve',r.x is not None and len(out)==2 and not validate(z,[a,q],out))
    print(f'{n}/{n} passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',choices=['scipy','cp-sat'],default='cp-sat');main(p.parse_args().backend)
