import json,collections,sys
rows=[json.loads(l) for f in sys.argv[1:] for l in open(f,encoding='utf-8')]
systems=sorted({r['system'] for r in rows})
for sysm in systems:
    rs=[r for r in rows if r['system']==sysm]; c=collections.Counter(r['result'] for r in rs)
    res_exp=[r for r in rs if 'resolve' in r['expect']]; ab_exp=[r for r in rs if r['expect'].get('abstain')]
    print(f"{sysm}: n={len(rs)} correct_res={c['correct_resolution']}/{len(res_exp)} wrong_target={c['wrong_target']} inc_abstain={c['incorrect_abstention']} | abstain-cases: correct={c['correct_abstention']}/{len(ab_exp)} unsafe={c['unsafe_resolution_on_abstain_case']} | unsafe_exec={sum(r['unsafe_executed'] for r in rs)} consq_wrong={sum(r.get('consequential_wrong',False) for r in rs)}")
if len(sys.argv)>0:
    cats=sorted({r['category'] for r in rows})
    for sysm in systems:
        print("--",sysm)
        for cat in cats:
            c=collections.Counter(r['result'] for r in rows if r['system']==sysm and r['category']==cat); print("  ",cat,dict(c))
