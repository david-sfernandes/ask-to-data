# Pergunte aos Dados

Faça perguntas em português sobre os seus dados e receba a resposta em texto, o SQL usado, a tabela de resultado e gráficos.

Você escolhe uma fonte (uma pasta de CSVs importada para o Postgres ou um schema de um banco Postgres que já existe), escreve algo como _"Quais as 10 empresas com mais reclamações em 2024?"_ e um LLM (Gemini ou GPT, à sua escolha) gera a consulta. O SQL é validado antes de rodar e é executado sempre por um usuário somente leitura.

Roda localmente: Postgres em Docker, interface em Streamlit.

## Como funciona

O fluxo é um grafo do LangGraph:

```mermaid
graph TD
    start([início]) --> load_catalog
    load_catalog -->|ok| generate_query
    load_catalog -->|fonte não existe| handle_fail
    generate_query -->|ok| validate_query
    generate_query -->|falha do LLM| handle_fail
    validate_query -->|ok| execute_query
    validate_query -->|SQL inválido, até 3 tentativas| generate_query
    validate_query -->|segurança ou tentativas esgotadas| handle_fail
    execute_query -->|ok| generate_response
    execute_query -->|erro do SQL, até 3 tentativas| generate_query
    execute_query -->|timeout ou infraestrutura| handle_fail
    generate_response --> fim([fim])
    handle_fail --> fim
```

1. **load_catalog**: carrega o catálogo da fonte. O catálogo é gerado por introspecção do banco e salvo numa tabela. Contém as tabelas e colunas em formato DDL, as relações prováveis e, se você permitir, valores de exemplo, mínimo e máximo.
2. **generate_query**: o LLM recebe o catálogo e a pergunta e devolve SQL e uma explicação (saída estruturada). Numa nova tentativa, recebe também o SQL anterior e o erro.
3. **validate_query**: o sqlglot analisa o SQL.
4. **execute_query**: roda a consulta com o usuário somente leitura.
5. **generate_response**: o LLM escreve a resposta a partir do resultado e sugere até 3 gráficos. Se essa chamada falhar, você ainda recebe a tabela.
6. **handle_fail**: transforma o erro numa mensagem para o usuário, com texto fixo e sem chamar o LLM.

Toda pergunta é registrada em `app.question_logs`: SQL, tentativas, erro, linhas e tempo. Esse registro aparece na página Histórico.

### Segurança

O SQL vem de um modelo e por isso é tratado como não confiável. Há várias camadas:

- **Validador por lista de permissões** (sqlglot):
  - aceita só um `SELECT`;
  - aceita só funções e `CAST`s conhecidos;
  - aceita só tabelas e colunas do schema da fonte;
  - remove os comentários do SQL;
  - impõe `LIMIT` de no máximo 500 linhas.
- **Usuário de banco somente leitura**, com `SELECT` apenas nos schemas das fontes.
- **Execução** numa transação `READ ONLY` que sempre termina em rollback, com `statement_timeout` de 10 s e no máximo 500 linhas lidas.
- **Senhas e chave da API só em variáveis de ambiente** (`.env`, fora do git). O Postgres só aceita conexões da própria máquina.
- **Opção de não enviar valores de exemplo**, para dados sensíveis. Nesse caso só a estrutura das tabelas sai do banco.

As decisões de projeto e os motivos de cada uma estão em [docs/decisoes.md](docs/decisoes.md).

## Requisitos

- [uv](https://docs.astral.sh/uv/), que instala o Python 3.14 se for preciso
- Docker com Compose
- Uma chave da API do Gemini ou da OpenAI. Opcional: sem ela, use o modo offline (veja abaixo).

## Começando

```bash
cp .env.example .env          # troque as senhas e configure o modelo (veja abaixo)
docker compose up -d          # Postgres 18; cria os usuários na primeira subida
uv sync
uv run start                  # aplica as migrações e abre a interface
```

`uv run start` é um atalho para `uv run ask-to-data run` (veja a [linha de comando](#linha-de-comando)).

A interface abre em http://127.0.0.1:8501:

- **Fontes**: importe CSVs (cada arquivo vira uma tabela) ou conecte um banco Postgres, veja o catálogo enviado ao modelo, atualize o catálogo ou exclua a fonte.
- **Perguntar**: escolha a fonte na barra lateral e pergunte. A resposta tem abas de Gráficos, Tabela (com download em CSV) e SQL.
- **Histórico**: as últimas perguntas. Clique numa linha para ver os detalhes.

### Banco Postgres externo

Na aba **Conectar Postgres**, informe host, porta, banco, usuário, senha e o schema (padrão `public`). A aplicação testa a conexão e lê a estrutura antes de salvar.

- **A senha fica guardada criptografada** no banco da aplicação. A chave fica só no `.env`: gere uma com `uv run ask-to-data gerar-chave` e coloque em `SOURCES_SECRET_KEY`. Se trocar ou perder a chave, as fontes externas precisam ser cadastradas de novo.
- **Uma fonte enxerga um schema.** Para consultar outro, cadastre outra fonte.
- **As consultas são sempre só de leitura,** mesmo que a credencial possa gravar: o validador aceita só `SELECT` e a transação é `READ ONLY`. Mesmo assim, o recomendado é um usuário só de leitura:

  ```sql
  CREATE ROLE pergunte_leitura LOGIN PASSWORD '...';
  GRANT CONNECT ON DATABASE meu_banco TO pergunte_leitura;
  GRANT USAGE ON SCHEMA public TO pergunte_leitura;
  GRANT SELECT ON ALL TABLES IN SCHEMA public TO pergunte_leitura;
  ```

- **Valores de exemplo das colunas não são enviados ao modelo** por padrão em banco externo. Ligue a opção no cadastro se os dados não forem sensíveis: ela ajuda o modelo a acertar filtros.
- **Excluir a fonte** apaga só o cadastro e a senha salva. O banco externo não é tocado.

### Escolhendo o modelo

O provedor e o modelo vêm do `.env`, e a tela mostra qual está em uso logo abaixo da caixa de pergunta.

```bash
# Gemini: LLM_MODEL vazio usa o padrão (gemini-3.8-flash)
LLM_PROVIDER=google
LLM_API_KEY=chave-do-gemini

# GPT: LLM_MODEL é obrigatório, porque o modelo define o custo
LLM_PROVIDER=openai
LLM_MODEL=nome-do-modelo
LLM_API_KEY=chave-da-openai
```

Depois de mudar o `.env`, reinicie a aplicação.

### Sem chave da API

Com `LLM_PROVIDER=offline` no `.env`, um modelo falso substitui o LLM. Ele gera um `SELECT * ... LIMIT 20` na primeira tabela da fonte e uma resposta fixa. Serve para testar a interface e o fluxo inteiro (validação, execução, histórico) sem custo.

## Linha de comando

```bash
uv run ask-to-data                    # = run: prepara o banco e abre a interface
uv run ask-to-data setup              # só confere a conexão e aplica as migrações
uv run ask-to-data import PASTA [--nome NOME] [--sem-valores]
uv run ask-to-data connect --nome N --host H --banco B --usuario U [--porta 5432] [--schema public] [--ssl prefer] [--com-valores]
uv run ask-to-data gerar-chave        # gera a SOURCES_SECRET_KEY
uv run ask-to-data sources            # lista as fontes e seus ids
uv run ask-to-data catalog ID [--atualizar]   # mostra o catálogo como vai no prompt
uv run ask-to-data ask ID "PERGUNTA" [--linhas N]
```

Importar com um nome que já existe substitui os dados da fonte. O `connect` pede a senha no terminal, para que ela não fique no histórico do shell.

## Configuração

Todas as variáveis ficam no `.env`. O modelo é [.env.example](.env.example).

| Variável | Padrão | Para quê |
| --- | --- | --- |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` | — | Superusuário, usado só na criação do banco |
| `POSTGRES_DB`, `POSTGRES_HOST`, `POSTGRES_PORT` | `localhost:5432` | Banco da aplicação |
| `APP_DB_USER` / `APP_DB_PASSWORD` | — | Usuário da aplicação: metadados e importação |
| `READONLY_DB_USER` / `READONLY_DB_PASSWORD` | — | Usuário que executa o SQL gerado |
| `MAX_SOURCE_SIZE_MB` | `50` | Tamanho máximo de uma fonte (soma dos CSVs) |
| `LLM_PROVIDER` | `google` | `google` (Gemini), `openai` (GPT) ou `offline` |
| `LLM_MODEL` | vazio | Modelo. Vazio usa `gemini-3.8-flash` no Gemini; obrigatório no GPT |
| `LLM_API_KEY` | — | Chave da API do provedor escolhido (Gemini ou OpenAI) |
| `SOURCES_SECRET_KEY` | — | Chave que criptografa as senhas de bancos externos |

Os logs ficam em `logs/ask-to-data.log`.

## Desenvolvimento

```bash
uv run pytest                 # testes de integração precisam do Postgres de pé
uv run ruff check && uv run ruff format
```

Sem banco acessível, os testes de integração são pulados, não falham. Os testes do grafo usam um LLM falso: não chamam a API.

### Estrutura

```
src/ask_to_data/
├── cli.py           # comandos (ask-to-data ...)
├── config.py        # Settings, lidas do .env
├── log.py           # configuração dos logs
├── db/              # engine, modelos SQLAlchemy (schema app)
├── sources/         # cadastro de fontes, conexões, senhas; csv/ = importação de CSV
├── catalog/         # introspecção, relações inferidas, renderização em DDL
├── query/           # validador (sqlglot) e executor somente leitura
├── graph/           # grafo LangGraph: nós, rotas, prompts, LLM
├── history/         # gravação e leitura do histórico de perguntas
├── errors/          # exceções por domínio
└── ui/              # Streamlit: app.py, views/ (páginas), componentes
migrations/          # Alembic (só o schema app)
db/init/             # criação dos usuários do Postgres na primeira subida
```

O núcleo não depende da interface: a `ui/`, o CLI e os testes chamam o mesmo `answer_question` ([graph/run.py](src/ask_to_data/graph/run.py)).

## Limitações

- Uma fonte Postgres enxerga um schema só. Não há `JOIN` entre schemas.
- O histórico guarda a pergunta e o SQL, mas não as linhas do resultado.
- A qualidade do SQL depende do modelo e de colunas com nomes claros. Perguntas ambíguas podem gerar consultas que rodam, mas que respondem a outra coisa.
