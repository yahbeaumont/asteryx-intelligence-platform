import io
import shutil
import app as api
from fastapi.testclient import TestClient
import pytest

client=TestClient(api.app)
A={'X-Organization-ID':'ORG-A','Authorization':'Bearer demo-a-key'}
B={'X-Organization-ID':'ORG-B','Authorization':'Bearer demo-b-key'}

def setup_function():
    import tempfile
    from pathlib import Path
    d=Path(tempfile.mkdtemp()); api.DB=d/'test.sqlite3'; api.DATA=d; api.UPLOADS=d/'evidence'; api.REPORTS=d/'reports'; api.UPLOADS.mkdir(); api.REPORTS.mkdir(); api.init_db()

def payload(ext='case-1', score=85):
    return {'external_id':ext,'source':'unit-test','title':'Exposição simulada','description':'Registro fictício para teste.','category':'exposure','identified_at':'2026-11-10T10:30:00Z','risk_score':score,'processing_status':'pending'}

def test_health():
    assert client.get('/health').status_code==200

def test_ingest_classifies_and_deduplicates():
    a=client.post('/v1/events',headers=A,json=payload()); b=client.post('/v1/events',headers=A,json=payload())
    assert a.status_code==201 and a.json()['criticality']=='CRITICAL'
    assert b.json()['duplicate'] is True and b.json()['id']==a.json()['id']

def test_missing_score_is_sent_to_review():
    r=client.post('/v1/events',headers=A,json=payload('unscored',None))
    assert r.json()['criticality']=='REVIEW' and r.json()['status']=='REVIEW_REQUIRED'

def test_tenant_cannot_read_other_tenant_event():
    r=client.post('/v1/events',headers=A,json=payload()); eid=r.json()['id']
    assert client.get('/v1/events/'+eid,headers=B).status_code==404
    assert client.get('/v1/stats',headers=B).json()['total']==0

def test_invalid_credentials_rejected():
    assert client.get('/v1/events',headers={'X-Organization-ID':'ORG-A','Authorization':'Bearer wrong'}).status_code==401

def test_text_upload_hash_dedupe_and_job():
    f=('note.txt',b'Example evidence text','text/plain')
    r=client.post('/v1/evidence',headers=A,files={'file':f}); assert r.status_code==202
    assert client.get('/v1/jobs/'+r.json()['job_id'],headers=A).json()['status']=='COMPLETED'
    assert client.get('/v1/evidence/'+r.json()['evidence_id'],headers=A).json()['extracted_text']=='Example evidence text'
    dup=client.post('/v1/evidence',headers=A,files={'file':f}); assert dup.json()['duplicate'] is True

def test_invalid_file_is_rejected():
    r=client.post('/v1/evidence',headers=A,files={'file':('bad.jpg',b'not a jpeg','image/jpeg')})
    assert r.status_code==422

def test_report_dynamic_empty_and_downloadable():
    client.post('/v1/events',headers=A,json=payload('report-row',60))
    r=client.post('/v1/reports',headers=A,params={'start':'2026-11-01T00:00:00Z','end':'2026-12-01T00:00:00Z'})
    job=client.get('/v1/jobs/'+r.json()['job_id'],headers=A).json()
    assert job['status']=='COMPLETED' and job['result']['event_count']==1
    stats=client.get('/v1/stats',headers=A,params={'start':'2026-11-01T00:00:00Z','end':'2026-12-01T00:00:00Z'}).json()
    assert stats['total']==job['result']['event_count'] and stats['by_criticality']==job['result']['criticality']
    report=job['result']['report_id']; dl=client.get('/v1/reports/'+report+'/download',headers=A)
    assert dl.status_code==200 and dl.content.startswith(b'%PDF-')
    empty=client.post('/v1/reports',headers=B,params={'start':'2026-12-01T00:00:00Z','end':'2027-01-01T00:00:00Z'})
    ejob=client.get('/v1/jobs/'+empty.json()['job_id'],headers=B).json()
    assert ejob['status']=='COMPLETED' and ejob['result']['event_count']==0

def test_enrichment_is_structured_and_marked_simulated():
    e=client.post('/v1/events',headers=A,json=payload('enrich-1')).json()
    response=client.post(f"/v1/events/{e['id']}/enrich",headers=A)
    result=client.get('/v1/jobs/'+response.json()['job_id'],headers=A).json()['result']
    assert result['provenance'].startswith('simulated_provider')
    assert 'summary' in result and 'recommendations' in result
    assert client.get('/v1/events/'+e['id'],headers=A).json()['status']=='COMPLETED'
    again=client.post(f"/v1/events/{e['id']}/enrich",headers=A).json()
    assert again['already_enriched'] is True

def test_active_enrichment_job_is_reused():
    e=client.post('/v1/events',headers=A,json=payload('active-job')).json()
    event=client.get('/v1/events/'+e['id'],headers=A).json()
    pending=api.create_job('ORG-A','enrichment',event)
    again=client.post(f"/v1/events/{e['id']}/enrich",headers=A).json()
    assert again['job_id']==pending and again['duplicate'] is True

def test_failed_job_can_be_retried(monkeypatch):
    original=api.extract_file_with_quality
    monkeypatch.setattr(api,'extract_file_with_quality',lambda *_: (_ for _ in ()).throw(RuntimeError('simulated provider failure')))
    upload=client.post('/v1/evidence',headers=A,files={'file':('retry.txt',b'retry content','text/plain')}).json()
    failed=client.get('/v1/jobs/'+upload['job_id'],headers=A).json()
    assert failed['status']=='FAILED' and failed['attempts']==1
    monkeypatch.setattr(api,'extract_file_with_quality',original)
    retried=client.post('/v1/jobs/'+upload['job_id']+'/retry',headers=A)
    assert retried.status_code==202
    final=client.get('/v1/jobs/'+upload['job_id'],headers=A).json()
    assert final['status']=='COMPLETED' and final['attempts']==2

def test_real_ocr_returns_confidence_when_tesseract_is_available():
    if not shutil.which('tesseract'): pytest.skip('Tesseract não instalado neste ambiente de teste')
    from PIL import Image, ImageDraw, ImageFont
    image=Image.new('RGB',(1400,280),'white'); draw=ImageDraw.Draw(image)
    try: font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',54)
    except OSError: font=ImageFont.load_default()
    draw.text((45,75),'ASTERYX OCR TESTE 123',fill='black',font=font)
    buf=io.BytesIO(); image.save(buf,format='PNG')
    upload=client.post('/v1/evidence',headers=A,files={'file':('ocr.png',buf.getvalue(),'image/png')}).json()
    job=client.get('/v1/jobs/'+upload['job_id'],headers=A).json()
    assert job['status']=='COMPLETED' and job['result']['method']=='tesseract-image'
    assert 'ASTERYX' in job['result']['text'].upper()
    assert job['result']['ocr_confidence_pct'] is not None

def test_blank_valid_image_is_not_reported_as_success():
    if not shutil.which('tesseract'): pytest.skip('Tesseract não instalado neste ambiente de teste')
    from PIL import Image
    image=Image.new('RGB',(500,300),'white'); buf=io.BytesIO(); image.save(buf,format='PNG')
    upload=client.post('/v1/evidence',headers=A,files={'file':('blank.png',buf.getvalue(),'image/png')}).json()
    job=client.get('/v1/jobs/'+upload['job_id'],headers=A).json()
    assert job['status']=='FAILED'
