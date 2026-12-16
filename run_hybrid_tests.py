"""Regression checks specific to the V7 neighborhood engine."""
import argparse,json
from pathlib import Path
from model import Op,OT
from scalable import Model
from hybrid import objective,solve_hybrid,catalog_and_seed
from validate_schedule import validate,mapping
X='KS02-SA-FSEC-FSECH7';Y='KS02-SA-FSEC-FSECH8';Z='KS02-SA-FSEC-FSECH9'
def bundle(j,*ps):return dict(ot=j.id,ops=j.ops,patterns=[tuple(p) for p in ps],finish=max(p[-1]+1 for p in ps))
def main(backend):
    passed=[]
    def check(name,condition):
        assert condition,name;passed.append(name);print('PASS',name,flush=True)
    g={d*24+t for d in range(3) for t in range(8,18)}
    a=OT('a',[Op('a1','A',X,6)],.8);b=OT('b',[Op('b1','A',Y,2)],.8);c=OT('c',[Op('c1','A',Y,8)],.8);d=OT('d',[Op('d1','A',Z,4)],1.);e=OT('e',[Op('e1','A',X,1)],1.)
    ots=[a,b,c,d,e];m=Model({'A':g},72,authorized={X:g,Y:g,Z:set(range(8,16))},slots_per_day=24)
    seed=[bundle(a,range(8,14)),bundle(b,range(32,34)),bundle(c,range(56,64))]
    assert not validate(m,ots,seed)
    catalog,_,_=catalog_and_seed(m,ots)
    r,plan,_=m.solve(ots,15,backend,incumbent=seed,free_ids={'a','d'},catalog=catalog)
    assert r.x is not None and not validate(m,ots,plan),(r.message,plan)
    p=mapping(plan);s=mapping(seed)
    check('Fixed scheduled OTs retain exact slots; fixed postponed OT remains absent',p['b1']==s['b1'] and p['c1']==s['c1'] and 'e1' not in p)
    check('Neighborhood inserts postponed OT by moving conflicting OT','d1' in p and p['a1'][0]>=24)
    check('Full objective improves and matches local solver objective',objective(m,ots,plan)[0]<objective(m,ots,seed)[0] and abs(objective(m,ots,plan)[0]-r.objective)<1e-5)
    check('All primary and auxiliary assignments completed',m.stats['hint_variables']==m.stats['variables'])
    # Multicenter union, unequal calendars, precedence, safety, frozen and stability.
    ga={8,9,10,11,12,13,14,15,16,17};gb={8,9,10,11,12,13,14,15,16,17}
    j=OT('parallel',[Op('p1','A',X,2),Op('p2','B',X+'-M1',2)],1.)
    k=OT('fixed',[Op('k1','B',X,2)],.8)
    m=Model({'A':ga,'B':gb},24,authorized={X:ga},slots_per_day=24,locked={'k1':(8,9)},required=['fixed'],prior={'k1':(8,9)},incompat=[('p1','k1')])
    seed=[bundle(k,(8,9))];ots=[j,k];cat,_,_=catalog_and_seed(m,ots)
    r,plan,_=m.solve(ots,15,backend,incumbent=seed,free_ids={'parallel'},catalog=cat)
    p=mapping(plan);assert r.x is not None and not validate(m,ots,plan)
    check('Multi-center OT inserted all-or-nothing; frozen and safety constraints preserved',p['k1']==(8,9) and p['p1']==p['p2'] and not set(p['p1'])&set(p['k1']))
    check('Exact union and stability objective agree with solver',abs(objective(m,ots,plan)[0]-r.objective)<1e-5)
    # Entire hybrid loop, including all original IDs and monotonic best objective.
    m=Model({'A':g},72,authorized={X:g,Y:g,Z:set(range(8,16))},slots_per_day=24)
    ots=[a,b,c,d,e];seed=[bundle(a,range(8,14)),bundle(b,range(32,34)),bundle(c,range(56,64))]
    r,plan,meta=solve_hybrid(m,ots,20,backend,neighborhood_size=5,iterations=3,local_seconds=3,initial=seed)
    scores=[meta['baseline_objective']]+[x['best_objective'] for x in meta['trace']]
    check('Hybrid loop never worsens incumbent and improves controlled example',all(b<=a+1e-9 for a,b in zip(scores,scores[1:])) and scores[-1]<scores[0])
    check('Final feasibility and honest non-global status',not validate(m,ots,plan) and r.message=='HYBRID_FEASIBLE' and r.mip_gap is None and not meta['global_optimality_proven'])
    # Unselected empty neighborhood is a valid complete hint with zero selections.
    m=Model({'A':ga},24,authorized={X:ga},slots_per_day=24);j=OT('j',[Op('j1','A',X,1)])
    r,plan,_=m.solve([j],15,backend,incumbent=[],free_ids={'j'})
    check('Empty incumbent has valid complete hint and can be improved',r.x is not None and len(plan)==1 and m.stats['hint_variables']==m.stats['variables'])
    out=Path(__file__).parent/'outputs';out.mkdir(exist_ok=True);(out/'hybrid_tests.json').write_text(json.dumps(dict(backend=backend,passed=len(passed),tests=passed),indent=2));print(f'{len(passed)}/{len(passed)} passed')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--backend',choices=['scipy','cp-sat'],default='cp-sat');main(p.parse_args().backend)
