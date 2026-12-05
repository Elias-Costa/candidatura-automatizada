# Candidatura automatizada

Projeto pessoal para buscar vagas diariamente e recomendar oportunidades de alto potencial com base no perfil e nas preferências do mantenedor. O painel mostra a justificativa e os links de cada vaga, oferece currículo personalizado sob demanda e registra as decisões do mantenedor.

## Estado do projeto

O backend FastAPI inicia localmente e prepara o esquema do PostgreSQL. A aplicação coleta vagas de Remote OK e We Work Remotely em buscas manuais ou agendadas. Com o perfil configurado, o fluxo avalia a aderência e apresenta as vagas em **Vagas recomendadas**. O mantenedor se candidata diretamente no portal e acompanha suas decisões no painel.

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
{"status":"ok","schema_version":16}
```

A documentação interativa está em [Swagger UI](http://127.0.0.1:8000/docs) enquanto a API estiver ativa.

### Configurar pelo menu

Abra [Configurações](http://127.0.0.1:8000/) com a aplicação em execução. Em uma instalação nova, as 12 fontes de busca começam desmarcadas e as listas de condições e preferências começam vazias.

Marque as fontes que deseja consultar e informe um item por linha nos campos de texto. Use **Salvar configurações** para gravar as escolhas. O menu recupera os valores após reiniciar a aplicação.

Marque **Filtrar anúncios que pedem dados bloqueados** se quiser encaminhar esses anúncios para **Vagas para analisar**. O filtro começa desligado, inclusive ao atualizar uma instalação anterior. Instalações novas trazem RG e CPF na lista editável. A atualização preserva a lista já salva.

### Demonstrar a coleta manual

Para demonstrar o fluxo desde a fila vazia, aponte `DATABASE_URL` para um banco local novo e inicie a aplicação com a fonte Programathor simulada.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.simulated_sources:create_simulated_app --factory --host 127.0.0.1 --port 8000
```

Habilite **Programathor**, marque **Filtrar anúncios que pedem dados bloqueados** e salve. Clique em **Buscar vagas** e abra [Vagas para analisar](http://127.0.0.1:8000/#vagas-para-analisar). A seção exibe o cargo, a empresa e o motivo da pendência. Clique no cargo para abrir a vaga no portal simulado. Reinicie a aplicação com o mesmo banco e busque novamente para verificar que a vaga continua aparecendo uma única vez.

Para consultar o resultado da coleta pela API, use o comando abaixo.

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/coletas | ConvertTo-Json -Depth 4
```

A resposta lista as fontes consultadas, as vagas recém-registradas e as recomendações da varredura em `recommended_jobs`. A simulação retorna uma vaga fictícia com cargo, empresa, descrição, origem, link e data da coleta. Em uma nova busca no mesmo banco, a fonte é consultada novamente e a vaga já registrada fica fora da lista de novas vagas. A demonstração usa dados em memória e grava o resultado no PostgreSQL local.

A vaga fictícia pede RG. Com o filtro ligado, o PostgreSQL grava `awaiting_review` e identifica o documento pedido. Desmarque o filtro, salve e busque novamente. Ao reencontrar a mesma vaga, a coleta reavalia a pendência. O anúncio sai de **Vagas para analisar** e aparece em `eligible_jobs` na resposta da API se atender às condições obrigatórias. Com um perfil configurado, a recomendação depende da avaliação de aderência.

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

A condição de seleção configurada determina quais vagas elegíveis têm alto potencial. A decisão, o motivo e os trechos citados ficam em `candidatura.profile_assessments`, associados à vaga por `source` e `external_id`. Vagas encaminhadas para análise aparecem no painel e preservam a pendência nas próximas buscas. Testes e integrações Python também podem fornecer `ProfileScreening` diretamente para `create_app`.

Com o banco de teste configurado como descrito abaixo, execute `.\.venv\Scripts\python.exe -m pytest tests/test_profile_screening.py`. Os testes percorrem a aplicação com vagas, perfil e respostas fictícios, incluindo a exclusão do regime híbrido antes do CLI.

### Analisar uma vaga e registrar a candidatura

Em **Vagas recomendadas**, o painel mostra o cargo, a empresa, a fonte e a justificativa. Use **Abrir candidatura** quando houver link direto fornecido pela fonte. **Abrir anúncio** leva à página da vaga. Clique no cargo para ler a descrição e acessar as ações.

- **Descartar** registra a decisão no histórico e retira a vaga das recomendações.
- **Gerar currículo personalizado** solicita um currículo para aquela vaga. Depois da conferência, o painel oferece **Baixar currículo conferido (PDF)**.
- **Marcar como candidatura concluída** registra que você concluiu a candidatura no portal. A geração do currículo é opcional.

A busca termina na recomendação. Login, formulário e envio acontecem no portal, sob controle do mantenedor. A lista de recomendações exclui vagas descartadas ou concluídas, inclusive após reiniciar e reencontrá-las na fonte. **Histórico de vagas** mantém as duas decisões e os PDFs já gerados.

### Consultar a versão do currículo

Quando você solicita a geração, o Codex CLI usa a descrição da vaga e os trechos em `ProfileScreening.evidence`. A aplicação exige um trecho para cada afirmação e grava a versão depois que a conferência de fidelidade passa.

A consulta `GET /api/curriculos?source=Programathor&external_id=id-da-vaga` retorna `version_id`, as afirmações com suas evidências e `fidelity_checked`. Quando ainda não há versão, retorna HTTP 404. Versões antigas que aguardam conferência mantêm seu identificador e passam pela conferência ao solicitar geração.

Se a checagem de uso pausar a geração ou a conferência, a solicitação retorna HTTP 503. A primeira pausa fica registrada no PostgreSQL. Quando a conta voltar a atender às condições de uso, use **Gerar currículo personalizado** na mesma vaga para tentar novamente.

Com o banco de teste configurado, execute `.\\.venv\\Scripts\\python.exe -m pytest tests/test_resume_generation.py` para reproduzir as ações, a conferência, a pausa e a retomada com o CLI e o portal simulados.

### Agendar a varredura diária

Defina `CANDIDATURA_DAILY_COLLECTION_TIME` no formato `HH:MM` antes de iniciar a API. O horário usa o fuso da máquina. Mantenha a API e o PostgreSQL em execução no minuto escolhido. Para demonstrar o disparo com a fonte simulada, use um horário alguns minutos à frente no mesmo terminal em que configurou `DATABASE_URL`.

```powershell
$env:CANDIDATURA_DAILY_COLLECTION_TIME = (Get-Date).AddMinutes(2).ToString('HH:mm')
.\.venv\Scripts\python.exe -m uvicorn app.simulated_sources:create_simulated_app --factory --host 127.0.0.1 --port 8000
```

No [painel local](http://127.0.0.1:8000/), habilite **Programathor**, marque **Filtrar anúncios que pedem dados bloqueados** e salve antes do horário escolhido. Após o disparo, recarregue a página. **Varredura agendada** mostra o horário configurado, o último disparo e seu resultado. Em um banco novo, o resultado da simulação é uma vaga nova e uma pendência por pedido de RG em **Vagas para analisar**.

O PostgreSQL registra um disparo agendado por data local, inclusive quando a API reinicia durante o minuto configurado. Cada disparo usa as fontes habilitadas naquele momento e percorre o fluxo da busca manual. Se a API estiver parada nesse minuto, a próxima execução agendada será no horário do dia seguinte. Para desativar o agendamento, remova a variável antes de reiniciar a API com `Remove-Item Env:CANDIDATURA_DAILY_COLLECTION_TIME`.

Com o banco de teste configurado, `.\.venv\Scripts\python.exe -m pytest tests/test_collection_schedule.py` atravessa dois dias com relógio controlado e confere o painel, o reinício, as fontes consultadas e a preservação da pendência sem envios.

### Coletar vagas de fontes reais

Inicie a API com `uvicorn app.main:app` conforme os comandos acima. No menu, habilite **Remote OK** ou **We Work Remotely**, salve e clique em **Buscar vagas**. Consulte as vagas no **Histórico de vagas** ou a resposta de `POST /api/coletas`. Para interromper as consultas a uma fonte, desmarque-a e salve. A próxima busca usa a configuração atual e o histórico mantém as vagas já registradas.

A coleta usa os feeds públicos e guarda o link do anúncio na fonte. Em Remote OK, aproveita também o campo `apply_url` quando ele oferece uma URL válida distinta da página do anúncio. O identificador vem de `id` em Remote OK e de `guid` em We Work Remotely. O RSS fornece empresa e cargo juntos em `title` e informa o vencimento em `expires_at`. O leitor ignora itens cujo vencimento já passou. A descrição é gravada como texto para a triagem e a data armazenada é a da coleta. A modalidade fica sem classificação quando o feed não fornece um campo de modalidade. Se a consulta falhar ou o feed estiver inválido, a busca manual retorna HTTP 502 com o nome da fonte e a execução agendada registra a falha.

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

A suíte verifica a inicialização em banco vazio, as migrações, a coleta nas fontes habilitadas e a triagem de anúncios fictícios. Os testes do painel verificam recomendações, links, geração sob demanda e decisões manuais após reinício e nova coleta. O portal simulado registra zero envios da aplicação. Os testes do adaptador substituem o processo do Codex CLI e rodam sem banco, rede ou consumo de franquia.

Ao terminar, encerre o Uvicorn com `Ctrl+C`. Se tiver iniciado a instância isolada, execute `pg_ctl -D $dados -m fast -w stop` no terminal em que definiu `$dados`.

## Adaptador do Codex CLI

`app.codex_cli.run_codex` localiza o executável oficial no `PATH` e verifica o login pelo ChatGPT. Antes de cada tarefa de aderência, geração ou conferência, consulta `account/rateLimits/read` pelo Codex App Server. A tarefa só segue para `codex exec` quando `ordinaryUsageAllowed` confirma franquia disponível e o serviço confirma ausência de créditos utilizáveis. Saldo disponível, resposta ausente ou dados inconclusivos deixam a tarefa pendente. [Protocolo do Codex CLI 0.173.0-alpha.4.1](https://github.com/openai/codex/blob/rust-v0.173.0-alpha.4.1/codex-rs/app-server-protocol/schema/json/v2/GetAccountRateLimitsResponse.json)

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

## Fluxo

1. **Coletar vagas abertas** nas fontes habilitadas e registrar sua origem e seus links.
2. **Recomendar vagas de alto potencial**, aplicando as restrições e a condição de seleção configurada com base nas evidências do perfil.
3. **Analisar a vaga** e, se desejar, solicitar um currículo com afirmações conferidas.
4. **Registrar a decisão** de descarte ou de candidatura concluída no portal.

## Arquitetura

| Componente | Papel no projeto |
| --- | --- |
| Python, FastAPI e Uvicorn | Executam a API local. |
| PostgreSQL e Psycopg | Inicializam o esquema e armazenam configurações, vagas, resultados da triagem e versões dos currículos. |
| pytest | Verifica a inicialização, as migrações, a persistência das configurações, a coleta e a triagem simulada com PostgreSQL local. |
| LangGraph e Pydantic | Coordenam a coleta e a triagem e validam a estrutura dos dados e dos currículos. |
| Codex CLI | O adaptador envia tarefas estruturadas para a triagem por aderência e a personalização do currículo, com login pelo ChatGPT. |

O escopo detalhado, os critérios de aceite e a ordem das entregas são mantidos localmente em `docs/escopo.md`, `docs/requisitos.md` e `docs/roteiro-de-implementacao.md`.
