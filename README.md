# Busca e recomendação de vagas

Projeto pessoal que busca vagas em portais e recomenda as que atendem à condição de seleção definida para o perfil. No painel, você pode **Descartar**, **Gerar currículo personalizado** ou **Marcar como candidatura concluída**. Você realiza a candidatura diretamente no portal.

## Estado do projeto

O backend FastAPI inicia localmente e prepara o esquema do PostgreSQL. A busca manual consulta **Remote OK** e **We Work Remotely** quando essas fontes estão habilitadas. Depois de salvar o perfil no painel, **Vagas recomendadas** mostra as vagas aderentes, suas justificativas e os links de origem.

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
{"status":"ok","schema_version":19}
```

A documentação interativa está em [Swagger UI](http://127.0.0.1:8000/docs) enquanto a API estiver ativa.

### Configurar o perfil e buscar vagas

No [painel local](http://127.0.0.1:8000/#perfil), anexe um ou mais currículos em PDF com texto selecionável, de até 10 MB por arquivo. O perfil guarda no PostgreSQL o nome e o texto extraído de cada PDF. O link para portfólio é opcional e fica disponível para consulta pelo painel. A avaliação por aderência e a personalização usam os trechos extraídos dos currículos.

A regra padrão é **Recomendar quando os currículos demonstrarem experiência com os requisitos técnicos obrigatórios da vaga**. Edite **Regra para recomendar vagas** se quiser aplicar outra condição e clique em **Salvar perfil**. Para substituir um currículo, marque-o para remoção, escolha o novo arquivo e salve.

Em **Configurações**, habilite **Remote OK** ou **We Work Remotely**. Marque os critérios que deseja aplicar. **Trabalho remoto** aparece nas duas listas. Você pode acrescentar e remover itens em **Condições obrigatórias** e **Preferências de classificação**. Clique em **Salvar configurações** para gravar as opções.

Escolha **Últimas 24 horas**, **Últimos 7 dias** ou **Últimos 15 dias** em **Período de publicação**. O padrão é **Últimos 7 dias**. A busca usa a data informada pelo portal e conta o período a partir da hora em que começa. Os anúncios fora do período ou sem data verificável ficam fora dos resultados. O histórico conserva as vagas já registradas.

Com o perfil salvo, clique em **Buscar vagas**. Antes de consultar os feeds, a aplicação prepara o foco da busca com a regra de recomendação e trechos dos currículos. A próxima busca reutiliza essa preparação até que a regra ou os currículos mudem. **Vagas para analisar** apresenta vagas com aderência demonstrada e uma condição obrigatória pendente. As vagas com aderência indeterminada aparecem no histórico com a justificativa. Entre as vagas recomendadas, a ordem considera as preferências atendidas. Nas chamadas diretas à API, uma busca sem perfil salvo retorna HTTP 409.

Conecte a conta em **Configurações → Conta Codex** para usar a avaliação e gerar currículos. Para reproduzir o cadastro, a busca e a retomada com dados fictícios, configure o banco de teste e execute `.\.venv\Scripts\python.exe -m pytest tests/test_candidate_profile.py`.

### Conectar a conta do ChatGPT pelo painel

Instale o Codex CLI oficial na mesma máquina em que o sistema roda e deixe o executável no `PATH` usado pela aplicação. No Windows, ele precisa estar disponível como `codex.exe`. [Instalação do Codex CLI](https://learn.chatgpt.com/docs/codex/cli#install-codex)

No [painel local](http://127.0.0.1:8000/#conta-codex), clique em **Conectar conta do ChatGPT** e conclua o login na página oficial. Caso a aba não abra automaticamente, use **Continuar no ChatGPT (nova aba)**. O painel exibe **Conta conectada** quando o CLI confirma o login. O Codex guarda as credenciais no armazenamento do usuário que executa a aplicação. [Autenticação do Codex](https://learn.chatgpt.com/docs/auth#sign-in-with-chatgpt)

A conexão identifica o login. A verificação de franquia incluída e créditos ocorre antes de cada tarefa de IA, conforme o [adaptador do Codex CLI](#adaptador-do-codex-cli).

### Decidir o que fazer com uma vaga recomendada

Em **Vagas recomendadas**, o painel mostra o cargo, a empresa, a fonte e a justificativa. Use **Abrir candidatura** quando houver link direto fornecido pela fonte. **Abrir anúncio** leva à página da vaga. Clique no cargo para ler a descrição e acessar as ações.

- **Descartar** registra a decisão no histórico e retira a vaga das recomendações.
- **Gerar currículo personalizado** solicita um currículo para aquela vaga. Depois da conferência, o painel oferece **Baixar currículo conferido (PDF)**.
- **Marcar como candidatura concluída** registra que você concluiu a candidatura no portal. A geração do currículo é opcional.

Vagas descartadas ou marcadas como concluídas saem das recomendações, inclusive após reiniciar e reencontrá-las na fonte. **Histórico de vagas** mantém as decisões registradas e os PDFs já gerados.

### Consultar a versão do currículo

Quando você solicita a geração, o Codex CLI usa a descrição da vaga e os trechos em `ProfileScreening.evidence`. A aplicação exige um trecho para cada afirmação e grava a versão depois que a conferência de fidelidade passa.

A consulta `GET /api/curriculos?source=Programathor&external_id=id-da-vaga` retorna `version_id`, as afirmações com suas evidências e `fidelity_checked`. Quando ainda não há versão, retorna HTTP 404. Versões antigas que aguardam conferência mantêm seu identificador e passam pela conferência ao solicitar geração.

O detalhe da vaga mostra o trecho citado para cada afirmação. Se a checagem de uso pausar a geração ou a conferência, a solicitação retorna HTTP 503 e a primeira pausa aparece no histórico da vaga. Quando a conta voltar a atender às condições de uso, use **Gerar currículo personalizado** na mesma vaga para tentar novamente.

Com o banco de teste configurado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_resume_generation.py` para reproduzir as ações, a conferência, a pausa e a retomada com o CLI e o portal simulados.

### Coletar vagas de fontes reais

Inicie a API com `uvicorn app.main:app` conforme os comandos acima. Com o perfil salvo, habilite **Remote OK** ou **We Work Remotely**, salve e clique em **Buscar vagas**. Consulte as vagas no **Histórico de vagas** ou a resposta de `POST /api/coletas`. Para interromper as consultas a uma fonte, desmarque-a e salve. A próxima busca usa a configuração atual e o histórico mantém as vagas já registradas.

A coleta usa os feeds públicos e guarda o link do anúncio na fonte. Em Remote OK, aproveita também o campo `apply_url` quando ele oferece uma URL válida distinta da página do anúncio. O identificador vem de `id` em Remote OK e de `guid` em We Work Remotely. A data de publicação vem de `date` no Remote OK e de `pubDate` no RSS, e fica registrada separadamente da primeira coleta. O RSS fornece empresa e cargo juntos em `title` e informa o vencimento em `expires_at`. As vagas vencidas ficam fora da triagem e das recomendações e permanecem no histórico se já tiverem sido coletadas. A descrição é gravada como texto e pode indicar a modalidade por uma declaração explícita, como “Trabalho 100% remoto”. Se a consulta falhar ou o feed estiver inválido, a busca retorna HTTP 502 com o nome da fonte.

Em 4 de dezembro de 2026, a consulta GET retornou 100 anúncios em cada feed. A comparação conferiu identificador, cargo, empresa e link de todos os itens, além do texto de uma descrição por fonte. A reprodução dessas respostas pelo endpoint de coleta gravou 200 vagas em um banco temporário e registrou zero tentativas de envio. As instruções dos dois feeds pedem atribuição à origem e preservação dos links. [Remote OK](https://remoteok.com/faq) · [We Work Remotely](https://weworkremotely.com/remote-job-rss-feed)

- Em Remote OK, a amostra de descrição foi a vaga *Senior Civil/Structural Forensic Engineer*, de J.S. Held LLC, com ID `1138527`. [Anúncio em Remote OK](https://remoteok.com/remote-jobs/remote-senior-civil-structural-forensic-engineer-j-s-held-llc-1138527)
- Em We Work Remotely, a amostra de descrição foi a vaga *Tax Manager - C- Corp (US Clients)*, da BPM, cujo `guid` coincide com o link do anúncio. [Anúncio em We Work Remotely](https://weworkremotely.com/remote-jobs/bpm-tax-manager-c-corp-us-clients)

| Fonte | Resultado da avaliação de coleta em 4 de dezembro de 2026 |
| --- | --- |
| LinkedIn Jobs | O LinkedIn restringe a extração automatizada. [Regras de automação](https://www.linkedin.com/help/linkedin/answer/a1341387) |
| Programathor | O mural inclui vagas próprias e externas. O código de conduta proíbe o uso de robôs para coletar dados. [Mural](https://programathor.com.br/jobs) · [Código de conduta](https://programathor.com.br/conduct) |
| GeekHunter | Acesso a um feed de vagas sem confirmação na documentação consultada. |
| Gupy | A busca é pública no portal. A API de vagas documentada requer token de cliente Premium ou Enterprise. [Portal de vagas](https://portal.gupy.io/) · [API de páginas de carreira](https://developers.gupy.io/docs/fluxo-de-pagina-de-carreiras) · [Autenticação](https://developers.gupy.io/reference/authentication) |
| Indeed | Os termos condicionam o acesso automatizado à permissão expressa ou à autorização limitada de rastreamento descrita no `robots.txt`. A coleta para o projeto ficou sem uma via de acesso verificada. [Termos](https://www.indeed.com/legal?hl=en) |
| APinfo | O portal documenta a pesquisa de vagas por código. Acesso a um feed de vagas sem confirmação. [Ajuda da APinfo](https://www.apinfo.com/apinfo/inc/faqp.cfm) |
| Trampos | Acesso a um feed de vagas sem confirmação na documentação consultada. |
| TechJobs | Acesso a uma interface de coleta sem confirmação no agregador. [TechJobs](https://mytechjobs.com.br/) |
| Wellfound | Os termos restringem a extração de conteúdo fora das permissões previstas. [Termos](https://wellfound.com/terms) |
| Remote OK | Coleta integrada pela API JSON pública. O link leva à página original da vaga em Remote OK. [API JSON](https://remoteok.com/api) |
| We Work Remotely | Coleta integrada pelo RSS público. O link leva à página original da vaga em We Work Remotely. [Feed RSS](https://weworkremotely.com/remote-jobs.rss) |
| Revelo | O feed documentado fornece dados de talentos a empresas. Acesso a um feed de vagas sem confirmação. [Feed de talentos](https://jobs.revelo.com.br/parceiros/feed-de-talentos) |

Com o banco de teste configurado, execute `.\.venv\Scripts\python.exe -m pytest tests/test_public_sources.py`. Os testes usam anúncios fictícios e verificam a gravação dos campos, a identidade das vagas após reiniciar, a desativação de cada fonte, a exclusão de um item vencido e o efeito de uma falha do feed. A verificação dos portais reais desta etapa cobriu a leitura dos feeds.

## Teste de integração

Com o ambiente virtual criado e o PostgreSQL ativo, configure `TEST_DATABASE_URL` para o banco de manutenção `postgres` da instância local de teste. O usuário precisa ter permissão para criar bancos. A suíte cria e remove um banco temporário próprio.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:PGPASSWORD = Read-Host 'Senha do PostgreSQL de teste' -MaskInput
$env:TEST_DATABASE_URL = 'postgresql://postgres@127.0.0.1:55432/postgres'
.\.venv\Scripts\python.exe -m pytest
```

A suíte verifica a inicialização em banco vazio, as migrações, a coleta nas fontes habilitadas e a triagem de anúncios fictícios. Os testes do painel verificam recomendações, links, geração sob demanda e decisões manuais após reinício e nova coleta. O portal simulado registra zero envios da aplicação. Os testes do adaptador substituem o processo do Codex CLI e rodam sem banco, rede ou consumo de franquia.

Ao terminar, encerre o Uvicorn com `Ctrl+C`. Se tiver iniciado a instância isolada, execute `pg_ctl -D $dados -m fast -w stop` no terminal em que definiu `$dados`.

## Adaptador do Codex CLI

`/api/codex` consulta a instalação e o login. **Conectar conta do ChatGPT** inicia o fluxo gerenciado do Codex App Server. A aplicação mantém o processo local aberto enquanto o usuário autentica e acompanha o resultado. [Login do App Server pelo navegador](https://learn.chatgpt.com/docs/app-server#3-log-in-with-chatgpt-browser-flow)

`app.codex_cli.run_codex` localiza o executável oficial no `PATH` e verifica o login pelo ChatGPT. Antes de cada tarefa de preparação do perfil, triagem, geração ou conferência, consulta `account/rateLimits/read` pelo Codex App Server. A tarefa só segue para `codex exec` quando `ordinaryUsageAllowed` confirma franquia disponível e o serviço confirma ausência de créditos utilizáveis. Saldo disponível, resposta ausente ou dados inconclusivos deixam a tarefa pendente. [Protocolo do Codex CLI 0.173.0-alpha.4.1](https://github.com/openai/codex/blob/rust-v0.173.0-alpha.4.1/codex-rs/app-server-protocol/schema/json/v2/GetAccountRateLimitsResponse.json)

O chamador fornece o modelo Pydantic que define o esquema do resultado. O adaptador envia a tarefa pela entrada padrão e valida o arquivo com a resposta final. Se o processo falhar ou a resposta for inválida, o adaptador interrompe a chamada.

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

Em 3 de dezembro de 2026, o ensaio pelo adaptador com o CLI oficial `0.173.0-alpha.4.1` retornou os dois campos esperados com franquia disponível e saldo extra zero. Em 4 de dezembro de 2026, a consulta de leitura implementada no adaptador também confirmou franquia disponível e ausência de créditos utilizáveis no CLI oficial, sem iniciar `codex exec`.

**Pausa da aplicação.** Com o CLI simulado, a tarefa fica pendente quando a consulta indica franquia indisponível ou quando o CLI informa esgotamento durante geração ou conferência. Os testes confirmam retomada após reinício, histórico preservado e zero envios ao portal simulado. A resposta do CLI oficial com a franquia efetivamente esgotada e saldo extra zero segue pendente de observação. [Eventos de falha do Codex CLI 0.173.0-alpha.4.1](https://raw.githubusercontent.com/openai/codex/rust-v0.173.0-alpha.4.1/codex-rs/exec/src/event_processor_with_jsonl_output.rs#L521-L540)

**Proteção do saldo pago.** Os testes simulados verificam que um saldo disponível bloqueia `codex exec` antes de enviar a tarefa, inclusive quando o saldo aparece entre a geração e a conferência. A consulta retrata o momento em que foi feita. Se créditos forem acrescentados depois da leitura ou durante a tarefa, a proteção dependerá de um bloqueio no serviço, pois o Codex pode recorrer automaticamente ao saldo após a franquia. O uso automático de uma conta com créditos permanece pendente de aceite. [Regras de créditos do ChatGPT](https://help.openai.com/en/articles/12642688-using-credits-for-flexible-usage-in-chatgpt-personal-plans)

## Checagem de Python no Codex

No Windows, abra o Codex CLI a partir do repositório com `git` e Python 3.12 ou mais recente disponíveis no `PATH`. Se usar o ambiente virtual, ative-o antes com `.\.venv\Scripts\Activate.ps1` na raiz. Execute `/hooks`, inspecione a configuração em `.codex/hooks.json` e confirme a confiança no hook do projeto.

Após `apply_patch`, o `PostToolUse` localiza `scripts/check_python_patch.py` na raiz do Git e o executa com Python. O script lê os cabeçalhos do patch e compila em memória os arquivos `.py` afetados que ainda existem. A checagem roda uma vez por patch com Python e devolve ao Codex os erros encontrados. Edições apenas de Markdown não compilam arquivos. A checagem usa somente a biblioteca padrão, sem carregar a aplicação ou gerar arquivos `.pyc`.

Para conferir o hook em uma cópia de teste, peça ao Codex para criar `exemplo.py` com `def exemplo(` via `apply_patch`. O retorno deve mostrar `SyntaxError`. Corrija para `def exemplo():` com `pass` no corpo e confira a mensagem de sucesso. Depois edite apenas um `.md` e confira a ausência de mensagem da checagem.

## Skill LangChain para o fluxo LangGraph

A etapa 03A adota a skill `langchain-build-agent` na revisão `9002566fcf20fb3df65f42da4d316f5643f71c9e`. [Skill oficial da LangChain na revisão adotada](https://github.com/langchain-ai/langchain-skills/tree/9002566fcf20fb3df65f42da4d316f5643f71c9e/skills/langchain-build-agent)

Em outra cópia, peça ao Codex para usar `$skill-installer` com o repositório `langchain-ai/langchain-skills`, a revisão indicada e o projeto como destino.

Abra uma nova sessão do Codex na raiz e invoque $langchain-build-agent. O LangGraph coordena coleta e triagem. A geração sob demanda reutiliza o registro de pausa no PostgreSQL para permitir nova solicitação do mesmo currículo.

## Arquitetura

| Componente | Papel no projeto |
| --- | --- |
| Python, FastAPI e Uvicorn | Executam a API local. |
| PostgreSQL e Psycopg | Inicializam o esquema e armazenam configurações, vagas, resultados da triagem e versões dos currículos. |
| pytest | Verifica a inicialização, as migrações, a persistência das configurações, a coleta e a triagem simulada com PostgreSQL local. |
| LangGraph e Pydantic | Coordenam a coleta e a triagem e validam a estrutura dos dados e dos currículos. |
| Codex CLI | O adaptador envia tarefas estruturadas para a triagem por aderência e a personalização do currículo, com login pelo ChatGPT. |

O escopo detalhado, os critérios de aceite e a ordem das entregas são mantidos localmente em `docs/escopo.md`, `docs/requisitos.md` e `docs/roteiro-de-implementacao.md`.
