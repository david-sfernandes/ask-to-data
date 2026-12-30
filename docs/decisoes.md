# Decisões

Registro das escolhas do projeto e do porquê. Cada decisão tem data, contexto e consequências.

## 1. Dois usuários de banco: aplicação e somente leitura (26/12/2026)

**Contexto:** o SQL que roda nas perguntas é gerado por um LLM. Mesmo com o validador, não dá para confiar 100% nele.

**Decisão:**

- `APP_DB_USER` é dono do schema `app` (fontes, catálogo, log) e dos schemas `src_*` (dados importados, decisão 6). Ele escreve.
- `READONLY_DB_USER` só tem `USAGE` nos schemas `src_*` e `SELECT` nas tabelas deles, concedidos pelo importador (decisão 7). É esse usuário que executa o SQL gerado.
- Acessos padrão de `PUBLIC` (conectar, tabelas temporárias, schema `public`) são revogados.
- `default_transaction_read_only` e `statement_timeout` no usuário de leitura são camada extra; o próprio usuário pode alterá-los com `SET`. A proteção real são os `GRANT`.

**Consequências:** defesa em profundidade: se o validador deixar passar um `DELETE`, o banco recusa. Os testes de `tests/test_csv_importer.py` provam isso mesmo com `default_transaction_read_only` desligado.

## 2. Senhas só no `.env`, passadas como variáveis do psql (26/12/2026)

**Contexto:** os scripts de `db/init` vão para o git.

**Decisão:** `db/init/01_roles.sh` (e não `.sql`) lê as senhas do ambiente e as passa ao `psql` com `-v`, usando `:'senha'` e `:"nome"` no SQL. O `psql` faz as aspas e o escape.

**Consequências:** nenhuma senha no repositório; uma senha com `'` não quebra nem injeta SQL.

## 3. Importação de CSV: a aplicação decide os tipos, com pandas (26/12/2026)

**Contexto:** a inferência padrão do `read_csv` erra em casos que importam aqui: zeros à esquerda (CEP, CPF), decimal brasileiro, datas `dd/mm/aaaa`, inteiros com vazios virando `float`. O CSV é secundário frente à conexão com banco, então a solução deve ser simples.

**Decisão:**

- Encoding: tentar UTF-8 e, se falhar, cp1252.
- Separador: detectado pelo `csv.Sniffer` sobre o início do arquivo.
- As linhas são separadas pelo módulo `csv` da biblioteca padrão (em C, trata aspas e quebras de linha em campos), não pelo `pd.read_csv`: este preenche com nulo uma linha com colunas a menos, e a regra de ignorar linhas quebradas não funcionaria.
- Tudo entra como texto num DataFrame e é convertido coluna a coluna com funções vetorizadas do pandas (`to_numeric`, `to_datetime`), com `pyarrow` acelerando as operações de texto.
- Cada tipo é testado antes em uma amostra de 100 valores não vazios; quem falha na amostra é descartado sem percorrer a coluna. Quem passa é conferido em todos os valores, então a amostra só muda a velocidade (de 13 s para 2 s em 81 mil linhas), nunca o resultado.
- O arquivo é lido em blocos de 50 mil linhas, em duas passadas. A primeira decide os tipos: um tipo que falha em um bloco é eliminado e não volta a ser testado. A segunda só converte, com o formato já decidido, e envia cada bloco ao `COPY`. São duas passadas porque um valor inválido na última linha muda o tipo da coluna, e a tabela precisa ser criada antes da carga. Medida: pico de 390 MB para um arquivo de 56 MB, dos quais 150 MB são as bibliotecas; antes, o pico crescia cerca de 25 vezes o tamanho do arquivo.
- Convenção numérica definida **pelo separador do arquivo**: `;` significa decimal `,` e milhar `.` (formato brasileiro); qualquer outro, decimal `.` e sem milhar.
- Para cada coluna, o primeiro tipo que converte **todos** os valores não vazios vence: `bigint` → `numeric` → `date` → `timestamp` → `text`.
- Datas aceitas: `dd/mm/aaaa` e `aaaa-mm-dd`, com ou sem hora.
- Valor com zero à esquerda seguido de dígito (CEP, CPF) impede os tipos numéricos; datas como `01/02/2025` continuam aceitas.
- Valores vazios (ou só espaços) viram `NULL`.
- Nomes de colunas normalizados: sem acento, minúsculas, `_` no lugar de espaços e símbolos; repetidos ganham sufixo.
- Linhas com número de colunas errado são ignoradas e contadas.
- Carga com `COPY` do psycopg em tabela criada pela aplicação, e não com `df.to_sql` (exigiria SQLAlchemy e deixaria o pandas escolher os tipos).

**Limitações aceitas no MVP:**

- CSV com números em formato internacional separado por `;` é lido errado (`1.5` vira `15`).
- Datas `mm/dd/aaaa` não são reconhecidas: a coluna fica `text` (erro conservador, o dado não se perde).
- Booleanos (`sim`/`não`) ficam `text`.

**Evolução prevista:** prévia antes de importar, em que o usuário confere e corrige o tipo de cada coluna.

## 4. Reimportar substitui a fonte inteira (26/12/2026)

**Decisão:**

- Reimportar uma fonte com o mesmo nome faz `DROP SCHEMA ... CASCADE` e recria tudo (schema, tabelas, permissões, dados) numa única transação. Para incluir ou trocar um arquivo, reenvia-se a fonte inteira.
- Cada importação gera um registro em `app.source_imports` (versão 1, 2, 3...), com data, tamanho e, por arquivo, tabela, linhas, linhas ignoradas, encoding e separador. Só os dados da versão mais recente são guardados.
- Descrições do catálogo não são preservadas entre importações.

**Consequências:** o arquivo novo pode ter outras colunas. Quem consulta vê a versão antiga ou a nova, nunca uma pela metade; se a carga falhar no meio, a versão anterior continua (há teste para isso). Guardar os dados das versões antigas fica para depois do MVP.

## 5. Tamanho máximo do CSV configurável (26/12/2026)

**Decisão:** 50 MB por padrão, definido no `.env`, valendo para **a fonte inteira** (soma dos arquivos). O núcleo valida a soma; o `server.maxUploadSize` do Streamlit é por arquivo e serve só como primeira barreira.

## 6. Fonte de CSV = pasta; cada CSV vira uma tabela; um schema por fonte (26/12/2026)

**Contexto:** com um CSV por fonte, o LLM nunca poderia fazer `JOIN`. Um banco externo também é "um conjunto de tabelas que podem ou não se relacionar".

**Decisão:**

- Uma fonte de CSV é um conjunto de arquivos (uma pasta); cada arquivo vira uma tabela.
- Cada fonte ganha seu próprio schema no Postgres, `src_` + nome normalizado (ex.: `src_anatel`), em vez de um `datasets` compartilhado. O prefixo evita colisão com `app`, `public` e `pg_*`. O nome vem do usuário ou, no script, do nome da pasta.
- O nome de cada tabela é o nome do arquivo normalizado, sem extensão. Dois arquivos que virariam a mesma tabela são recusados.
- O validador e o catálogo só enxergam o schema da fonte ativa.

**Consequências:** sem colisão de nomes entre fontes; o mesmo modelo serve para CSV e banco externo; reimportar a fonte inteira pode ser `DROP SCHEMA ... CASCADE` + recriar, numa transação. Substitui o schema único `datasets` da decisão 1.

## 7. Permissões do usuário de leitura concedidas na importação, por schema (26/12/2026)

**Contexto:** existe `ALTER DEFAULT PRIVILEGES FOR ROLE app_user GRANT ... ON SCHEMAS/TABLES` sem `IN SCHEMA`, que valeria para todo schema novo.

**Decisão:** não usar a forma global. O importador, na mesma transação em que cria o schema da fonte, faz `GRANT USAGE` nele e, depois de criar as tabelas, `GRANT SELECT ON ALL TABLES IN SCHEMA`. Como só o importador cria tabelas nesses schemas, nem o `ALTER DEFAULT PRIVILEGES ... IN SCHEMA` é necessário.

**Por quê:** o schema `app` também pertence ao `app_user`. A regra global daria ao usuário de leitura `SELECT` no log, no catálogo e nas credenciais de bancos externos. Privilégios padrão por schema somam com os globais e não conseguem retirá-los, então não há como abrir exceção para `app`.

**Consequências:** o `db/init/01_roles.sh` cria só os usuários e o schema `app`, e dá ao usuário da aplicação `CREATE` no banco (para criar schemas). A concessão por fonte é responsabilidade do importador.

## 8. Possíveis relações sugeridas pelo catálogo (26/12/2026)

**Contexto:** CSV não tem chave estrangeira; sem pista, o LLM só deduz `JOIN` pelos nomes.

**Decisão:** na introspecção, o catálogo marca como "possível relação" colunas com **mesmo nome e mesmo tipo** em tabelas diferentes do schema, ignorando uma lista de nomes genéricos (`id`, `nome`, `data`...). Em banco externo, as chaves estrangeiras reais (`information_schema`) têm prioridade. As relações vão para o prompt de geração de SQL.

**Limitação:** colunas relacionadas com nomes diferentes não são encontradas; as descrições editáveis do catálogo cobrem esse caso.

## 9. Metadados com SQLAlchemy 2 tipado e migrações com Alembic (26/12/2026)

**Contexto:** as tabelas de `app` vão mudar muito durante o desenvolvimento. Scripts em `db/init` só rodam com o volume vazio, e cada mudança exigiria apagar o banco.

**Decisão:**

- Modelos em `src/ask_to_data/db/models.py` com `Mapped[...]`/`mapped_column`; o Alembic gera a migração (`--autogenerate`) e ela é revisada antes de aplicar.
- O Alembic só enxerga o schema `app` (filtro `include_name`); a tabela `alembic_version` também fica em `app`.
- Convenção de nomes para constraints, para migrações previsíveis.
- Enums gravados como texto + `CHECK` (`native_enum=False`), para incluir valores sem `ALTER TYPE`.
- Dados importados não passam pelo ORM: o importador usa o cursor do psycopg na mesma transação, por causa do `COPY` e da composição segura de identificadores (`psycopg.sql`).

**Consequências:** nova dependência (SQLAlchemy). O executor das consultas do LLM continua com psycopg direto, sem ORM.

## 10. Carga com COPY em formato CSV (26/12/2026)

**Decisão:** cada bloco convertido é escrito em CSV pelo pandas e enviado ao `COPY ... FROM STDIN (FORMAT csv)`; o Postgres converte cada valor para o tipo da coluna. O cabeçalho original de cada coluna vira `COMMENT ON COLUMN`, para o catálogo mostrar "Mês" para a coluna `mes`. Depois da carga, `ANALYZE` em cada tabela preenche `pg_stats` (valores mais frequentes, distintos, nulos), que o catálogo vai usar para mostrar ao LLM os valores possíveis das colunas.

**Por quê:** a serialização é vetorizada (rápida) e evita adaptar tipos do numpy um a um. Vazio sem aspas é `NULL` no COPY CSV; como o parser já converteu texto vazio em nulo, não há ambiguidade.

**Medida:** 81 mil linhas (14 MB) importadas em cerca de 3,5 s, incluindo a leitura e a inferência de tipos.

## 11. Palavras reservadas do SQL tratadas no prompt, não na importação (27/12/2026)

**Contexto:** uma coluna `Order` ou `User` vira `order`/`user`. O importador funciona (usa `psycopg.sql.Identifier`), mas o LLM tende a escrever esses nomes sem aspas, e a consulta dá erro de sintaxe.

**Decisão:** não renomear na importação. O prompt de geração de SQL instrui o LLM a colocar entre aspas duplas os identificadores que forem palavras reservadas. Um SQL inválido por isso cai no ciclo de correção do grafo.

**Consequências:** os nomes das colunas continuam iguais ao arquivo. Se a avaliação mostrar muitos erros desse tipo, a alternativa é sufixar na normalização (`order_`), com a lista de `pg_get_keywords()`.

## 12. Um comando para preparar e rodar a aplicação (27/12/2026)

**Decisão:** `uv run ask-to-data` (em `src/ask_to_data/cli.py`, registrado em `[project.scripts]`) confere a configuração e a conexão, aplica as migrações (`alembic upgrade head`, que é idempotente) e inicia a aplicação. Subcomandos: `setup` (só o banco) e `import PASTA` (substitui o antigo `scripts/import_csv.py`).

**Por quê:** "subir do zero" vira um comando; erros comuns (sem `.env`, container parado) saem com a instrução de como resolver. O mesmo `setup` vai servir de entrypoint do container quando a aplicação rodar no Docker Compose.

**Não faz:** subir o Postgres. Iniciar containers a partir do Python acoplaria a aplicação ao Docker; no Compose, a ordem é garantida pelo `depends_on` com healthcheck.

## 13. Catálogo da fonte gerado por introspecção e salvo em tabela (27/12/2026)

**Contexto:** o LLM precisa saber quais tabelas, colunas, tipos e valores existem para escrever o SQL. Ler isso do banco a cada pergunta é lento e repetitivo.

**Decisão:**
- O catálogo é gerado automaticamente depois de cada importação e salvo em `app.source_catalogs` (JSONB, um por fonte, com a versão da importação que o gerou). Não há descrições editáveis pelo usuário.
- A introspecção roda com o **usuário de leitura**, não com o da aplicação: o catálogo mostra só o que o SQL gerado vai conseguir consultar. Por isso ela acontece depois do commit da importação (outra conexão não enxerga a transação aberta). Se falhar ali, a importação continua válida e o catálogo é gerado na próxima leitura (`get_catalog`).
- Estatísticas vêm do `pg_stats` (preenchido pelo `ANALYZE` da decisão 10): distintos, nulos e valores frequentes.
- Valores de exemplo são uma opção da fonte (`sources.include_values`, `--sem-valores` no CLI), por privacidade. Desligada, os valores nem são lidos do banco. Regra quando ligada, só para colunas de texto:
  - até 200 valores distintos: a lista vai ao LLM, com no máximo 30 itens;
  - se o `ANALYZE` guardou todos os valores existentes, a lista é marcada como completa (ex.: as 27 UFs), e o LLM pode confiar que outro valor não existe;
  - acima de 200 distintos (ex.: cidade): nenhuma lista.
- Relações: chaves estrangeiras declaradas, mais as inferidas da decisão 8 (mesmo nome e tipo, ignorando nomes genéricos como `id`, `ano`, `nome`). A direção aponta para a tabela onde a coluna é mais única (distintos ÷ linhas).

- Colunas de número e data ganham mínimo e máximo (o período coberto pelos dados), da amostra do `ANALYZE` (`most_common_vals` + `histogram_bounds`), sem ler a tabela. São aproximados, e também dependem da opção de valores.
- Texto para o prompt (`catalog/render.py`): DDL (`CREATE TABLE`) com um comentário por coluna (cabeçalho original, distintos, valores como literais SQL, intervalo, "geralmente vazia" acima de 50% de nulos) e as relações no fim. Só descreve a fonte; regras de escrita do SQL ficam no prompt do nó de SQL.
- Colunas de quantidade (ex.: `solicitacoes` da Anatel): uma regra genérica no prompt manda somar em vez de contar linhas. Se não bastar, a evolução é um resumo do catálogo por LLM, com amostra de linhas.

**Não faz (MVP):** resumir catálogos grandes. A ideia futura é um resumo por LLM ou deixar o usuário escolher colunas na interface.

## 14. Validador por lista de permissões e executor como segunda camada (27/12/2026)

**Contexto:** o SQL vem de um LLM, que pode errar ou ser induzido pela pergunta a gerar algo perigoso. O prompt não é proteção.

**Decisão:** duas camadas independentes, em `src/ask_to_data/query/`.

- **Validador** (`sqlglot`), por lista de permissões:
  - uma instrução só, e ela é SELECT/UNION;
  - nenhum nó que escreva, crie, trave ou mude a sessão em qualquer ponto da árvore (CTE com DELETE, `SELECT INTO`, `FOR UPDATE`);
  - só funções e tipos de `CAST` listados (sem `pg_*`, `dblink`, `set_config`, `reg*`), e nenhuma função com schema;
  - só tabelas do catálogo, conferidas por escopo, porque um nome de CTE fora do escopo dela é uma tabela real;
  - só colunas existentes;
  - `LIMIT` de 500 acrescentado ou reduzido.
- **O SQL que vai ao banco é regenerado da árvore validada,** sem comentários. Assim o que roda é exatamente o que foi conferido, sem diferenças entre o parser do sqlglot e o do Postgres.
- **Executor:** transação `READ ONLY` com `force_rollback` (nunca grava, nem em autocommit), `statement_timeout` próprio, no máximo `max_rows + 1` linhas lidas (para saber se truncou).
- **Erros com tipo** (`QueryError.kind`), que decidem o caminho no grafo:
  - `invalid` (coluna errada, sintaxe, divisão por zero): volta ao LLM com a mensagem;
  - `security`, `timeout` e `infrastructure`: encerram.

**Testes:** cerca de 60 tentativas de burla no validador. No executor, SQL de escrita enviado direto, sem passar pelo validador, inclusive com o usuário dono das tabelas: isso prova que a segunda camada segura sozinha. Um teste de mutação confirmou que tirar o `READ ONLY` quebra o teste.

**Consequências:** uma função legítima fora da lista é recusada como `invalid` e o LLM tenta outra. A lista cresce conforme a avaliação mostrar necessidade.

## 15. Fonte Postgres externa: senha criptografada, um schema por fonte e leitura garantida pela aplicação (30/12/2026)

**Contexto:** além de CSV, o usuário quer consultar um banco Postgres que já existe. A conexão precisa de uma senha, que fica guardada para as próximas perguntas. A credencial pode ter mais que leitura.

**Decisão:**

- **Senha digitada na tela e guardada criptografada** (Fernet) em `app.source_connections`, com a chave em `SOURCES_SECRET_KEY` no `.env` (`uv run ask-to-data gerar-chave`). Isso ajusta a decisão 2: as senhas da *aplicação* continuam só no `.env`; as de *bancos externos* ficam no banco, mas ilegíveis sem a chave do `.env`. A alternativa de guardar só o nome de uma variável de ambiente por fonte foi descartada porque obrigaria a editar o `.env` a cada cadastro. Trocar ou perder a chave invalida as senhas salvas: a fonte precisa ser recadastrada.
- **Tabela separada** (`source_connections`, 1:1 com `sources`): os campos de conexão só valem para um tipo de fonte. O usuário de leitura não enxerga o schema `app` (decisão 7), então o SQL gerado não consegue ler as credenciais.
- **Um schema por fonte** (padrão `public`): catálogo, validador e prompt continuam iguais, porque já trabalham com `catalog.schema_name`. Para outro schema, cadastra-se outra fonte.
- **Credencial com escrita é aceita, com aviso.** A leitura é garantida pela aplicação, não pela credencial:
  - o validador (decisão 14) só aceita SELECT e uma lista fechada de funções;
  - o executor abre transação `READ ONLY` com `force_rollback`;
  - a própria conexão sobe com `default_transaction_read_only=on` e `statement_timeout`.
- **Cadastro só depois de testar:** conecta, confere se o schema existe e tem tabelas visíveis e lê o catálogo antes de gravar qualquer coisa. Falhas viram mensagens para o usuário (senha errada, banco inexistente, servidor fora do ar), sem a senha.
- **Valores de exemplo desligados por padrão** em banco externo: só a estrutura vai ao LLM, a menos que o usuário ligue.
- **Excluir a fonte apaga só o cadastro e a senha;** o banco externo não é tocado.

**Testes:** o "banco externo" dos testes é o próprio Postgres do Docker, num schema `ext_teste` com chave estrangeira real. Cobrem o cadastro, o catálogo com a FK, a senha criptografada no banco, as falhas sem gravar nada e o fluxo do grafo. Também cobrem uma credencial com escrita: o `DELETE` é barrado pelo validador no grafo e pelo executor quando enviado direto.

**Consequências:** com uma chave nova, as fontes externas antigas param de funcionar até serem recadastradas (a mensagem de erro diz isso). Sem `SOURCES_SECRET_KEY`, a aba de conexão mostra como gerar a chave em vez do formulário.
