# Arquitetura e riscos conhecidos

```mermaid
flowchart TB
    User[Cliente autenticado] -->|Bearer + tenant| API[FastAPI]
    API --> Gate[Validação de tenant no servidor]
    Gate --> DB[(SQLite)]
    API --> Upload[Verificação de formato, tamanho e assinatura]
    Upload --> Hash[SHA-256 por tenant]
    Hash --> Evidence[(Armazenamento local de evidências)]
    Upload --> Job[Job persistido]
    Job --> OCR[pypdf / Tesseract]
    OCR --> DB
    API --> Enrich[Job de enriquecimento]
    Enrich --> Demo[Adapter local simulado]
    Demo --> DB
    API --> Stats[Consultas tenant + período UTC]
    Stats --> ReportLab[PDF dinâmico]
    ReportLab --> Reports[(Relatórios isolados por tenant)]
```

## Limites da prova de conceito

- O cabeçalho de tenant é combinado com segredo estático configurado pelo servidor. É demonstração de autorização, não um sistema de identidade ou implantação multiusuário endurecida.
- `BackgroundTasks` executa após a resposta, mas no mesmo processo. Reinício do processo pode interromper uma tarefa em andamento; recomenda-se broker/fila durável, workers separados, idempotência e limites de retry.
- SQLite e arquivos locais são simples para avaliação. Em produção: PostgreSQL, storage privado de objetos, transações/ACLs, backup, migrações e retenção explícita.
- A implementação rejeita arquivos cujo tipo e assinatura básica não correspondem, mas produção também deve adicionar antivírus, sandbox para parsers, limites de páginas/pixels, proteção contra zip bombs e quotas.
- OCR sem camada de texto aciona Tesseract real. Se não disponível, a tarefa falha explicitamente. Não se deve reportar OCR bem-sucedido sem extração efetiva.
- O enriquecimento é um adapter falso determinístico, sem chamada de modelo. Assim, prompt injection está mitigado apenas pela ausência de provedor e pela marcação de proveniência; antes de ativar LLM, isolar instruções de sistema, tratar evidências como dados não confiáveis, restringir ferramentas, validar saída por schema e registrar versões de prompts/modelos.
- PDF atual evita HTML arbitrário, mas a versão de produção deve escapar/normalizar qualquer conteúdo externo, limitar tamanho, controlar fontes, adicionar paginação, gráficos e garantir que sumários gerados não inventem métricas.
- Faltam CORS deliberadamente aberto, rate-limit, rotação de credenciais, logs estruturados redigidos, métricas/tracing, políticas de retenção e resposta a incidentes. Não expor o container diretamente à internet.
