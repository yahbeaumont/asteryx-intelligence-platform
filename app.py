from __future__ import annotations
import hashlib, json, os, re, sqlite3, uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from fastapi import FastAPI, Depends, Header, HTTPException, UploadFile, File, BackgroundTasks, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).parent
DATA = Path(os.getenv('ASTERYX_DATA_DIR', ROOT / 'data'))
UPLOADS = DATA / 'evidence'
REPORTS = DATA / 'reports'
DB = DATA / 'asteryx.sqlite3'
MAX_UPLOAD = int(os.getenv('MAX_UPLOAD_BYTES', '12000000'))
MAX_JOB_ATTEMPTS = int(os.getenv('MAX_JOB_ATTEMPTS', '3'))
ALLOWED = {'application/pdf': {'.pdf'}, 'image/png': {'.png'}, 'image/jpeg': {'.jpg','.jpeg'}, 'text/plain': {'.txt'}}
DATA.mkdir(exist_ok=True); UPLOADS.mkdir(exist_ok=True); REPORTS.mkdir(exist_ok=True)

app = FastAPI(title='Asteryx Intelligence API', version='1.0.0', description='Backend demonstrativo para ingestão e processamento rastreável de inteligência cibernética.')

def now(): return datetime.now(timezone.utc).isoformat()
@contextmanager
def connect():
    c=sqlite3.connect(DB, timeout=15); c.row_factory=sqlite3.Row; c.execute('PRAGMA foreign_keys=ON')
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally: c.close()

def init_db():
    with connect() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, source TEXT NOT NULL, external_id TEXT NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL, category TEXT NOT NULL, identified_at TEXT NOT NULL, risk_score INTEGER, criticality TEXT NOT NULL, status TEXT NOT NULL, evidence_ref TEXT, extracted_text TEXT, enrichment TEXT, created_at TEXT NOT NULL, UNIQUE(organization_id,source,external_id));
        CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, event_id TEXT, sha256 TEXT NOT NULL, filename TEXT NOT NULL, content_type TEXT NOT NULL, path TEXT NOT NULL, extracted_text TEXT, ocr_confidence REAL, status TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(organization_id,sha256));
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL, input_json TEXT NOT NULL, result_json TEXT, error TEXT, attempts INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reports(id TEXT PRIMARY KEY, organization_id TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, path TEXT NOT NULL, created_at TEXT NOT NULL);''')
        columns={row['name'] for row in c.execute('PRAGMA table_info(evidence)')}
        if 'ocr_confidence' not in columns: c.execute('ALTER TABLE evidence ADD COLUMN ocr_confidence REAL')
init_db()

# API keys are demo credentials; replace via ASTERYX_TENANT_KEYS in deployment.
def tenants():
    raw=os.getenv('ASTERYX_TENANT_KEYS','ORG-A:demo-a-key,ORG-B:demo-b-key,ORG-C:demo-c-key')
    return dict(piece.split(':',1) for piece in raw.split(',') if ':' in piece)
def tenant(x_organization_id: str=Header(...), authorization: str=Header(...)):
    keys=tenants()
    if x_organization_id not in keys or not authorization.startswith('Bearer ') or authorization[7:].strip()!=keys[x_organization_id]:
        raise HTTPException(401,'Credenciais inválidas para a organização.')
    return x_organization_id

def criticality(score):
    if score is None: return 'REVIEW'
    if not 0<=score<=100: raise ValueError('risk_score deve estar entre 0 e 100')
    return 'LOW' if score<30 else 'MEDIUM' if score<60 else 'HIGH' if score<80 else 'CRITICAL'

class EventIn(BaseModel):
    external_id: str=Field(min_length=1,max_length=200)
    source: str=Field(min_length=1,max_length=100)
    title: str=Field(min_length=1,max_length=500)
    description: str=Field(min_length=1,max_length=12000)
    category: str=Field(min_length=1,max_length=100)
    identified_at: datetime
    risk_score: int|None=Field(default=None,ge=0,le=100)
    processing_status: str='pending'
    evidence_ref: str|None=None

class Enrichment(BaseModel):
    summary: str
    risk_context: str
    contextual_classification: str
    entities: list[str]
    potential_impacts: list[str]
    recommendations: list[str]
    evidence_refs: list[str]
    provenance: str='simulated_provider; not independently verified'

class LocalDemoEnrichmentProvider:
    """Adapter determinístico para demonstrar contrato; não é um LLM."""
    def enrich(self,event:dict[str,Any])->dict[str,Any]:
        clean=re.sub(r'\s+',' ',event['description']).strip()
        output=Enrichment(summary=clean[:350],risk_context=f"Pontuação registrada: {event['risk_score'] if event['risk_score'] is not None else 'não informada'}; revisão necessária quando ausente.",contextual_classification=event['category'],entities=[],potential_impacts=['Avaliar impacto com analista'],recommendations=['Validar evidências e escopo','Registrar decisão do analista'],evidence_refs=[event['evidence_ref']] if event.get('evidence_ref') else [])
        return output.model_dump()

enrichment_provider=LocalDemoEnrichmentProvider()

def create_job(org,kind,payload):
    jid=str(uuid.uuid4())
    with connect() as c: c.execute('INSERT INTO jobs(id,organization_id,kind,status,input_json,created_at,updated_at) VALUES(?,?,?,?,?,?,?)',(jid,org,kind,'PENDING',json.dumps(payload),now(),now()))
    return jid

def set_job(jid,status,result=None,error=None,attempts=1):
    with connect() as c: c.execute('UPDATE jobs SET status=?,result_json=?,error=?,attempts=?,updated_at=? WHERE id=?',(status,json.dumps(result) if result is not None else None,error,attempts,now(),jid))

def process_job(jid):
    with connect() as c: row=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    if not row: return
    payload=json.loads(row['input_json']); set_job(jid,'PROCESSING',attempts=row['attempts']+1)
    try:
        if row['kind']=='ocr':
            text,confidence,method=extract_file_with_quality(payload['path'],payload['content_type'])
            with connect() as c:
                c.execute('UPDATE evidence SET extracted_text=?,ocr_confidence=?,status=? WHERE id=?',(text,confidence,'COMPLETED',payload['evidence_id']))
                if payload.get('event_id'): c.execute('UPDATE events SET extracted_text=?,evidence_ref=? WHERE id=? AND organization_id=?',(text,payload['evidence_id'],payload['event_id'],row['organization_id']))
            result={'evidence_id':payload['evidence_id'],'characters':len(text),'text':text,'ocr_confidence_pct':confidence,'method':method}
        elif row['kind']=='enrichment':
            event=payload
            result=enrichment_provider.enrich(event)
            status='REVIEW_REQUIRED' if event['risk_score'] is None else 'COMPLETED'
            with connect() as c: c.execute('UPDATE events SET enrichment=?,status=? WHERE id=? AND organization_id=?',(json.dumps(result),status,event['id'],row['organization_id']))
        set_job(jid,'COMPLETED',result=result,attempts=row['attempts']+1)
    except Exception as exc:
        set_job(jid,'FAILED',error=f'{type(exc).__name__}: {str(exc)[:400]}',attempts=row['attempts']+1)

def extract_file_with_quality(path,content_type):
    if content_type=='text/plain': return Path(path).read_text(errors='replace'),None,'plain-text'
    if content_type=='application/pdf':
        from pypdf import PdfReader
        reader=PdfReader(path)
        if len(reader.pages)>30: raise RuntimeError('PDF excede o limite demonstrativo de 30 páginas.')
        text='\n'.join(p.extract_text() or '' for p in reader.pages).strip()
        if text: return text,None,'pdf-text-layer'
        # OCR is never faked: scanned-PDF OCR requires configured Tesseract.
        try:
            import pytesseract
            from pdf2image import convert_from_path
            images=convert_from_path(path,dpi=150,first_page=1,last_page=min(len(reader.pages),30))
            pages=[ocr_image(im) for im in images]
            texts=[x[0] for x in pages]; confidences=[c for _,cs in pages for c in cs]
            if not any(text.strip() for text in texts): raise RuntimeError('OCR não encontrou texto legível no PDF digitalizado.')
            confidence=round(sum(confidences)/len(confidences),1) if confidences else None
            return '\n'.join(texts).strip(),confidence,'tesseract-scanned-pdf'
        except RuntimeError as e:
            if 'OCR não encontrou texto legível' in str(e): raise
            raise RuntimeError('PDF sem camada textual; OCR digitalizado indisponível ou falhou. Instale Tesseract e Poppler.') from e
        except Exception as e: raise RuntimeError('PDF sem camada textual; OCR digitalizado indisponível ou falhou. Instale Tesseract e Poppler.') from e
    try:
        from PIL import Image
        with Image.open(path) as image:
            if image.width*image.height>35_000_000: raise RuntimeError('Imagem excede o limite de 35 megapixels.')
            text,confidence=ocr_image(image.copy())
            if not text.strip(): raise RuntimeError('OCR não encontrou texto legível na imagem.')
            return text,round(sum(confidence)/len(confidence),1) if confidence else None,'tesseract-image'
    except RuntimeError as e:
        if 'OCR não encontrou texto legível' in str(e) or '35 megapixels' in str(e): raise
        raise RuntimeError('OCR de imagem indisponível ou falhou; configure Tesseract e pytesseract.') from e
    except Exception as e: raise RuntimeError('OCR de imagem indisponível ou falhou; configure Tesseract e pytesseract.') from e

def ocr_image(image):
    import pytesseract
    from pytesseract import Output
    data=pytesseract.image_to_data(image,lang='por+eng',output_type=Output.DICT)
    words=[]; confidence=[]
    for word,conf in zip(data['text'],data['conf']):
        word=word.strip()
        try: value=float(conf)
        except (TypeError,ValueError): continue
        if word and value>=0: words.append(word); confidence.append(value)
    return ' '.join(words),confidence

def extract_file(path,content_type):
    """Compatibilidade para testes simples; retorna apenas o texto extraído."""
    return extract_file_with_quality(path,content_type)[0]

@app.get('/health')
def health(): return {'status':'ok','utc':now()}

@app.post('/v1/events',status_code=201)
def ingest_event(body: EventIn, org=Depends(tenant)):
    event=body.model_dump(mode='json'); score=event['risk_score']; crit=criticality(score); eid=str(uuid.uuid4())
    dt=datetime.fromisoformat(event['identified_at'].replace('Z','+00:00'))
    if dt.tzinfo is None: raise HTTPException(422,'identified_at deve incluir fuso horário.')
    event['identified_at']=dt.astimezone(timezone.utc).isoformat()
    with connect() as c:
        try: c.execute('INSERT INTO events(id,organization_id,source,external_id,title,description,category,identified_at,risk_score,criticality,status,evidence_ref,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(eid,org,event['source'],event['external_id'],event['title'],event['description'],event['category'],event['identified_at'],score,crit,'REVIEW_REQUIRED' if score is None else 'PENDING',event['evidence_ref'],now()))
        except sqlite3.IntegrityError:
            existing=c.execute('SELECT id FROM events WHERE organization_id=? AND source=? AND external_id=?',(org,event['source'],event['external_id'])).fetchone()
            if existing: return {'id':existing['id'],'duplicate':True,'criticality':crit}
            raise HTTPException(409,'Registro não pôde ser persistido.')
    return {'id':eid,'duplicate':False,'criticality':crit,'status':'REVIEW_REQUIRED' if score is None else 'PENDING'}

@app.post('/v1/events/{event_id}/enrich',status_code=202)
def enrich(event_id:str,bg:BackgroundTasks,org=Depends(tenant)):
    with connect() as c: row=c.execute('SELECT * FROM events WHERE id=? AND organization_id=?',(event_id,org)).fetchone()
    if not row: raise HTTPException(404,'Ocorrência não encontrada.')
    if row['enrichment']: return {'already_enriched':True,'result':json.loads(row['enrichment'])}
    with connect() as c: active=c.execute("SELECT id FROM jobs WHERE organization_id=? AND kind='enrichment' AND status IN ('PENDING','PROCESSING') AND json_extract(input_json,'$.id')=? ORDER BY created_at DESC LIMIT 1",(org,event_id)).fetchone()
    if active: return {'job_id':active['id'],'status':'PENDING','duplicate':True,'provider':'local-demo'}
    data=dict(row); jid=create_job(org,'enrichment',data); bg.add_task(process_job,jid); return {'job_id':jid,'status':'PENDING','provider':'local-demo'}

@app.get('/v1/events')
def list_events(org=Depends(tenant),category:str|None=None,criticality_filter:str|None=Query(default=None,alias='criticality'),status:str|None=None,q:str|None=None,start:str|None=None,end:str|None=None,limit:int=Query(default=50,ge=1,le=200),offset:int=Query(default=0,ge=0)):
    sql='SELECT * FROM events WHERE organization_id=?'; args=[org]
    for field,value in [('category',category),('criticality',criticality_filter),('status',status)]:
        if value: sql+=f' AND {field}=?'; args.append(value)
    if q: sql+=' AND (title LIKE ? OR description LIKE ? OR extracted_text LIKE ?)'; args.extend([f'%{q}%']*3)
    if start: sql+=' AND identified_at>=?'; args.append(start)
    if end: sql+=' AND identified_at<?'; args.append(end)
    count_sql=sql.replace('SELECT *','SELECT COUNT(*)')
    with connect() as c: total=c.execute(count_sql,args).fetchone()[0]; rows=c.execute(sql+' ORDER BY identified_at DESC LIMIT ? OFFSET ?',args+[limit,offset]).fetchall()
    return {'total':total,'items':[dict(r) for r in rows],'limit':limit,'offset':offset}

@app.get('/v1/events/{event_id}')
def get_event(event_id:str,org=Depends(tenant)):
    with connect() as c: r=c.execute('SELECT * FROM events WHERE id=? AND organization_id=?',(event_id,org)).fetchone()
    if not r: raise HTTPException(404,'Ocorrência não encontrada.')
    return dict(r)

@app.get('/v1/stats')
def stats(org=Depends(tenant),start:str|None=None,end:str|None=None):
    where='organization_id=?'; args=[org]
    if start: where+=' AND identified_at>=?'; args.append(start)
    if end: where+=' AND identified_at<?'; args.append(end)
    with connect() as c:
        total=c.execute(f'SELECT COUNT(*) FROM events WHERE {where}',args).fetchone()[0]
        bycrit={r['criticality']:r['n'] for r in c.execute(f'SELECT criticality,COUNT(*) n FROM events WHERE {where} GROUP BY criticality',args)}
        bycrit={k:bycrit.get(k,0) for k in ['CRITICAL','HIGH','MEDIUM','LOW','REVIEW']}
        bycat={r['category']:r['n'] for r in c.execute(f'SELECT category,COUNT(*) n FROM events WHERE {where} GROUP BY category',args)}
        bymonth={r['month']:r['n'] for r in c.execute(f"SELECT substr(identified_at,1,7) month,COUNT(*) n FROM events WHERE {where} GROUP BY month ORDER BY month",args)}
        bysource={r['source']:r['n'] for r in c.execute(f'SELECT source,COUNT(*) n FROM events WHERE {where} GROUP BY source',args)}
    return {'organization_id':org,'total':total,'by_criticality':bycrit,'by_category':bycat,'by_source':bysource,'by_month_utc':bymonth}

@app.post('/v1/evidence',status_code=202)
async def upload_evidence(bg:BackgroundTasks,file:UploadFile=File(...),org=Depends(tenant),event_id:str|None=None):
    ext=Path(file.filename or '').suffix.lower(); ctype=file.content_type or ''
    if ctype=='application/octet-stream': ctype={'.pdf':'application/pdf','.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.txt':'text/plain'}.get(ext,'')
    if ctype not in ALLOWED or ext not in ALLOWED[ctype]: raise HTTPException(415,'Formato incompatível ou extensão divergente.')
    content=await file.read(MAX_UPLOAD+1)
    if not content: raise HTTPException(422,'Arquivo vazio.')
    if len(content)>MAX_UPLOAD: raise HTTPException(413,'Arquivo excede limite de upload.')
    if ctype=='application/pdf' and not content.startswith(b'%PDF-'): raise HTTPException(422,'PDF inválido.')
    if ctype=='image/png' and not content.startswith(b'\x89PNG\r\n\x1a\n'): raise HTTPException(422,'PNG inválido.')
    if ctype=='image/jpeg' and not content.startswith(b'\xff\xd8\xff'): raise HTTPException(422,'JPEG inválido.')
    sha=hashlib.sha256(content).hexdigest(); eid=str(uuid.uuid4()); safe_name=re.sub(r'[^A-Za-z0-9._-]','_',Path(file.filename).name)[:120]
    with connect() as c:
        dup=c.execute('SELECT id FROM evidence WHERE organization_id=? AND sha256=?',(org,sha)).fetchone()
        if dup: return {'evidence_id':dup['id'],'duplicate':True,'sha256':sha}
        if event_id and not c.execute('SELECT id FROM events WHERE id=? AND organization_id=?',(event_id,org)).fetchone(): raise HTTPException(404,'Ocorrência não encontrada nesta organização.')
        path=UPLOADS/(eid+ext); path.write_bytes(content)
        c.execute('INSERT INTO evidence(id,organization_id,event_id,sha256,filename,content_type,path,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(eid,org,event_id,sha,safe_name,ctype,str(path),'PENDING',now()))
    jid=create_job(org,'ocr',{'evidence_id':eid,'path':str(path),'content_type':ctype,'event_id':event_id}); bg.add_task(process_job,jid)
    return {'evidence_id':eid,'job_id':jid,'duplicate':False,'sha256':sha,'status':'PENDING'}

@app.get('/v1/evidence/{evidence_id}')
def get_evidence(evidence_id:str,org=Depends(tenant)):
    with connect() as c: r=c.execute('SELECT id,event_id,sha256,filename,content_type,extracted_text,ocr_confidence,status,created_at FROM evidence WHERE id=? AND organization_id=?',(evidence_id,org)).fetchone()
    if not r: raise HTTPException(404,'Evidência não encontrada.')
    return dict(r)

@app.get('/v1/jobs/{job_id}')
def get_job(job_id:str,org=Depends(tenant)):
    with connect() as c: r=c.execute('SELECT * FROM jobs WHERE id=? AND organization_id=?',(job_id,org)).fetchone()
    if not r: raise HTTPException(404,'Job não encontrado.')
    d=dict(r); d['result']=json.loads(d.pop('result_json')) if d.get('result_json') else None; d.pop('input_json',None); return d

@app.post('/v1/jobs/{job_id}/retry',status_code=202)
def retry_job(job_id:str,bg:BackgroundTasks,org=Depends(tenant)):
    with connect() as c: r=c.execute('SELECT * FROM jobs WHERE id=? AND organization_id=?',(job_id,org)).fetchone()
    if not r: raise HTTPException(404,'Job não encontrado.')
    if r['status']!='FAILED': raise HTTPException(409,'Somente jobs FAILED podem ser reprocessados.')
    if r['attempts']>=MAX_JOB_ATTEMPTS: raise HTTPException(409,'Limite demonstrativo de tentativas atingido.')
    with connect() as c: c.execute('UPDATE jobs SET status=?,error=NULL,updated_at=? WHERE id=? AND organization_id=?',('PENDING',now(),job_id,org))
    bg.add_task(generate_report_job if r['kind']=='report' else process_job,job_id); return {'job_id':job_id,'status':'PENDING'}

@app.post('/v1/reports',status_code=202)
def create_report(bg:BackgroundTasks,start:str,end:str,org=Depends(tenant)):
    try: a=datetime.fromisoformat(start.replace('Z','+00:00')); b=datetime.fromisoformat(end.replace('Z','+00:00'))
    except ValueError: raise HTTPException(422,'Datas devem estar em ISO 8601.')
    if a.tzinfo is None or b.tzinfo is None or a>=b: raise HTTPException(422,'Intervalo inválido; início inclusivo, fim exclusivo, com fuso.')
    jid=create_job(org,'report',{'start':a.astimezone(timezone.utc).isoformat(),'end':b.astimezone(timezone.utc).isoformat()}); bg.add_task(generate_report_job,jid); return {'job_id':jid,'status':'PENDING'}

def generate_report_job(jid):
    with connect() as c: j=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    if not j:return
    set_job(jid,'PROCESSING',attempts=j['attempts']+1)
    try:
        p=json.loads(j['input_json']); org=j['organization_id']; a=p['start']; b=p['end']
        with connect() as c: events=[dict(x) for x in c.execute('SELECT * FROM events WHERE organization_id=? AND identified_at>=? AND identified_at<? ORDER BY risk_score DESC,identified_at DESC',(org,a,b)).fetchall()]
        counts={k:sum(e['criticality']==k for e in events) for k in ['CRITICAL','HIGH','MEDIUM','LOW','REVIEW']}
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Flowable, KeepTogether
        from xml.sax.saxutils import escape

        class Bars(Flowable):
            def __init__(self,title,items): super().__init__(); self.title=title; self.items=items
            def wrap(self,avail_width,avail_height): self.width=avail_width; self.height=27+max(1,len(self.items))*17; return self.width,self.height
            def draw(self):
                c=self.canv; c.setFont('Helvetica-Bold',9); c.setFillColor(colors.HexColor('#25353b')); c.drawString(0,self.height-11,self.title)
                maxval=max([v for _,v in self.items]+[1]); labelw=96; valw=23; barw=max(20,self.width-labelw-valw-12)
                for i,(label,value) in enumerate(self.items):
                    y=self.height-27-i*17; c.setFont('Helvetica',8); c.setFillColor(colors.HexColor('#515b60')); c.drawString(0,y,escape(str(label))[:19])
                    c.setFillColor(colors.HexColor('#e8eeec')); c.roundRect(labelw,y-2,barw,8,3,stroke=0,fill=1)
                    c.setFillColor(colors.HexColor('#16845b')); c.roundRect(labelw,y-2,max(2,barw*value/maxval),8,3,stroke=0,fill=1)
                    c.setFillColor(colors.HexColor('#25353b')); c.drawRightString(self.width,y,str(value))

        rid=str(uuid.uuid4()); path=REPORTS/(rid+'.pdf'); stamp=now()
        styles=getSampleStyleSheet(); styles.add(ParagraphStyle(name='Brand',parent=styles['Title'],fontName='Helvetica-Bold',fontSize=20,leading=24,textColor=colors.HexColor('#142a25'),alignment=TA_LEFT,spaceAfter=6)); styles.add(ParagraphStyle(name='SectionX',parent=styles['Heading1'],fontSize=14,leading=17,textColor=colors.HexColor('#145e43'),spaceBefore=10,spaceAfter=7)); styles.add(ParagraphStyle(name='SmallX',parent=styles['BodyText'],fontSize=8.5,leading=11,textColor=colors.HexColor('#444b4e')))
        doc=SimpleDocTemplate(str(path),pagesize=A4,rightMargin=17*mm,leftMargin=17*mm,topMargin=19*mm,bottomMargin=17*mm,title='Relatório executivo Asteryx',author='Asteryx Intelligence demo')
        def decorate(c,document):
            c.saveState(); w,h=A4; c.setStrokeColor(colors.HexColor('#cfd9d5')); c.setLineWidth(.5); c.line(17*mm,h-13*mm,w-17*mm,h-13*mm); c.setFont('Helvetica-Bold',8); c.setFillColor(colors.HexColor('#145e43')); c.drawString(17*mm,h-10*mm,'ASTERYX  /  INTELIGÊNCIA CIBERNÉTICA'); c.setStrokeColor(colors.HexColor('#cfd9d5')); c.line(17*mm,12*mm,w-17*mm,12*mm); c.setFont('Helvetica',7); c.setFillColor(colors.HexColor('#66716d')); c.drawString(17*mm,8*mm,'DEMONSTRAÇÃO · dados armazenados · período UTC'); c.drawRightString(w-17*mm,8*mm,f'Página {document.page}'); c.restoreState()
        category={}; source={}; month={}
        for e in events:
            category[e['category']]=category.get(e['category'],0)+1; source[e['source']]=source.get(e['source'],0)+1
            m=e['identified_at'][:7]; month[m]=month.get(m,0)+1
        high=sum(counts[k] for k in ('CRITICAL','HIGH'))
        best=sorted(category.items(),key=lambda x:(-x[1],x[0]))[:8]
        sources=sorted(source.items(),key=lambda x:(-x[1],x[0]))[:8]
        months=sorted(month.items())[-12:]
        topcategory=best[0][0] if best else 'nenhuma'
        summary=(f"No período analisado, foram armazenadas {len(events)} ocorrências para a organização {escape(org)}. "
                 f"{high} estão classificadas como alta ou crítica. A categoria mais frequente é {escape(topcategory)}. "
                 'Os indicadores abaixo são calculados diretamente dos registros persistidos; não são gerados pelo provedor de IA.') if events else f"Não foram encontrados registros para {escape(org)} no período solicitado. Os gráficos e tabelas apresentam contagens zero; isso representa ausência de dados no recorte, não confirmação de ausência de risco."
        story=[Paragraph('Inteligência cibernética',styles['Brand']),Paragraph('Relatório executivo de ocorrências',styles['Heading2']),Spacer(1,4)]
        metadata=[[Paragraph('<b>Organização</b>',styles['SmallX']),Paragraph('<b>Período UTC</b>',styles['SmallX'])],[Paragraph(escape(org),styles['BodyText']),Paragraph(escape(a)+'<br/>até (exclusivo)<br/>'+escape(b),styles['SmallX'])],[Paragraph('<b>Gerado</b><br/>'+escape(stamp),styles['SmallX']),Paragraph('<b>ID do relatório</b><br/>'+escape(rid),styles['SmallX'])]]
        meta=Table(metadata,colWidths=[doc.width*.48,doc.width*.52]); meta.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,-1),colors.HexColor('#f3f7f5')),('BOX',(0,0),(-1,-1),.5,colors.HexColor('#dce5e0')),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),8),('RIGHTPADDING',(0,0),(-1,-1),8),('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6)])); story += [meta,Paragraph('Sumário executivo',styles['SectionX']),Paragraph(summary,styles['BodyText']),Spacer(1,10)]
        kpi=[['Ocorrências','Alta/crítica','Categorias','Fontes'],[str(len(events)),str(high),str(len(category)),str(len(source))]]
        kt=Table(kpi,colWidths=[doc.width/4]*4); kt.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#145e43')),('TEXTCOLOR',(0,0),(-1,0),colors.white),('FONTNAME',(0,0),(-1,0),'Helvetica-Bold'),('FONTNAME',(0,1),(-1,1),'Helvetica-Bold'),('FONTSIZE',(0,0),(-1,-1),9),('FONTSIZE',(0,1),(-1,1),18),('ALIGN',(0,0),(-1,-1),'CENTER'),('BOX',(0,0),(-1,-1),.5,colors.HexColor('#dce5e0')),('INNERGRID',(0,0),(-1,-1),.4,colors.HexColor('#dce5e0')),('TOPPADDING',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),8)])); story += [kt,PageBreak(),Paragraph('Indicadores consolidados',styles['SectionX'])]
        story.append(Bars('Distribuição por criticidade',[(k,counts[k]) for k in ['CRITICAL','HIGH','MEDIUM','LOW','REVIEW']]))
        story.append(Bars('Categorias (até 8 mais frequentes)',best or [('sem ocorrências',0)]))
        story.append(Bars('Fontes (até 8 mais frequentes)',sources or [('sem ocorrências',0)]))
        story.append(Bars('Evolução mensal UTC (até 12 meses)',months or [('sem ocorrências',0)]))
        story.append(Paragraph('Análise das ocorrências prioritárias',styles['SectionX']))
        priority=[e for e in events if e['criticality'] in ('CRITICAL','HIGH')][:10]
        if not priority: story.append(Paragraph('Nenhuma ocorrência de alta ou crítica no período. O resultado depende dos dados recebidos e não representa uma análise de fontes externas.',styles['BodyText']))
        else:
            rows=[[Paragraph('<b>Ocorrência e classificação</b>',styles['SmallX']),Paragraph('<b>Descrição / evidência</b>',styles['SmallX'])]]
            for e in priority:
                left=Paragraph(f"<b>{escape(e['title'])}</b><br/>{escape(e['criticality'])} · score {escape(str(e['risk_score']))}<br/>{escape(e['category'])} · {escape(e['source'])}<br/>{escape(e['identified_at'][:10])}",styles['SmallX'])
                evidence=escape(e['description'][:320])+(f"<br/><b>Referência:</b> {escape(str(e['evidence_ref']))}" if e.get('evidence_ref') else '')
                right=Paragraph(evidence,styles['SmallX']); rows.append([left,right])
            table=Table(rows,colWidths=[doc.width*.40,doc.width*.60],repeatRows=1,hAlign='LEFT'); table.setStyle(TableStyle([('BACKGROUND',(0,0),(-1,0),colors.HexColor('#eaf2ee')),('GRID',(0,0),(-1,-1),.4,colors.HexColor('#d5dfda')),('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),7),('TOPPADDING',(0,0),(-1,-1),6),('BOTTOMPADDING',(0,0),(-1,-1),6)])); story.append(table)
        story += [Paragraph('Conclusão e próximos passos',styles['SectionX']),Paragraph('Priorize validação humana das ocorrências de alta criticidade, confira evidências originais e preserve rastreabilidade antes de qualquer ação. Este relatório resume apenas registros previamente ingeridos; o enriquecimento por IA desta demonstração é simulado e não confirma fatos. Limitações: cobertura condicionada aos dados recebidos, extração OCR sujeita a erro e ausência de coleta externa.',styles['BodyText'])]
        doc.build(story,onFirstPage=decorate,onLaterPages=decorate)
        with connect() as c: c.execute('INSERT INTO reports(id,organization_id,start_at,end_at,path,created_at) VALUES(?,?,?,?,?,?)',(rid,org,a,b,str(path),now()))
        set_job(jid,'COMPLETED',{'report_id':rid,'event_count':len(events),'criticality':counts,'download_url':f'/v1/reports/{rid}/download'},attempts=j['attempts']+1)
    except Exception as e: set_job(jid,'FAILED',error=f'{type(e).__name__}: {str(e)[:400]}',attempts=j['attempts']+1)

@app.get('/v1/reports/{report_id}/download')
def download_report(report_id:str,org=Depends(tenant)):
    with connect() as c:r=c.execute('SELECT * FROM reports WHERE id=? AND organization_id=?',(report_id,org)).fetchone()
    if not r:raise HTTPException(404,'Relatório não encontrado.')
    return FileResponse(r['path'],media_type='application/pdf',filename='asteryx-'+report_id+'.pdf')

@app.get('/v1/reports/{report_id}')
def get_report(report_id:str,org=Depends(tenant)):
    with connect() as c:r=c.execute('SELECT id,organization_id,start_at,end_at,created_at FROM reports WHERE id=? AND organization_id=?',(report_id,org)).fetchone()
    if not r:raise HTTPException(404,'Relatório não encontrado.')
    return {**dict(r),'download_url':f'/v1/reports/{report_id}/download'}

@app.get('/v1/openapi-summary')
def api_summary(): return {'docs':'/docs','openapi':'/openapi.json','auth':'Bearer key + X-Organization-ID; demo keys in README'}
