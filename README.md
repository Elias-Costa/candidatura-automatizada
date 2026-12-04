# Candidatura automatizada

Projeto pessoal para buscar vagas diariamente, selecionar oportunidades compatíveis com o perfil do candidato e preparar um currículo específico para cada candidatura. O fluxo foi planejado para rodar no computador do mantenedor, que define as preferências e decide como tratar as vagas encaminhadas para análise.

## Estado do projeto

O backend FastAPI inicia localmente, prepara o esquema do PostgreSQL, oferece um menu para editar as configurações e permite demonstrar a coleta manual em uma fonte simulada. A rota `GET /health` consulta a versão registrada no banco.

A integração com fontes reais, a triagem, a geração de currículos, o painel de análise, o agendamento e o envio de candidaturas estão no roteiro de implementação.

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
{"status":"ok","schema_version":3}
```

A documentação interativa está em [Swagger UI](http://127.0.0.1:8000/docs) enquanto a API estiver ativa.

### Configurar pelo menu

Abra [Configurações](http://127.0.0.1:8000/) com a aplicação em execução. Em uma instalação nova, as 12 fontes de busca começam desmarcadas, RG e CPF já constam em **Dados bloqueados** e as demais listas começam vazias.

Marque as fontes que deseja consultar e informe um item por linha nos campos de texto. Use **Salvar configurações** para gravar as escolhas. O menu recupera os valores após reiniciar a aplicação. A seleção das fontes de busca e a lista de destinos autorizados para envio são independentes.

### Demonstrar a coleta manual

Com `DATABASE_URL` apontando para um banco local reservado para a demonstração, inicie a aplicação com a fonte Programathor simulada.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.simulated_sources:create_simulated_app --factory --host 127.0.0.1 --port 8000
```

Habilite **Programathor** no menu e salve. Em outro terminal, dispare a coleta.

```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/coletas | ConvertTo-Json -Depth 4
```

A resposta lista as fontes consultadas e as vagas recém-registradas. A simulação retorna uma vaga fictícia com cargo, empresa, descrição, origem, link e data da coleta. Em uma nova busca no mesmo banco, a fonte é consultada novamente e a vaga já registrada fica fora da lista de novas vagas. A demonstração usa dados em memória e grava o resultado no PostgreSQL local.

## Teste de integração

Com o ambiente virtual criado e o PostgreSQL ativo, configure `TEST_DATABASE_URL` para o banco de manutenção `postgres` da instância local de teste. O usuário precisa ter permissão para criar bancos. A suíte cria e remove um banco temporário próprio.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:PGPASSWORD = Read-Host 'Senha do PostgreSQL de teste' -MaskInput
$env:TEST_DATABASE_URL = 'postgresql://postgres@127.0.0.1:55432/postgres'
.\.venv\Scripts\python.exe -m pytest
```

A suíte verifica a inicialização em banco vazio, as atualizações de esquema das versões 1 e 2, a preservação das configurações após reiniciar e a coleta repetida com duas fontes simuladas. Os testes usam apenas a aplicação e o banco locais.

Ao terminar, encerre o Uvicorn com `Ctrl+C`. Se tiver iniciado a instância isolada, execute `pg_ctl -D $dados -m fast -w stop` no terminal em que definiu `$dados`.

## Checagem de Python no Codex

No Windows, abra o Codex CLI a partir do repositório com `git` e Python 3.12 ou mais recente disponíveis no `PATH`. Se usar o ambiente virtual, ative-o antes com `.\.venv\Scripts\Activate.ps1` na raiz. Execute `/hooks`, inspecione a configuração em `.codex/hooks.json` e confirme a confiança no hook do projeto.

Após `apply_patch`, o `PostToolUse` localiza `scripts/check_python_patch.py` na raiz do Git e o executa com Python. O script lê os cabeçalhos do patch e compila em memória os arquivos `.py` afetados que ainda existem. A checagem roda uma vez por patch com Python e devolve ao Codex os erros encontrados. Edições apenas de Markdown não compilam arquivos. A checagem usa somente a biblioteca padrão, sem carregar a aplicação ou gerar arquivos `.pyc`.

Para conferir o hook em uma cópia de teste, peça ao Codex para criar `exemplo.py` com `def exemplo(` via `apply_patch`. O retorno deve mostrar `SyntaxError`. Corrija para `def exemplo():` com `pass` no corpo e confira a mensagem de sucesso. Depois edite apenas um `.md` e confira a ausência de mensagem da checagem.

## Fluxo planejado

1. **Coletar vagas abertas** nas fontes habilitadas e registrar a origem de cada oportunidade.
2. **Selecionar vagas por aderência**, aplicando primeiro as restrições obrigatórias e depois as preferências e evidências do perfil.
3. **Adaptar e conferir o currículo**, vinculando cada afirmação às experiências ou aos projetos fornecidos pelo mantenedor.
4. **Enviar e registrar o resultado.** A aplicação verificará cada destino externo antes de preencher dados. Pedidos de CPF, RG ou outro dado bloqueado, inclusive em campos opcionais, e redirecionamentos para destinos externos sem autorização levarão a vaga para **Vagas para analisar**. O histórico distinguirá envios confirmados de tentativas sem confirmação, que impedirão o reenvio automático.

As fontes previstas para avaliação são LinkedIn Jobs, Programathor, GeekHunter, Gupy, Indeed, APinfo, Trampos, TechJobs, Wellfound, Remote OK, We Work Remotely e Revelo. A viabilidade de coleta e envio será verificada por portal.

Os critérios de seleção para o perfil real e o tratamento de perguntas obrigatórias sem resposta ainda dependem de decisão do mantenedor.

## Arquitetura

| Componente | Papel no projeto |
| --- | --- |
| Python, FastAPI e Uvicorn | Executam a API local. |
| PostgreSQL e Psycopg | Inicializam o esquema e armazenam configurações e vagas. O banco também armazenará currículos e histórico. |
| pytest | Verifica a inicialização, as migrações, a persistência das configurações e a coleta simulada com PostgreSQL local. |
| LangGraph e Pydantic | Coordenarão as etapas do fluxo e validarão a estrutura dos dados. |
| Codex CLI | Executará as tarefas de triagem e personalização com login pelo ChatGPT e uso restrito à franquia incluída na assinatura. |

Em 3 de dezembro de 2026, um ensaio isolado com uma vaga e um perfil fictícios confirmou que Python conseguiu acionar o Codex CLI e receber uma resposta estruturada. O teste ocorreu com franquia disponível e saldo extra zerado. A pausa por esgotamento da franquia e a proteção contra consumo de créditos pagos ainda precisam ser validadas.

O escopo detalhado, os critérios de aceite e a ordem das entregas são mantidos localmente em `docs/escopo.md`, `docs/requisitos.md` e `docs/roteiro-de-implementacao.md`.
