"""Gera dois PDFs de demonstração a partir de eventos sintéticos criados aqui."""
import os, tempfile, shutil
from pathlib import Path

repo=Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix='astery-demo-') as tmp:
    os.environ['ASTERYX_DATA_DIR']=tmp
    import sys
    sys.path.insert(0,str(repo))
    import app as api
    from fastapi.testclient import TestClient
    client=TestClient(api.app)
    tenants=[('ORG-A','demo-a-key'),('ORG-B','demo-b-key')]
    records=[
      ('ORG-A','demo-syn-a1','lab-demo','Exposição simulada de serviço','exposure',88,'2026-11-08T10:00:00Z'),
      ('ORG-A','demo-syn-a2','lab-demo','Indicador sintético para revisão','indicator',54,'2026-11-12T12:30:00Z'),
      ('ORG-A','demo-syn-a3','lab-demo','Aviso ilustrativo de configuração','configuration',24,'2026-11-17T08:15:00Z'),
      ('ORG-B','demo-syn-b1','lab-demo','Evento sintético em avaliação','exposure',68,'2026-10-19T16:45:00Z'),
      ('ORG-B','demo-syn-b2','lab-demo','Sinal hipotético de risco baixo','indicator',20,'2026-10-27T09:20:00Z'),
    ]
    for org,eid,source,title,category,score,dt in records:
        key=next(k for o,k in tenants if o==org)
        client.post('/v1/events',headers={'X-Organization-ID':org,'Authorization':'Bearer '+key},json={'external_id':eid,'source':source,'title':title,'description':'Registro inteiramente inventado, criado apenas para ilustrar o formato do relatório; não descreve incidente real.','category':category,'identified_at':dt,'risk_score':score})
    outputs=[('ORG-A','demo-a-key','2026-11-01T00:00:00Z','2026-12-01T00:00:00Z','relatorio-demo-a.pdf'),('ORG-B','demo-b-key','2026-10-01T00:00:00Z','2026-11-01T00:00:00Z','relatorio-demo-b.pdf')]
    outdir=repo/'docs'/'report-examples';outdir.mkdir(parents=True,exist_ok=True)
    for org,key,start,end,name in outputs:
        headers={'X-Organization-ID':org,'Authorization':'Bearer '+key}
        created=client.post('/v1/reports',headers=headers,params={'start':start,'end':end})
        if created.status_code!=202: raise RuntimeError(created.text)
        job=client.get('/v1/jobs/'+created.json()['job_id'],headers=headers).json()
        if job['status']!='COMPLETED': raise RuntimeError(job)
        pdf=client.get(job['result']['download_url'],headers=headers)
        if pdf.status_code!=200 or not pdf.content.startswith(b'%PDF-'): raise RuntimeError('PDF inválido')
        (outdir/name).write_bytes(pdf.content)
        print(f"{outdir/name}: {job['result']['event_count']} eventos, {len(pdf.content)} bytes")
