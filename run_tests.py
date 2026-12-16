"""Controlled V6 regression tests; run with --backend scipy or cp-sat."""
import argparse,json
from pathlib import Path
from collections import Counter
from scalable import Model
from model import Op,OT,prefix4,zone
from validate_schedule import validate,mapping

X='KS02-SA-FSEC-FSECH7';Y='KS02-SA-FSEC-FSECH8'
def cal(days,a=8,b=18,day=24):return {day*d+t for d in range(days) for t in range(a,b)}
def op(i,k='A',e=X,d=1):return Op(i,k,e,d)
def ot(i,*ops,**kw):return OT(i,list(ops),**kw)
def model(g,H,**kw):
    kw.setdefault('authorized',{X:set(range(H)),Y:set(range(H))});kw.setdefault('slots_per_day',24)
    return Model(g,H,**kw)
def main(backend='scipy'):
    results=[]
    def test(name,m,ots,expect=lambda p,b:True,inf=False):
        r,b,n=m.solve(ots,15,backend)
        if inf:assert r.status==2,(name,r.message)
        else:
            assert r.status==0,(name,r.message)
            errors=validate(m,ots,b);assert not errors,errors[:10]
            assert expect(mapping(b),b),(name,mapping(b))
        results.append(dict(test=name,result='PASS',status=str(r.message),patterns=n));print('PASS',name,flush=True)
    g=cal(5); H=120
    test('C2/C7: 20h = 8+8+4, no 100% day',model({'A':g},H,required=['j'],locked={'a':tuple(range(8,16))+tuple(range(32,40))+tuple(range(56,60))}),[ot('j',op('a',d=20))],lambda p,b:list(Counter(t//24 for t in p['a']).values())==[8,8,4])
    # Minute-level exact fractional caps.
    gm=cal(5,480,960,1440); mm=Model({'A':gm},7200,authorized={X:set(range(7200))},required=['j'],start_stride=60)
    test('C2/C7: 30h at 8h/day uses 384+384+384+384+264 minutes',mm,[ot('j',op('a',d=1800))],lambda p,b:list(Counter(t//1440 for t in p['a']).values())==[384,384,384,384,264])
    test('C1: impossible child postpones complete OT',model({'A':g},H,authorized={X:g,Y:set()}),[ot('j',op('a'),op('b',e=Y))],lambda p,b:not p)
    test('C3: same-center sequential and contiguous across cutoff',model({'A':g},H,required=['j'],locked={'a':tuple(range(8,16))}),[ot('j',op('a',d=8),op('b',d=2))],lambda p,b:p['b'][0]==32)
    test('C4/C10: compatible parallel work on same prefix',model({'A':set(range(8,13)),'B':set(range(8,13))},24,required=['j','k']),[ot('j',op('a',e=X+'-M01',d=2)),ot('k',op('b',k='B',e=X+'-M02',d=2))],lambda p,b:p['a']==p['b'])
    test('C5: no resource overlap',model({'A':set(range(8,18))},24,required=['j','k']),[ot('j',op('a',d=4)),ot('k',op('b',d=4))],lambda p,b:not set(p['a'])&set(p['b']))
    test('C6: closure cannot be skipped within operation',model({'A':set(range(8,18))},24,authorized={X:{8,10,11}},required=['j']),[ot('j',op('a',e=X+'-M01',d=2))],lambda p,b:p['a']==(10,11))
    test('C6: exact four-part prefix, not string startswith',model({'A':g},H,authorized={X:g}),[ot('j',op('a',e=X+'0-M01'))],lambda p,b:not p)
    try:prefix4('KS02-SA-FSEC');raise AssertionError('Short prefix accepted')
    except ValueError:results.append(dict(test='C6: short prefix rejected',result='PASS'));print('PASS C6: short prefix rejected')
    test('C7: fixed commitments reduce routine hours',model({'A':set(range(8,18))},24,fixed=[('A',16),('A',17)],required=['j']),[ot('j',op('a',d=6))],lambda p,b:len(p['a'])==6)
    test('C7: 9h mandatory on 10h day infeasible',model({'A':set(range(8,18))},24,required=['j']),[ot('j',op('a',d=9))],inf=True)
    test('C7: fixed commitments alone exceed cap',model({'A':set(range(8,18))},24,fixed=[('A',t) for t in range(8,17)]),[],inf=True)
    assert [zone(l,10) for l in [2,3,5,6,8,9]]==['UNDER','GREEN','GREEN','ORANGE','ORANGE','FORBIDDEN'];results.append(dict(test='C7: workload color boundaries',result='PASS'));print('PASS C7: workload color boundaries')
    test('Objective: prefer green over avoidable orange',model({'A':cal(3)},72,required=['j','k','l']),[ot('j',op('a',d=4)),ot('k',op('b',d=4)),ot('l',op('c',d=4))],lambda p,b:len(Counter(t//24 for v in p.values() for t in v))==3 and all(3<=n<=5 for n in Counter(t//24 for v in p.values() for t in v).values()))
    test('C8: gap between operations rejected',model({'A':g,'B':g},H,authorized={X:{8},Y:{11}},required=['j']),[ot('j',op('a'),op('b',k='B',e=Y))],inf=True)
    test('C9: completion in look-ahead',model({'A':g},H,window=24,required=['j']),[ot('j',op('a',d=20))],lambda p,b:p['a'][0]<24 and p['a'][-1]>=48)
    lock=tuple(range(8,16))+tuple(range(32,36))
    test('C9: frozen start and full continuation protected',model({'A':g},H,frozen=24,locked={'a':lock}),[ot('j',op('a',d=12)),ot('k',op('b',d=2))],lambda p,b:p['a']==lock and ('b' not in p or p['b'][0]>=24))
    test('C9: mandatory continuation conflict',model({'A':g},H,authorized={X:g-{32}},locked={'a':lock}),[ot('j',op('a',d=12))],inf=True)
    test('C9: unrelated OT cannot start in extension',model({'A':{32,33,34,35,36}},48,window=24),[ot('j',op('a',d=2))],lambda p,b:not p)
    # Generate a real initial plan, then re-solve with an availability update.
    orders=[ot('j',op('a',d=2)),ot('k',op('b',k='B',e=Y,d=2))]; initial=model({'A':g,'B':g},H,required=['j','k']);r,b,_=initial.solve(orders,15,backend);assert r.status==0
    old=mapping(b); new=model({'A':g,'B':g},H,authorized={X:g-set(old['a']),Y:g},locked={'b':old['b']},prior=old,required=['j','k'],exceptional=True)
    test('Reschedule after closure, preserve unaffected commitment',new,orders,lambda p,b:p['b']==old['b'] and not(set(p['a'])&set(old['a'])))
    test('C4: technical precedence',model({'A':g,'B':g},H,required=['j']),[ot('j',op('a'),op('b',k='B'),dependencies=(('a','b'),))],lambda p,b:p['b'][0]>p['a'][-1])
    test('C5: safety incompatibility',model({'A':g,'B':g},H,required=['j','k'],incompat=[('a','b')]),[ot('j',op('a')),ot('k',op('b',k='B'))],lambda p,b:p['a']!=p['b'])
    test('Priority: higher FIFO score breaks otherwise equal competition',model({'A':set(range(8,13))},24),[ot('j',op('a',d=4),priority=1),ot('k',op('b',d=4),priority=.8)],lambda p,b:set(p)=={'a'})
    # Negative control: corrupt a valid schedule and confirm independent validator catches it.
    m=model({'A':set(range(8,18))},24);j=ot('j',op('a',d=9));bad=[dict(ot='j',ops=j.ops,patterns=[tuple(range(8,17))])];assert any('C7' in e for e in validate(m,[j],bad));results.append(dict(test='Validator: deliberately invalid 90% schedule rejected',result='PASS'));print('PASS Validator: deliberately invalid 90% schedule rejected')
    out=Path(__file__).parent/'outputs';out.mkdir(exist_ok=True);(out/'test_results.json').write_text(json.dumps({'backend':backend,'passed':len(results),'tests':results},indent=2));print(f'{len(results)}/{len(results)} passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',choices=['scipy','cp-sat'],default='scipy');main(p.parse_args().backend)
