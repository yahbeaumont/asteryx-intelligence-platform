# Asteryx Intelligence — Backend & AI Engineer

Demonstração técnica de uma API para ingestão de ocorrências e evidências, extração de texto, classificação de risco, jobs, enriquecimento estruturado e relatórios executivos em PDF. A página executiva está em [`docs/`](docs/) e será publicada no GitHub Pages.

> **Escopo e privacidade:** este repositório é público por escolha do candidato. Ele não contém o ZIP, os registros, imagens ou documentos do desafio Asteryx. Para reproduzir com os dados de avaliação, use o pacote que recebeu localmente. A página pública usa somente números e eventos explicitamente sintéticos. Não investigue URLs `.example` ou IPs de documentação.

## Rodar localmente

Requer Python 3.12+ e Docker/Compose. O Dockerfile instala Tesseract (português/inglês) e Poppler para OCR de imagem e PDF digitalizado. Para iniciar:

```bash
cp .env.example .env  # credenciais fictícias para demonstração local
# ajuste ASTERYX_DATA_DIR se for usar .env fora do container
docker compose up --build
```

A API estará em `http://localhost:8000`, documentação interativa em `/docs`, OpenAPI em `/openapi.json` e verificação de saúde em `/health`. SQLite, evidências e relatórios são persistidos no volume local `asterix_data`.

Alternativa sem Docker (Python 3.12+, Tesseract e Poppler são necessários para OCR real):

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
uvicorn app:app --reload --env-file .env
```

### Credenciais demonstrativas

Cada chamada protegida exige `X-Organization-ID` e `Authorization: Bearer <chave>`. A configuração padrão é somente para laboratório:

| Organização fictícia | Chave local demonstrativa |
|---|---|
| `ORG-A` | `demo-a-key` |
| `ORG-B` | `demo-b-key` |
| `ORG-C` | `demo-c-key` |

Substitua `ASTERYX_TENANT_KEYS` por chaves aleatórias fora do laboratório. Não use esses valores em produção. O servidor valida a combinação da organização com a chave e aplica o filtro de tenant em consultas e mutações; mudar somente o header não concede acesso.

Jobs são registrados no SQLite e executados como tarefas em segundo plano no processo FastAPI. Jobs com falha podem ser reenviados até o limite demonstrativo de três tentativas; isso não equivale a uma fila durável distribuída.

## Fluxos de exemplo

```bash
curl -s http://localhost:8000/health
curl -s -X POST http://localhost:8000/v1/events \
  -H 'Content-Type: application/json' -H 'X-Organization-ID: ORG-A' \
  -H 'Authorization: Bearer demo-a-key' \
  -d '{"external_id":"demo-001","source":"lab","title":"Alerta sintético","description":"Exemplo sem dados reais.","category":"exposure","identified_at":"2026-11-10T12:00:00Z","risk_score":72}'

# Envio de evidência TXT; retorna evidence_id e job_id.
curl -X POST 'http://localhost:8000/v1/evidence' \
  -H 'X-Organization-ID: ORG-A' -H 'Authorization: Bearer demo-a-key' \
  -F 'file=@./nota.txt'

# Estatísticas usam início inclusivo e fim exclusivo; timestamp deve ser UTC/ISO 8601.
curl 'http://localhost:8000/v1/stats?start=2026-09-01T00:00:00Z&end=2026-12-01T00:00:00Z' \
  -H 'X-Organization-ID: ORG-A' -H 'Authorization: Bearer demo-a-key'
```

A API expõe ingestão/listagem/consulta e filtros de ocorrências, upload e consulta de evidências, jobs/reprocessamento, estatísticas consolidadas e geração/download de relatórios. Datas de relatórios são parâmetros `start` e `end` em `/v1/reports` e seguem `[start, end)` em UTC. Consulte `/docs` para os contratos completos.

### Dataset do desafio (opcional e local)

O importador lê o arquivo `ocorrencias.json` que você recebeu sem copiá-lo para o repositório. Com a API ligada:

```bash
python scripts/import_challenge.py /caminho/local/ASTERYX_Challenge_Candidato/dataset/ocorrencias.json
```

O importador não envia evidências, não acessa domínios externos e não inclui o pacote em commits. Configure as chaves demonstrativas de `ORG-A/B/C` apenas no seu ambiente local.

### Testes

```bash
pip install -r requirements.txt
pytest -q
```

Os testes cobrem classificação, idempotência pela chave lógica, score ausente, isolamento multi-tenant, credenciais inválidas, upload textual, deduplicação por SHA-256, validação de extensão/conteúdo, jobs, enriquecimento de demonstração e relatórios com e sem registros.

## Arquitetura e decisões

```mermaid
flowchart LR
  C[Cliente / API] --> A[FastAPI + autenticação por tenant]
  A --> V[Validação e normalização]
  V --> D[(SQLite / dados por organização)]
  A --> E[Upload validado + SHA-256]
  E --> O[Job OCR]
  O --> T[Tesseract / pypdf]
  T --> D
  A --> I[Job de enriquecimento]
  I --> P[Provider local simulado]
  P --> D
  A --> R[Job de relatório]
  R --> PDF[PDF dinâmico]
  PDF --> D
```

- **Persistência:** SQLite reduz dependências para a avaliação. PostgreSQL é o próximo passo para concorrência, operação e escala; ainda não está configurado.
- **Identidade e duplicidade:** ocorrência usa `(organization_id, source, external_id)`, com restrição única no banco. Evidência binária usa SHA-256 por organização.
- **Risco:** `0–29 LOW`, `30–59 MEDIUM`, `60–79 HIGH`, `80–100 CRITICAL`; score ausente vai a `REVIEW_REQUIRED`, sem inferência silenciosa.
- **Jobs:** estados persistidos (`PENDING`, `PROCESSING`, `COMPLETED`, `FAILED`) e retry explícito. A execução atual usa `BackgroundTasks` no processo web; não é uma fila durável nem adequada a alta disponibilidade.
- **OCR:** texto em PDF é extraído com pypdf. Imagens e PDFs digitalizados usam Tesseract real quando disponível; se faltar dependência, não houver texto legível ou houver falha, o job fica FAILED. Para Tesseract, a API armazena uma média simples da confiança por palavra; ela não é uma garantia de precisão. Para camada textual extraída por pypdf, o campo fica `null`.
- **IA:** adapter local determinístico gera um contrato estruturado e marca `provenance=simulated_provider`; não chama um LLM nem afirma que inferências são fatos. Adaptador de provedor real e validação de respostas externas estão pendentes.
- **Relatórios:** gráficos/contagens vêm das linhas persistidas e são limitados à organização autorizada; não há resumo gerado por IA. PDF básico é dinâmico, incluindo período vazio.
- **Segredos e logs:** credenciais estão em variável de ambiente; não são gravadas no código ou persistência. O demo não implementa gerenciamento robusto de usuários, rotação ou logs estruturados completos.

Diagrama adicional e registro das limitações: [`docs/architecture.md`](docs/architecture.md). O protótipo em `docs/index.html` é frontend estático, não faz chamadas ao backend e não deve ser confundido com dashboard operacional.

## Status honesto dos requisitos

**Implementado nesta demonstração:** endpoints principais, SQLite, classificação por score, revisão sem score, deduplicação de ocorrências e arquivos, validação de uploads, extração textual real de TXT/PDF textual, OCR por Tesseract disponível via container, segregação básica por tenant, jobs persistidos, retry, enriquecimento local marcado como simulado, estatísticas e PDF dinâmico, documentação OpenAPI, Docker e testes automatizados.

**Parcial / não implementado:** OCR de PDFs digitalizados depende de Tesseract/Poppler e a confiança é somente indicativa; o provedor de IA é simulado (sem análise semântica real); execução de jobs não usa fila durável; auth é chave estática de demonstração; SQLite não é PostgreSQL; faltam observabilidade completa, teste de carga, CI do backend, UI de operação real, proteção avançada contra prompt injection para um provedor real, armazenamento externo e relatórios com gráficos/tabelas editoriais completos. A pasta `docs/report-examples/` contém apenas dois PDFs feitos a partir de dados inventados. PDFs e resultados do pacote oficial não estão no repositório público.

## Segurança / publicação

A página do GitHub Pages será pública. Ela contém descrição técnica e um protótipo com dados explicitamente sintéticos; não contém o pacote de avaliação, evidências do ZIP, credenciais ou backend com dados. GitHub Pages hospeda somente o frontend estático: a API deve ser iniciada localmente com Docker. Antes de qualquer uso real, substituir chaves, adicionar autenticação de identidade, secrets manager, rate limits, armazenamento protegido e fila durável. Não usar esta demo com dados reais.

## Uso de IA no desenvolvimento

Assistente de programação utilizado para planejar a estrutura, redigir/editar código e documentação. O candidato deve revisar e compreender todas as decisões, executar os testes e explicar limites e segurança na apresentação técnica.
