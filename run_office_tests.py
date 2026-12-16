"""Regression tests for the fixed V7 office-hours policy and its solver integration."""
import argparse,tempfile
from pathlib import Path
from datetime import datetime
from collections import Counter
from office_calendar import build_office_calendar,bounds
from model import Op,OT,zone
from scalable import Model
from hybrid import solve_hybrid
from validate_schedule import validate,mapping

X='KS02-SA-FSEC-FSECH7'; start=datetime(2026,12,21); D=240

def main(backend):
    n=0
    def check(name,ok):
        nonlocal n
        assert ok,name;n+=1;print('PASS',name,flush=True)
    def model(c,g,f,**kw):
        return Model(c,7*D,authorized={X:set(range(7*D))},routine=g,fixed=f,slots_per_day=D,office_bounds=bounds(6),**kw)
    c,g,f=build_office_calendar(['A','B'],start,7,6)
    check('10h physical and 8h routine on every Monday–Friday', all(c[k]=={d*D+t for d in range(5) for t in range(80,180)} and g[k]=={d*D+t for d in range(5) for t in range(80,160)} for k in c))
    check('Weekend closure and 3–5h green band',all(t//D<5 for t in g['A']) and [zone(x,100) for x in (29,30,50,51,80,81)]==['UNDER','GREEN','GREEN','ORANGE','ORANGE','FORBIDDEN'])
    j=OT('j',[Op('j1','A',X,200)]);m=model(c,g,f,required=['j'],locked={'j1':tuple(range(80,160))+tuple(range(D+80,D+160))+tuple(range(2*D+80,2*D+120))},start_stride=10)
    r,plan,_=m.solve([j],10,backend);mp=mapping(plan)
    check('20h operation: 8+8+4, first start 08:00, no work after 16:00',r.x is not None and list(Counter(t//D for t in mp['j1']).values())==[80,80,40] and mp['j1'][0]%D==80 and not validate(m,[j],plan))
    j=OT('j',[Op('j1','A',X,100)],release=4*D+80)
    c2,g2,f2=build_office_calendar(['A'],start,8,6)
    m=Model(c2,8*D,authorized={X:set(range(8*D))},routine=g2,fixed=f2,slots_per_day=D,office_bounds=bounds(6),required=['j'],locked={'j1':tuple(range(4*D+80,4*D+160))+tuple(range(7*D+80,7*D+100))},start_stride=10)
    r,plan,_=m.solve([j],10,backend);p=mapping(plan)['j1']
    check('Friday continuation resumes Monday at 08:00',r.x is not None and p[79]==4*D+159 and p[80]==7*D+80 and not validate(m,[j],plan))
    with tempfile.TemporaryDirectory() as tmp:
        file=Path(tmp)/'exceptions.csv'
        def setup(lines):
            file.write_text('center,start,finish,kind\n'+lines);return build_office_calendar(['A'],start,7,6,file)
        c,g,f=setup('A,2026-12-21 12:00,2026-12-21 13:00,UNAVAILABLE\nA,2026-12-21 17:00,2026-12-21 18:00,FIXED\n')
        m=model(c,g,f);check('Declared break reduces physical capacity to 9h; fixed 1h leaves 6.2h routine',m.cap['A',0]==90 and m.Q['A',0]==72 and len([t for t in g['A'] if t<D])==62 and not set(range(120,130))&g['A'] and len(f)==10)
        j=OT('j',[Op('j1','A',X,62)]);m=model(c,g,f,required=['j'],locked={'j1':tuple(sorted(t for t in g['A'] if t<D))})
        r,plan,_=m.solve([j],10,backend);check('Scheduled break may be crossed; total load stays 80%',r.x is not None and not validate(m,[j],plan))
        for name,lines in [('Out-of-office fixed commitment rejected','A,2026-12-21 07:00,2026-12-21 08:00,FIXED\n'),('Fixed commitments above cap rejected','A,2026-12-21 08:00,2026-12-21 17:00,FIXED\n')]:
            try:setup(lines)
            except ValueError:check(name,True)
            else:check(name,False)
    c,g,f=build_office_calendar(['A','B'],start,7,6);m=model(c,g,f,start_stride=10)
    j=OT('j',[Op('j1','A',X,10),Op('j2','B',X,10)]);r,plan,meta=solve_hybrid(m,[j],10,backend,iterations=1,local_seconds=4,neighborhood_size=1)
    p=mapping(plan);check('Hybrid inserts multicenter OT under office calendar',p.get('j1')==p.get('j2') and 'j1' in p and not validate(m,[j],plan))
    bad=[dict(ot='j',ops=j.ops,patterns=[tuple(range(70,80)),tuple(range(70,80))],finish=80)]
    check('Independent validator rejects before-08:00 execution',any('Office: operation' in s for s in validate(m,[j],bad)))
    print(f'{n}/{n} passed')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',choices=['scipy','cp-sat'],default='cp-sat');main(p.parse_args().backend)
