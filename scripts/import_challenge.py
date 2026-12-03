"""Importa o dataset da avaliação que o candidato já possui localmente.
Não copie o ZIP nem os seus registros para este repositório público.
Uso: API_BASE=http://localhost:8000 python scripts/import_challenge.py /caminho/dataset/ocorrencias.json
"""
import json, os, sys, urllib.request, urllib.error

if len(sys.argv)!=2:
    raise SystemExit('Uso: python scripts/import_challenge.py /caminho/ocorrencias.json')
base=os.getenv('API_BASE','http://localhost:8000').rstrip('/')
keys={'ORG-A':'demo-a-key','ORG-B':'demo-b-key','ORG-C':'demo-c-key'}
items=json.loads(open(sys.argv[1],encoding='utf-8').read())
counts={'imported':0,'duplicates':0,'errors':0}
for item in items:
    org=item['organization_id']; key=keys.get(org)
    if not key:
        print(f"Ignorado: organização não reconhecida ({org})"); counts['errors']+=1; continue
    body={k:item.get(k) for k in ('external_id','source','title','description','category','identified_at','risk_score','processing_status','evidence_ref')}
    req=urllib.request.Request(base+'/v1/events',data=json.dumps(body).encode(),headers={'Content-Type':'application/json','X-Organization-ID':org,'Authorization':'Bearer '+key},method='POST')
    try:
        with urllib.request.urlopen(req) as resp: result=json.load(resp)
        counts['duplicates' if result.get('duplicate') else 'imported']+=1
    except urllib.error.HTTPError as e:
        print(f"Falha em {org}/{item.get('source')}/{item.get('external_id')}: HTTP {e.code}"); counts['errors']+=1
print(json.dumps(counts,indent=2))
