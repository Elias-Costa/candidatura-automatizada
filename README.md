# Candidatura automatizada

Projeto pessoal para buscar vagas diariamente, selecionar oportunidades compatíveis com o perfil do candidato e preparar um currículo específico para cada candidatura. O fluxo foi planejado para rodar no computador do mantenedor, que define as preferências e decide como tratar as vagas encaminhadas para análise.

## Estado do projeto

O backend FastAPI inicia localmente, prepara o esquema do PostgreSQL e oferece um painel para editar as configurações, iniciar uma busca manual e consultar as vagas aguardando análise. A fonte simulada permite demonstrar a coleta e a triagem de dados bloqueados. A rota `GET /health` consulta a versão registrada no banco.

A aplicação local coleta vagas de Remote OK e We Work Remotely em buscas manuais ou agendadas. Com o perfil configurado, o fluxo gera e confere o currículo das vagas selecionadas. O painel dá acesso ao anúncio e ao PDF para que o mantenedor conclua a candidatura no portal. O envio automático e seu comprovante foram exercitados no portal simulado.

## Executar localmente no Windows

Os exemplos usam Python 3.12, PowerShell 7 e PostgreSQL 16. Coloque os utilitários do PostgreSQL no `PATH` e execute os comandos na raiz do projeto. Se já tiver uma instância ativa, use a porta e o usuário dela nos comandos e na URL de conexão.

### Preparar o PostgreSQL

Para iniciar uma instância isolada, use os comandos abaixo. O `initdb` solicitará a senha do usuário `postgres`.

```powershell
$dados = Join-Path $env:TEMP ('candidatura-pg-' + (New-Guid).ToString('N'))
initdb -D $dados -U postgres --encoding=UTF8 --locale=C --auth=scram-sha-256 --pwprompt
pg_ctl -D $dados -l (Join-Path $dados 'postgres.log') -o '-h 127.0.0.1 -p 55432' -w start
```

### Iniciar a API

Execute `createdb` na primeira configuração. Nas próximas inicializações, a API pode reutilizar o mesmo banco.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:PGPASSWORD = Read-Host 'Senha do PostgreSQL' -MaskInput
createdb -h 127.0.0.1 -p 55432 -U postgres candidatura
$env:DATABASE_URL = 'postgresql://postgres@127.0.0.1:55432/candidatura'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Em outro terminal, consulte a API.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health | ConvertTo-Json -Compress
```

```json
{"status":"ok","schema_version":14}
```

A documentação interativa está em [Swagger UI](http://127.0.0.1:8000/docs) enquanto a API estiver ativa.

### Configurar pelo menu

Abra [Configurações](http://127.0.0.1:8000/) com a aplicação em execução. Em uma instalação nova, as 12 fontes de busca começam desmarcadas, RG e CPF já constam em **Dados bloqueados** e as demais listas começam vazias.

Marque as fontes que deseja consultar e informe um item por linha nos campos de texto. Use **Salvar configurações** para gravar as escolhas. O menu recupera os valores após reiniciar a aplicação. A seleção das fontes de busca e a lista de destinos autorizados para envio são independentes.

### Demonstrar a coleta manual

Para demonstrar o fluxo desde a fila vazia, aponte `DATABASE_URL` para um banco local novo e inicie a aplicação com a fonte Programathor simulada.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.simulated_sources:create_simulated_app --factory --host 127.0.0.1 --port 8000
```

Habilite **Programathor** no menu e salve. Abra [Vagas para analisar](http://127.0.0.1:8000/#vagas-para-analisar) e clique em **Buscar vagas**. O painel exibe o cargo, a empresa e o motivo da pendência. Clique no cargo para abrir a vaga no portal simulado. Reinicie a aplicação com o mesmo banco e busque novamente para verificar que a vaga continua aparecendo uma única vez.

Para consultar o resultado da coleta pela API, use o comando abaixo.

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/coletas | ConvertTo-Json -Depth 4
```

A resposta lista as fontes consultadas e as vagas recém-registradas. A simulação retorna uma vaga fictícia com cargo, empresa, descrição, origem, link e data da coleta. Em uma nova busca no mesmo banco, a fonte é consultada novamente e a vaga já registrada fica fora da lista de novas vagas. A demonstração usa dados em memória e grava o resultado no PostgreSQL local.

O fluxo LangGraph também verifica pedidos explícitos no anúncio, como “informe o RG”, usando **Dados bloqueados** do menu. A vaga fictícia pede RG. Com a configuração inicial, o PostgreSQL grava `awaiting_review` e o motivo `Dados bloqueados solicitados no anúncio: RG` nas colunas `triage_status` e `triage_reason` de `candidatura.jobs`.

Para filtrar por modalidade, coloque `Trabalho remoto` em **Condições obrigatórias**. Se a fonte informar regime híbrido ou presencial, a triagem descarta a vaga e grava o motivo. Se a fonte omitir a modalidade, a vaga vai para **Vagas para analisar**. Ao mover o critério para **Preferências de classificação** e buscar de novo, a API lista em `eligible_jobs` as vagas elegíveis para avaliação do perfil, com as remotas primeiro. Uma vaga descartada pela condição pode voltar a ser elegível na nova busca.

### Avaliar a aderência ao perfil

Para ativar a avaliação na inicialização padrão, salve um JSON em UTF-8 fora do repositório. A configuração abaixo usa dados fictícios. Preencha `selection_condition` com sua condição de seleção e `evidence` com os trechos de seus currículos ou portfólio que a avaliação deve consultar.

```json
{
  "selection_condition": "O perfil documenta experiência com o requisito técnico da vaga.",
  "evidence": ["Desenvolvi e documentei APIs internas em Python."]
}
```

No terminal com `DATABASE_URL` configurada, aponte `CANDIDATURA_PROFILE_FILE` para o arquivo e inicie a API.

```powershell
$env:CANDIDATURA_PROFILE_FILE = 'C:/caminho/para/perfil.json'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

A API relê o arquivo a cada inicialização. Com a variável ausente, a busca funciona sem avaliação de perfil nem geração de currículos. Com um arquivo inválido ou inacessível, a inicialização informa o problema. Para usar o CLI oficial, confirme o login pelo ChatGPT, a franquia disponível e o saldo extra zero conforme [Adaptador do Codex CLI](#adaptador-do-codex-cli).

A decisão, o motivo e os trechos citados ficam em `candidatura.profile_assessments`, associados à vaga por `source` e `external_id`. Vagas encaminhadas para análise aparecem no painel e preservam a pendência nas próximas buscas. Testes e integrações Python também podem fornecer `ProfileScreening` diretamente para `create_app`.

Com o banco de teste configurado como descrito abaixo, execute `.\.venv\Scripts\python.exe -m pytest tests/test_profile_screening.py`. Os testes percorrem a aplicação com vagas, perfil e respostas fictícios, incluindo a exclusão do regime híbrido antes do CLI.

### Consultar a versão do currículo

Depois de salvar uma decisão de seleção, o fluxo usa o Codex CLI para gerar afirmações a partir da descrição da vaga e dos trechos em `ProfileScreening.evidence`. Cada afirmação deve citar um desses trechos. Em uma segunda chamada, o CLI confere se o trecho sustenta toda a afirmação. O fluxo valida os pareceres e só grava uma nova versão se todas as afirmações passarem. Se alguma resposta for inválida ou alguma afirmação ficar sem respaldo, a API devolve HTTP 502 e uma nova coleta pode tentar a geração novamente.

Use `source` e `external_id` da vaga para consultar a versão. A API retorna o identificador `version_id`, a lista de afirmações `claims` com o texto `text` e o trecho original `evidence`, e o campo `fidelity_checked`. O valor `true` indica que todas as afirmações passaram na conferência. Versões criadas antes da etapa 10 aparecem com `false` e passam pela conferência quando a vaga volta a ser selecionada. O resultado é gravado no PostgreSQL, preservando o identificador, o texto e o trecho de cada afirmação.

```powershell
$origem = [uri]::EscapeDataString('Programathor')
$idExterno = [uri]::EscapeDataString('id-da-vaga-selecionada')
Invoke-RestMethod "http://127.0.0.1:8000/api/curriculos?source=$origem&external_id=$idExterno" |
    ConvertTo-Json -Depth 4
```

Substitua `Programathor` e `id-da-vaga-selecionada` pelos valores da vaga selecionada. A API devolve HTTP 404 quando ela ainda está sem versão. Para reproduzir o cenário com material fictício e CLI simulado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_resume_generation.py`.

### Retomar um currículo após o limite de uso

Se o CLI informar que atingiu o limite de uso durante a geração ou a conferência, a coleta retorna HTTP 503. O primeiro registro da pausa fica em `candidatura.jobs.resume_usage_paused_at`. Quando a franquia voltar, clique em **Buscar vagas** ou chame `POST /api/coletas`. Ao reencontrar a vaga, o fluxo aplica as verificações habituais e, se ela for selecionada, volta à personalização. A versão conferida encerra a pendência e o horário da pausa permanece no histórico.

### Conferir os destinos da candidatura

Em **Destinos autorizados para envio**, informe uma URL HTTP ou HTTPS por linha. A autorização vale para a origem da URL. Uma entrada como `https://carreiras.empresa.example` cobre os caminhos desse host na porta padrão do HTTPS. Outro protocolo, subdomínio ou porta precisa de uma autorização própria.

Para ativar a conferência em um ambiente simulado, configure `create_app` com `application_redirect_reader=read_http_redirect`, de `app.application_navigation`. Depois de conferir o currículo, o fluxo abre o anúncio com GET e consulta a lista persistida antes de abrir cada redirecionamento. Quando uma origem fica fora da lista, **Vagas para analisar** mostra a origem recusada e o link do anúncio. A pendência permanece após reiniciar e reencontrar a vaga.

Para conferir também os campos, configure `create_app` com `application_page_reader=read_http_application_page`, do mesmo módulo. O leitor usa GET no HTML estático do portal simulado. A aplicação identifica os campos pelos rótulos e atributos, consulta **Dados bloqueados** em cada tela e só segue um link `rel="next"` quando os campos e o destino passam nas verificações. Um pedido de CPF, opcional ou obrigatório, interrompe a navegação e aparece em **Vagas para analisar** como `CPF solicitado no formulário`.

O leitor de páginas reconhece o encerramento explícito do portal simulado quando ele responde HTTP 410 com o cabeçalho `X-Job-Status: closed`. A navegação para nessa resposta e o PostgreSQL grava o horário e o motivo em `candidatura.jobs`, nas colunas `application_closed_at` e `application_closed_reason`. Uma nova coleta da mesma vaga preserva esse histórico e mantém a candidatura interrompida.

Em **Respostas a perguntas obrigatórias**, cadastre pares de pergunta e resposta, inclusive para pretensão salarial. Copie o texto do formulário. Na comparação, a aplicação ignora diferenças de maiúsculas e de espaços. Se o portal simulado exibir uma pergunta obrigatória sem resposta cadastrada, a candidatura para naquela tela e **Vagas para analisar** mostra a pergunta. A varredura segue com as outras vagas. Depois de reiniciar ou reencontrar a vaga, a pendência continua no histórico. Com uma resposta cadastrada, a inspeção pode avançar para a próxima tela autorizada.

### Enviar ao portal simulado e conferir o resultado

Em um ambiente simulado, configure `create_app` com `application_page_reader=read_http_application_page` e `application_submitter=submit_simulated_application`, ambos de `app.application_navigation`. O portal apresenta telas de leitura ligadas por `rel="next"` e termina com um formulário `POST` de tipo `multipart/form-data`, com um `action` explícito e um campo de arquivo `curriculo`. O POST reúne as respostas obrigatórias cadastradas para essas telas, identificadas pelo `name` de cada campo, e anexa `curriculo.txt` com o texto das afirmações da versão conferida. O portal simulado confirma o recebimento com HTTP 201 e um valor no cabeçalho `X-Application-Receipt`.

Em `candidatura.jobs`, o registro vincula `application_attempt_id`, `application_resume_version_id` e `application_started_at` antes do POST. Um comprovante recebido preenche `application_receipt` e `application_confirmed_at`. Quando há uma tentativa e esses dois campos estão vazios, a candidatura está sem confirmação. Na próxima varredura, o LangGraph consulta o PostgreSQL durante a triagem e preserva essa tentativa. Se duas varreduras já tiverem selecionado a vaga, o nó de candidatura bloqueia a linha no PostgreSQL e exige `application_attempt_id` vazio antes de registrar a tentativa. Assim, somente a varredura que gravou a tentativa faz o POST. A versão usada pode ser consultada em `candidatura.resume_versions` pelo identificador registrado na tentativa.

Com o banco de teste configurado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_application_navigation.py` para reproduzir a navegação, as pendências e o encerramento e conferir o anexo e o comprovante. Os casos de perda da resposta verificam a tentativa salva e um único POST recebido pelo portal simulado em dois cenários. Um reinicia a aplicação e coleta a mesma vaga. O outro sobrepõe duas varreduras da mesma vaga.

### Consultar o histórico de vagas

Abra **Histórico de vagas** no painel e clique no cargo para consultar a origem, os motivos registrados na triagem e o resultado da candidatura. Quando houver tentativa de envio, a página mostra a versão do currículo vinculada a ela, o identificador da tentativa e o comprovante recebido do portal, se disponível. A página recupera os mesmos dados ao reiniciar a aplicação.

Para se candidatar, configure o perfil, habilite uma fonte integrada e clique em **Buscar vagas**. Em **Histórico de vagas**, abra uma vaga selecionada, use **Baixar currículo conferido (PDF)** e depois **Abrir anúncio**. Revise o PDF, anexe o arquivo e conclua o envio no portal. O resultado desse envio manual fica no portal.

Com o banco de teste configurado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_resume_generation.py -k stay_linked` para verificar a preparação e o download de dois currículos, a abertura do anúncio simulado e a preservação dos PDFs após reiniciar. O cenário usa respostas simuladas do CLI e verifica zero envios ao portal.

Com o banco de teste configurado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_application_navigation.py -k panel_reconstructs`. O cenário gera uma candidatura confirmada, uma vaga aguardando análise por pedido de CPF e uma tentativa sem confirmação. O teste percorre os links do painel depois de reiniciar a aplicação e confere o histórico e os envios recebidos pelo portal simulado após uma nova coleta.

### Agendar a varredura diária

Defina `CANDIDATURA_DAILY_COLLECTION_TIME` no formato `HH:MM` antes de iniciar a API. O horário usa o fuso da máquina. Mantenha a API e o PostgreSQL em execução no minuto escolhido. Para demonstrar o disparo com a fonte simulada, use um horário alguns minutos à frente no mesmo terminal em que configurou `DATABASE_URL`.

```powershell
$env:CANDIDATURA_DAILY_COLLECTION_TIME = (Get-Date).AddMinutes(2).ToString('HH:mm')
.\.venv\Scripts\python.exe -m uvicorn app.simulated_sources:create_simulated_app --factory --host 127.0.0.1 --port 8000
```

No [painel local](http://127.0.0.1:8000/), habilite **Programathor** e salve antes do horário escolhido. Após o disparo, recarregue a página. **Varredura agendada** mostra o horário configurado, o último disparo e seu resultado. Em um banco novo, o resultado da simulação é uma vaga nova e uma pendência por pedido de RG em **Vagas para analisar**.

O PostgreSQL registra um disparo agendado por data local, inclusive quando a API reinicia durante o minuto configurado. Cada disparo usa as fontes habilitadas naquele momento e percorre o fluxo da busca manual. Se a API estiver parada nesse minuto, a próxima execução agendada será no horário do dia seguinte. Para desativar o agendamento, remova a variável antes de reiniciar a API com `Remove-Item Env:CANDIDATURA_DAILY_COLLECTION_TIME`.

Com o banco de teste configurado, `.\.venv\Scripts\python.exe -m pytest tests/test_collection_schedule.py` atravessa dois dias com relógio controlado e confere o painel, o reinício, as fontes consultadas e a preservação da pendência sem envios.

### Coletar vagas de fontes reais

Inicie a API com `uvicorn app.main:app` conforme os comandos acima. No menu, habilite **Remote OK** ou **We Work Remotely**, salve e clique em **Buscar vagas**. Consulte as vagas no **Histórico de vagas** ou a resposta de `POST /api/coletas`. Para interromper as consultas a uma fonte, desmarque-a e salve. A próxima busca usa a configuração atual e o histórico mantém as vagas já registradas.

A coleta usa os feeds públicos e guarda o link do anúncio na fonte. O identificador vem de `id` em Remote OK e de `guid` em We Work Remotely. O RSS fornece empresa e cargo juntos em `title` e informa o vencimento em `expires_at`. O leitor ignora itens cujo vencimento já passou. A descrição é gravada como texto para a triagem e a data armazenada é a da coleta. A modalidade fica sem classificação quando o feed não fornece um campo de modalidade. Se a consulta falhar ou o feed estiver inválido, a busca manual retorna HTTP 502 com o nome da fonte e a execução agendada registra a falha.

Em 4 de dezembro de 2026, a consulta GET retornou 100 anúncios em cada feed. A comparação conferiu identificador, cargo, empresa e link de todos os itens, além do texto de uma descrição por fonte. A reprodução dessas respostas pelo endpoint de coleta gravou 200 vagas em um banco temporário e registrou zero tentativas de envio. As instruções dos dois feeds pedem atribuição à origem e preservação dos links. [Remote OK](https://remoteok.com/faq) · [We Work Remotely](https://weworkremotely.com/remote-job-rss-feed)

- Em Remote OK, a amostra de descrição foi a vaga *Senior Civil/Structural Forensic Engineer*, de J.S. Held LLC, com ID `1138527`. [Anúncio em Remote OK](https://remoteok.com/remote-jobs/remote-senior-civil-structural-forensic-engineer-j-s-held-llc-1138527)
- Em We Work Remotely, a amostra de descrição foi a vaga *Tax Manager - C- Corp (US Clients)*, da BPM, cujo `guid` coincide com o link do anúncio. [Anúncio em We Work Remotely](https://weworkremotely.com/remote-jobs/bpm-tax-manager-c-corp-us-clients)

| Fonte | Evidência da avaliação em 4 de dezembro de 2026 |
| --- | --- |
| LinkedIn Jobs | A busca é feita no LinkedIn e a candidatura pode seguir pelo Easy Apply ou pelo site da empresa. O LinkedIn restringe a extração automatizada. [Ajuda para candidaturas](https://www.linkedin.com/help/lms/answer/a512388) · [Regras de automação](https://www.linkedin.com/help/linkedin/answer/a1341387) |
| Programathor | O mural inclui vagas próprias e externas. O código de conduta proíbe o uso de robôs para coletar dados. [Mural](https://programathor.com.br/jobs) · [Código de conduta](https://programathor.com.br/conduct) |
| GeekHunter | O suporte descreve a candidatura pelo mural da plataforma. A consulta à documentação pública não identificou um feed de vagas para integração. [Ajuda para candidaturas](https://suporte.geekhunter.com.br/support/solutions/articles/9000146331-como-me-candidatar-a-uma-vaga-) |
| Gupy | A busca é pública no portal e a candidatura segue pela página de carreira da empresa na Gupy. A API de vagas documentada requer token de cliente Premium ou Enterprise. [Portal de vagas](https://portal.gupy.io/) · [API de páginas de carreira](https://developers.gupy.io/docs/fluxo-de-pagina-de-carreiras) · [Autenticação](https://developers.gupy.io/reference/authentication) |
| Indeed | A candidatura pode acontecer no Indeed ou em um site externo. Os termos condicionam o acesso automatizado à permissão expressa ou à autorização limitada de rastreamento descrita no `robots.txt`. A coleta para o projeto ficou sem uma via de acesso verificada. [Ajuda para candidaturas](https://www.indeed.com/career-advice/finding-a-job/easily-apply-for-jobs-on-indeed) · [Termos](https://www.indeed.com/legal?hl=en) |
| APinfo | O portal documenta a pesquisa de vagas por código e a candidatura pelo anúncio. A consulta à documentação pública não identificou um feed de vagas para integração. [Ajuda da APinfo](https://www.apinfo.com/apinfo/inc/faqp.cfm) |
| Trampos | O suporte orienta a busca no mural e o envio pelo formulário. Há anúncios que encaminham à Gupy. A consulta à documentação pública não identificou um feed de vagas para integração. [Ajuda para candidaturas](https://ajuda.trampos.co/hc/pt-br/articles/235740768-Como-eu-me-candidato-%C3%A0s-vagas) · [Integração Gupy](https://ajuda.trampos.co/hc/pt-br/articles/40834642774683-ATS-Gupy) |
| TechJobs | O agregador orienta a candidatura na fonte original. A consulta ao site público não identificou uma interface documentada de coleta. [TechJobs](https://mytechjobs.com.br/) |
| Wellfound | A candidatura documentada começa na conta do candidato. Os termos restringem a extração de conteúdo fora das permissões previstas. [Ajuda para candidaturas](https://help.wellfound.com/article/707-how-to-start-applying-to-jobs) · [Termos](https://wellfound.com/terms) |
| Remote OK | Coleta integrada pela API JSON pública. O link leva à página original da vaga em Remote OK. [API JSON](https://remoteok.com/api) |
| We Work Remotely | Coleta integrada pelo RSS público. O link leva à página original da vaga em We Work Remotely. [Feed RSS](https://weworkremotely.com/remote-jobs.rss) |
| Revelo | O site orienta o candidato a cadastrar perfil para receber oportunidades. O feed documentado atende empresas interessadas em candidatos. A consulta à documentação pública não identificou um feed de vagas para integração. [Portal do candidato](https://www.revelo.com.br/) · [Feed de talentos](https://jobs.revelo.com.br/parceiros/feed-de-talentos) |

Com o banco de teste configurado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_public_sources.py`. Os testes usam anúncios fictícios e verificam a gravação dos campos, a identidade das vagas após reiniciar, a desativação de cada fonte, a exclusão de um item vencido e o efeito de uma falha do feed. A verificação dos portais reais desta etapa cobriu a leitura dos feeds.

## Teste de integração

Com o ambiente virtual criado e o PostgreSQL ativo, configure `TEST_DATABASE_URL` para o banco de manutenção `postgres` da instância local de teste. O usuário precisa ter permissão para criar bancos. A suíte cria e remove um banco temporário próprio.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:PGPASSWORD = Read-Host 'Senha do PostgreSQL de teste' -MaskInput
$env:TEST_DATABASE_URL = 'postgresql://postgres@127.0.0.1:55432/postgres'
.\.venv\Scripts\python.exe -m pytest
```

A suíte verifica a inicialização em banco vazio, as migrações, a coleta nas fontes habilitadas e a triagem de anúncios fictícios. O teste do painel abre a vaga no portal simulado e verifica que há uma única pendência e zero tentativas de envio após reiniciar e coletar novamente. Os testes do adaptador substituem o processo do Codex CLI e rodam sem banco, rede ou consumo de franquia.

Ao terminar, encerre o Uvicorn com `Ctrl+C`. Se tiver iniciado a instância isolada, execute `pg_ctl -D $dados -m fast -w stop` no terminal em que definiu `$dados`.

## Adaptador do Codex CLI

`app.codex_cli.run_codex` localiza o executável oficial no `PATH`, verifica o login pelo ChatGPT e envia a tarefa pela entrada padrão do `codex exec`. O chamador fornece o modelo Pydantic que define o esquema do resultado. O adaptador valida o arquivo com a resposta final e interrompe a chamada com `CodexCliError` se o processo falhar ou a resposta for inválida.

Para repetir o ensaio da etapa 07, autentique o CLI pelo ChatGPT e confirme, em **Uso**, que há franquia incluída disponível e que o saldo de créditos extras está zerado. Execute o exemplo no PowerShell, a partir da raiz do projeto.

```powershell
@'
from pydantic import BaseModel, ConfigDict

from app.codex_cli import run_codex

class Evidencia(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cargo: str
    evidencia: str

resposta = run_codex(
    "Vaga fictícia: Pessoa desenvolvedora Python. "
    "Perfil fictício: Desenvolveu uma API em Python. "
    "Copie o cargo no campo cargo e a frase do perfil que cita Python no campo evidencia. "
    "Responda somente com o objeto do esquema fornecido. Use apenas os dados deste pedido.",
    Evidencia,
)
assert resposta == Evidencia(
    cargo="Pessoa desenvolvedora Python",
    evidencia="Desenvolveu uma API em Python.",
)
print(resposta.model_dump_json())
'@ | .\.venv\Scripts\python.exe -
```

Em 3 de dezembro de 2026, o ensaio pelo adaptador com o CLI oficial `0.173.0-alpha.4.1` retornou os dois campos esperados. A consulta de uso indicou franquia disponível e saldo extra zero.

A etapa 11 testa a pausa e a retomada após reinício com o CLI simulado, PostgreSQL local e zero envios ao portal simulado. O evento usado na simulação segue o código-fonte da versão instalada. A confirmação de esgotamento no CLI oficial com saldo extra zero segue pendente. [Eventos de falha do Codex CLI 0.173.0-alpha.4.1](https://raw.githubusercontent.com/openai/codex/rust-v0.173.0-alpha.4.1/codex-rs/exec/src/event_processor_with_jsonl_output.rs#L521-L540)

A proteção do saldo pago também aguarda evidência própria. Segundo a documentação da OpenAI, o Codex pode usar créditos automaticamente depois que a franquia termina. O uso automático da aplicação em conta com saldo pago aguarda uma proteção verificável. [Regras de créditos do ChatGPT](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans)

## Checagem de Python no Codex

No Windows, abra o Codex CLI a partir do repositório com `git` e Python 3.12 ou mais recente disponíveis no `PATH`. Se usar o ambiente virtual, ative-o antes com `.\.venv\Scripts\Activate.ps1` na raiz. Execute `/hooks`, inspecione a configuração em `.codex/hooks.json` e confirme a confiança no hook do projeto.

Após `apply_patch`, o `PostToolUse` localiza `scripts/check_python_patch.py` na raiz do Git e o executa com Python. O script lê os cabeçalhos do patch e compila em memória os arquivos `.py` afetados que ainda existem. A checagem roda uma vez por patch com Python e devolve ao Codex os erros encontrados. Edições apenas de Markdown não compilam arquivos. A checagem usa somente a biblioteca padrão, sem carregar a aplicação ou gerar arquivos `.pyc`.

Para conferir o hook em uma cópia de teste, peça ao Codex para criar `exemplo.py` com `def exemplo(` via `apply_patch`. O retorno deve mostrar `SyntaxError`. Corrija para `def exemplo():` com `pass` no corpo e confira a mensagem de sucesso. Depois edite apenas um `.md` e confira a ausência de mensagem da checagem.

## Skill LangChain para o fluxo LangGraph

A etapa 03A adota a skill `langchain-build-agent` na revisão `9002566fcf20fb3df65f42da4d316f5643f71c9e`. [Skill oficial da LangChain na revisão adotada](https://github.com/langchain-ai/langchain-skills/tree/9002566fcf20fb3df65f42da4d316f5643f71c9e/skills/langchain-build-agent)

Em outra cópia, peça ao Codex para usar `$skill-installer` com o repositório `langchain-ai/langchain-skills`, a revisão indicada e o projeto como destino.

Abra uma nova sessão do Codex na raiz e invoque `$langchain-build-agent`. Consulte a skill na etapa 04 e volte a usá-la nas etapas 11 e 16. Para revisar a retomada, use dois casos fictícios.

- **Currículo interrompido (etapa 11, RNF02).** Após reiniciar, a mesma vaga deve conservar a personalização pendente e poder retomá-la quando houver franquia. Enquanto estiver pendente, o portal simulado deve registrar zero tentativas.
- **Envio sem confirmação (etapa 16, RF07 e RNF02).** Se o portal simulado recebeu a candidatura e a conexão caiu antes de responder, o histórico deve preservar a tentativa sem confirmação após reiniciar e reencontrar a vaga. O portal deve continuar com exatamente uma tentativa recebida.

## Fluxo planejado

1. **Coletar vagas abertas** nas fontes habilitadas e registrar a origem de cada oportunidade.
2. **Selecionar vagas por aderência**, aplicando primeiro as restrições obrigatórias e depois as preferências e evidências do perfil.
3. **Adaptar e conferir o currículo**, vinculando cada afirmação às experiências ou aos projetos fornecidos pelo mantenedor.
4. **Enviar e registrar o resultado.** A aplicação verificará cada destino externo antes de preencher dados. Pedidos de CPF, RG ou outro dado bloqueado, inclusive em campos opcionais, e redirecionamentos para destinos externos sem autorização levarão a vaga para **Vagas para analisar**. O histórico distinguirá envios confirmados de tentativas sem confirmação, que impedirão o reenvio automático.

Os critérios de seleção para o perfil real ainda dependem de decisão do mantenedor.

## Arquitetura

| Componente | Papel no projeto |
| --- | --- |
| Python, FastAPI e Uvicorn | Executam a API local. |
| PostgreSQL e Psycopg | Inicializam o esquema e armazenam configurações, vagas, resultados da triagem e versões dos currículos. |
| pytest | Verifica a inicialização, as migrações, a persistência das configurações, a coleta e a triagem simulada com PostgreSQL local. |
| LangGraph e Pydantic | Coordenam a coleta, a triagem e a geração de currículos e validam a estrutura dos dados. |
| Codex CLI | O adaptador envia tarefas estruturadas para a triagem por aderência e a personalização do currículo, com login pelo ChatGPT. |

O escopo detalhado, os critérios de aceite e a ordem das entregas são mantidos localmente em `docs/escopo.md`, `docs/requisitos.md` e `docs/roteiro-de-implementacao.md`.
