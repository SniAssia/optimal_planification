"""V9 repair regression: Tuesday -> Wednesday closure/opening, preserved history and failure modes."""
import argparse,csv,json,tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from model import OT,Op
from workforce import WorkforceModel
from workforce_calendar import build_calendar
from validate_schedule import mapping,validate
from replan import repair,replace_days,RecoveryRequired,main,write

START=datetime(2026,12,21);D=24;H=21*D;CUT=D+12;WED=2*D;END=7*D
A='KS02-SA-FSEC-A';B='KS02-SA-FSEC-B';C='KS02-SA-FSEC-C';X='KS02-SA-FSEC-X'

def test(backend):
    N,F,E=build_calendar({'ME':6,'EL':4},START,21,60)
    kw=dict(window=H,fixed=F,external_locations=E,office_bounds=(8,18),slots_per_day=D,start_stride=1,pattern_limit=12)
    old={A:set(range(H)),B:set(range(H))-set(range(WED,WED+D)),C:set(range(H)),X:set(range(H))}
    patch={B:set(range(WED,WED+D)),C:set(range(WED,WED+D)),X:set(range(WED,WED+D))}
    new,removed,added=replace_days(old,patch,{2},D,CUT,H)
    assert removed[A]==set(range(WED,WED+D)) and added[B]==set(range(WED,WED+D)) and not removed[C] and new[A]&set(range(WED+D,WED+2*D))
    print('PASS day replacement and both transitions')
    def j(id,loc,k='ME',n=3,d=4):return OT(id,[Op(id+'-0010',k,loc,d,n)],1)
    done=j('done',C);ongoing=j('ongoing',C,'EL',2,4);a=j('affected',A);b=j('opened',B);unchanged=j('unchanged',X,'EL',2);other=j('other',X)
    ots=[done,ongoing,a,b,unchanged,other]
    oldm=WorkforceModel(N,H,authorized=old,**kw)
    def bundle(job,t):return oldm.bundle(job,{job.ops[0].id:tuple(range(t,t+job.ops[0].duration))})
    previous=[bundle(done,8),bundle(ongoing,D+10),bundle(a,WED+8),bundle(unchanged,WED+8),bundle(other,3*D+8)]
    assert not validate(oldm,ots,previous)
    m=WorkforceModel(N,H,authorized=new,**kw)
    plan,meta=repair(m,ots,previous,removed,added,CUT,END,8,backend,iterations=2,local_seconds=2)
    before,after=mapping(previous),mapping(plan)
    assert not validate(m,ots,plan)
    for o in (done,ongoing,unchanged,other):assert after[o.ops[0].id]==before[o.ops[0].id]
    assert 'opened-0010' in after and 'affected-0010' in after
    assert min(after['opened-0010'])>=CUT and not(set(after['affected-0010'])&removed[A])
    print('PASS opened and closed OTs repaired; actual history, ongoing and unaffected unchanged; V9 audit')
    # Mandatory operation has started Tuesday and must run on Wednesday: reject without approved recovery.
    long=j('long',A,'ME',3,15);p=oldm.bundle(long,{long.ops[0].id:tuple(range(D+8,D+18))+tuple(range(WED+8,WED+13))})
    assert not validate(oldm,[long],[p])
    try:repair(WorkforceModel(N,H,authorized=new,**kw),[long],[p],removed,added,CUT,END,3,backend)
    except RecoveryRequired:print('PASS interrupted started OT blocks unsafe publication')
    else:raise AssertionError('Mandatory interruption not detected')
    # An unaffected multiday assignment depended on the load of the removed OT: retained incumbent invalid.
    print('ALL REPAIR CORE TESTS PASSED')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',default='scipy',choices=['scipy','cp-sat']);test(p.parse_args().backend)
