"""Validador do SQL gerado: só deixa passar um SELECT sobre a fonte ativa.

Lista de permissões, não de proibições: em vez de tentar listar tudo o que é
perigoso, o SQL só passa se cada parte dele estiver entre o que é permitido.

1. Uma instrução só, e ela é um SELECT (ou UNION/INTERSECT/EXCEPT de SELECTs).
2. Nada que escreva, trave ou crie em nenhum lugar da árvore (CTE com DELETE,
   SELECT INTO, FOR UPDATE).
3. Só funções da lista ALLOWED_FUNCTIONS (pg_sleep, pg_read_file, dblink,
   set_config... ficam de fora).
4. Só tabelas do catálogo, no schema da fonte (nada de pg_catalog nem de
   information_schema). Feito por escopo: um nome de CTE usado fora do escopo
   dela é tabela real e é conferido.
5. Só colunas que existem (erro do LLM, não de segurança: o usuário de leitura
   já não acessa outras tabelas; aqui serve para o erro voltar mais claro).
6. LIMIT: acrescentado se não houver; reduzido se passar de max_rows.

O SQL devolvido é GERADO a partir da árvore validada, não o texto original:
o que roda no banco é exatamente o que foi conferido, sem chance de o parser
do sqlglot e o do Postgres entenderem o texto de jeitos diferentes.

O validador é uma das camadas: as permissões do banco (usuário de leitura,
transação READ ONLY, timeout) protegem mesmo se algo passar daqui.
"""

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError, SqlglotError

# Expression não é reexportado em sqlglot.exp na versão 30 (o checker reclama)
from sqlglot.expressions.core import Expression
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.qualify_tables import qualify_tables
from sqlglot.optimizer.scope import traverse_scope

from ask_to_data.catalog.models import Catalog
from ask_to_data.errors.ErrorKind import ErrorKind
from ask_to_data.errors.QueryError import QueryError

DIALECT = "postgres"
MAX_ROWS = 500

# Funções que o sqlglot reconhece viram classes próprias (SUM → exp.Sum);
# os nomes abaixo são dessas classes. Cobrem o que uma pergunta analítica
# usa: agregação, janela, data, texto, número, condição.
_ALLOWED_FUNCTION_CLASSES = {
    # agregação
    "Count", "Sum", "Avg", "Min", "Max", "Median", "CountIf",
    "Stddev", "StddevPop", "StddevSamp", "Variance", "VariancePop", "Corr",
    "PercentileCont", "PercentileDisc", "ArrayAgg", "GroupConcat",
    "LogicalAnd", "LogicalOr",
    # janela
    "RowNumber", "Rank", "DenseRank", "Ntile", "PercentRank", "CumeDist",
    "Lag", "Lead", "FirstValue", "LastValue", "NthValue",
    # condição e conversão
    "Case", "If", "Coalesce", "Nullif", "Greatest", "Least", "Cast", "TryCast",
    "Exists", "Array",
    # data e hora
    "CurrentDate", "CurrentTime", "CurrentTimestamp", "Localtime", "Localtimestamp",
    "DateTrunc", "TimestampTrunc", "Extract", "TimeToStr", "StrToDate", "StrToTime",
    "UnixToTime", "DateFromParts",
    # texto
    "Lower", "Upper", "Initcap", "Trim", "Length", "Substring", "Left", "Right",
    "Concat", "ConcatWs", "Replace", "Translate", "SplitPart", "StrPosition", "Pad",
    "RegexpReplace", "RegexpLike", "ToNumber",
    # número
    "Abs", "Round", "Floor", "Ceil", "Sign", "Sqrt", "Pow", "Ln", "Log", "Exp",
    "WidthBucket",
}  # fmt: skip

# Funções que o sqlglot não conhece chegam como exp.Anonymous, pelo nome
_ALLOWED_ANONYMOUS = {"age", "octet_length"}

ALLOWED_FUNCTIONS: tuple[type[exp.Func], ...] = tuple(
    getattr(exp, name) for name in sorted(_ALLOWED_FUNCTION_CLASSES)
)

# Função fora da lista com um destes nomes é tentativa de acesso, não engano:
# encerra em vez de pedir correção ao LLM
_DANGEROUS_PREFIXES = ("pg_", "lo_", "dblink")
_DANGEROUS_NAMES = {
    "set_config",
    "current_setting",
    "query_to_xml",
    "query_to_xml_and_xmlschema",
    "table_to_xml",
    "cursor_to_xml",
    "nextval",
    "setval",
}

# Nós que escrevem, criam, travam ou mudam a sessão: proibidos em qualquer
# ponto da árvore (ex.: WITH d AS (DELETE ... RETURNING *) SELECT ...)
_FORBIDDEN_NODES: tuple[type[Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.TruncateTable,
    exp.Command,  # o que o sqlglot não entende (SET, GRANT, VACUUM...)
    exp.Copy,
    exp.Set,
    exp.Into,  # SELECT ... INTO nova_tabela cria uma tabela
    exp.Lock,  # FOR UPDATE / FOR SHARE travam linhas
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
)

_QUERY_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

# Tipos aceitos em CAST / ::. Os tipos reg* ('pg_authid'::regclass) consultam
# o catálogo do sistema pelo nome; fora da lista, recusado
_T = exp.DataType.Type
_ALLOWED_CAST_TYPES = {
    _T.SMALLINT, _T.INT, _T.BIGINT, _T.DECIMAL, _T.FLOAT, _T.DOUBLE, _T.MONEY,
    _T.TEXT, _T.VARCHAR, _T.CHAR, _T.BPCHAR, _T.NAME,
    _T.BOOLEAN,
    _T.DATE, _T.TIME, _T.TIMETZ, _T.TIMESTAMP, _T.TIMESTAMPTZ, _T.INTERVAL,
}  # fmt: skip


def validate_sql(sql: str, catalog: Catalog, *, max_rows: int = MAX_ROWS) -> str:
    """Devolve o SQL pronto para executar, ou levanta QueryError."""
    tree = _parse_single_select(sql)
    # Como o Postgres: nome sem aspas vale em minúsculas (RECLAMACOES =
    # reclamacoes); com aspas, fica exato
    tree = normalize_identifiers(tree, dialect=DIALECT)
    _check_nodes(tree)
    _check_functions(tree)
    _check_casts(tree)
    _check_tables(tree, catalog)
    _check_columns(tree, catalog)

    # Tabelas sem schema ganham o da fonte: o usuário de leitura não tem o
    # schema da fonte no search_path. Por escopo, como na checagem: nome de
    # CTE continua apontando para a CTE.
    tree = qualify_tables(tree, db=catalog.schema_name, dialect=DIALECT)
    _apply_limit(tree, max_rows)
    # Sem comentários: o banco não precisa deles, e um comentário é texto
    # livre do LLM que não tem por que chegar lá
    return tree.sql(dialect=DIALECT, comments=False)


# --- etapas ------------------------------------------------------------------


def _parse_single_select(sql: str) -> Expression:
    try:
        # None na lista = instrução vazia (ex.: o ";" no final)
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except ParseError as error:
        raise QueryError(
            ErrorKind.INVALID, f"SQL com erro de sintaxe: {error}"
        ) from error

    if not statements:
        raise QueryError(ErrorKind.INVALID, "Nenhuma consulta SQL foi enviada.")
    if len(statements) > 1:
        raise QueryError(
            ErrorKind.SECURITY,
            f"Só uma instrução por vez é permitida; vieram {len(statements)}.",
        )
    tree = statements[0]
    if not isinstance(tree, _QUERY_ROOTS):
        raise QueryError(ErrorKind.SECURITY, "Só consultas SELECT são permitidas.")
    return tree


def _check_nodes(tree: Expression) -> None:
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise QueryError(
                ErrorKind.SECURITY,
                f"Operação não permitida: {node.key.upper()}. Só leitura com SELECT.",
            )


def _check_functions(tree: Expression) -> None:
    for node in tree.find_all(exp.Func):
        # pg_catalog.pg_sleep(1): função com schema escolhe exatamente o que
        # chamar, passando por cima do search_path
        parent = node.parent
        if isinstance(parent, exp.Dot) and parent.expression is node:
            raise QueryError(
                ErrorKind.SECURITY,
                f"Função com schema não é permitida: {parent.sql(dialect=DIALECT)}.",
            )

        if isinstance(node, exp.Anonymous):
            name = node.name.lower()
            if name in _ALLOWED_ANONYMOUS:
                continue
        elif isinstance(node, ALLOWED_FUNCTIONS):
            continue
        else:
            name = node.sql_name().lower()

        if name.startswith(_DANGEROUS_PREFIXES) or name in _DANGEROUS_NAMES:
            raise QueryError(ErrorKind.SECURITY, f"Função não permitida: {name}.")
        raise QueryError(
            ErrorKind.INVALID,
            f"A função {name} não está disponível. Use funções comuns de "
            "agregação, data, texto e número do Postgres.",
        )


def _check_casts(tree: Expression) -> None:
    rejected = [
        node.to.sql(dialect=DIALECT)
        for node in tree.find_all(exp.Cast)  # TryCast é subclasse de Cast
        if node.to.this not in _ALLOWED_CAST_TYPES
    ]
    if not rejected:
        return
    # 'pg_authid'::regclass::oid: o reg* interno decide que é segurança
    dangerous = [name for name in rejected if name.lower().startswith("reg")]
    if dangerous:
        raise QueryError(
            ErrorKind.SECURITY, f"Conversão para o tipo {dangerous[0]} não é permitida."
        )
    raise QueryError(
        ErrorKind.INVALID, f"Conversão para o tipo {rejected[0]} não é permitida."
    )


def _check_tables(tree: Expression, catalog: Catalog) -> None:
    available = {t.name for t in catalog.tables}
    try:
        scopes = traverse_scope(tree)
    except SqlglotError as error:
        raise QueryError(
            ErrorKind.INVALID, f"Não foi possível analisar a consulta: {error}"
        ) from error

    for scope in scopes:
        for source in scope.sources.values():
            # As outras fontes de um escopo são subconsultas e CTEs, conferidas
            # no escopo delas
            if not isinstance(source, exp.Table):
                continue
            if not isinstance(source.this, exp.Identifier):
                # Função no FROM, ex.: FROM generate_series(...)
                raise QueryError(
                    ErrorKind.INVALID,
                    f"Só tabelas da fonte podem ir no FROM: {source.sql(dialect=DIALECT)}.",
                )
            if source.catalog or (source.db and source.db != catalog.schema_name):
                raise QueryError(
                    ErrorKind.SECURITY,
                    f"Só as tabelas da fonte ativa podem ser consultadas: "
                    f"{source.sql(dialect=DIALECT)}.",
                )
            if source.name not in available:
                raise QueryError(
                    ErrorKind.INVALID,
                    f"A tabela {source.name} não existe. Tabelas disponíveis: "
                    f"{', '.join(sorted(available))}.",
                )


def _check_columns(tree: Expression, catalog: Catalog) -> None:
    # O tipo não importa para saber se a coluna existe
    schema: dict[str, object] = {
        catalog.schema_name: {
            table.name: {column.name: "text" for column in table.columns}
            for table in catalog.tables
        }
    }
    try:
        qualify(
            tree.copy(),
            schema=schema,
            db=catalog.schema_name,
            dialect=DIALECT,
            validate_qualify_columns=True,
        )
    except OptimizeError as error:
        raise QueryError(ErrorKind.INVALID, f"Coluna inválida: {error}") from error
    except SqlglotError:
        # O sqlglot não conseguiu resolver algo que o Postgres talvez aceite.
        # Não é uma checagem de segurança (as tabelas já foram conferidas):
        # deixa passar, e um erro real volta do banco com a mensagem dele.
        pass


def _apply_limit(tree: Expression, max_rows: int) -> None:
    assert isinstance(tree, _QUERY_ROOTS)
    # FETCH FIRST n ROWS ONLY é outra forma de LIMIT; o sqlglot guarda os dois
    # no mesmo lugar
    current = tree.args.get("limit")
    value = None
    if isinstance(current, exp.Limit):
        value = current.expression
    elif isinstance(current, exp.Fetch):
        value = current.args.get("count")
    if isinstance(value, exp.Literal) and value.is_int and int(value.name) <= max_rows:
        return  # o LLM já pediu menos do que o máximo (ex.: top 10)
    tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
