"""Leitura de CSV em blocos, com inferência de tipos conservadora.

Regras em docs/decisoes.md (decisão 3). Resumo:
- encoding: UTF-8, senão cp1252, senão latin-1 (que nunca falha);
- separador: csv.Sniffer; se for ';', números no formato brasileiro (1.234,56);
- cada coluna recebe o primeiro tipo que converte TODOS os valores não vazios:
  bigint → numeric → date → timestamp → text;
- valores com zero à esquerda (CEP, CPF) impedem tipos numéricos;
- linhas com número de colunas diferente do cabeçalho são ignoradas e contadas.

O arquivo é lido em duas passadas, sempre em blocos de CHUNK_ROWS linhas, para
a memória não crescer com o tamanho do arquivo:
1. inspect_csv: decide encoding, separador e o tipo de cada coluna. Um tipo que
   falha em um bloco é eliminado e não é testado de novo.
2. iter_chunks: lê de novo e só converte, com os formatos já decididos.

Este módulo não fala com o banco.
"""

import csv
import io
import re
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import BinaryIO, TextIO, cast

import pandas as pd

ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")
DELIMITERS = ";,\t|"
SNIFF_SAMPLE_CHARS = 64 * 1024
# Linhas por bloco: define o pico de memória (~50 mil linhas por vez)
CHUNK_ROWS = 50_000
# Valores não vazios usados para descartar rápido um tipo que não serve
SAMPLE_SIZE = 100

DATE_FORMATS = ("%d/%m/%Y", "%Y-%m-%d")
TIMESTAMP_FORMATS = (
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
)

# Postgres limita identificadores a 63 bytes
MAX_IDENTIFIER_LENGTH = 63

# Inteiro de até 18 dígitos cabe em bigint (máximo ~9,2 * 10^18)
_INTEGER = re.compile(r"[+-]?\d{1,18}")
# "0" seguido de dígito: 01310100, 0123. Não pega "0", "0,5" nem "0.5".
_LEADING_ZERO = re.compile(r"0\d")

# Campos de texto longos (ex.: relato do consumidor) passam do padrão de 128 KB
csv.field_size_limit(2**31 - 1)


class ColumnType(StrEnum):
    """Tipo inferido; o valor é o nome do tipo no Postgres."""

    BIGINT = "bigint"
    NUMERIC = "numeric"
    DATE = "date"
    TIMESTAMP = "timestamp"
    TEXT = "text"


# dtype do pandas de cada tipo, para blocos em que a coluna vem toda vazia
_DTYPES = {
    ColumnType.BIGINT: "Int64",
    ColumnType.NUMERIC: "float64",
    ColumnType.DATE: "datetime64[us]",
    ColumnType.TIMESTAMP: "datetime64[us]",
}


class CSVParseError(ValueError):
    """O arquivo não pôde ser lido como CSV (vazio, sem cabeçalho...)."""


@dataclass(frozen=True)
class Column:
    name: str
    """Nome normalizado, usado no banco."""
    original: str
    """Cabeçalho original (vai para o comentário da coluna e o catálogo)."""
    type: ColumnType
    date_format: str | None = None
    """Formato strptime usado em DATE e TIMESTAMP."""


@dataclass(frozen=True)
class CSVLayout:
    """Resultado da primeira passada: tudo o que é preciso para criar a tabela."""

    encoding: str
    delimiter: str
    columns: list[Column]
    rows: int
    skipped_rows: int
    """Linhas ignoradas por terem número de colunas diferente do cabeçalho."""

    @property
    def br_numbers(self) -> bool:
        return self.delimiter == ";"

    @property
    def column_types(self) -> dict[str, ColumnType]:
        return {c.name: c.type for c in self.columns}

    @property
    def original_names(self) -> dict[str, str]:
        return {c.name: c.original for c in self.columns}


@dataclass(frozen=True)
class ParsedCSV:
    """Arquivo inteiro em memória: para testes e arquivos pequenos."""

    layout: CSVLayout
    df: pd.DataFrame

    @property
    def column_types(self) -> dict[str, ColumnType]:
        return self.layout.column_types

    @property
    def original_names(self) -> dict[str, str]:
        return self.layout.original_names

    @property
    def encoding(self) -> str:
        return self.layout.encoding

    @property
    def delimiter(self) -> str:
        return self.layout.delimiter

    @property
    def skipped_rows(self) -> int:
        return self.layout.skipped_rows


def inspect_csv(file: BinaryIO, *, chunk_rows: int = CHUNK_ROWS) -> CSVLayout:
    """Primeira passada: encoding, separador e tipos, lendo o arquivo em blocos.

    `file` precisa aceitar seek (arquivo aberto em 'rb', BytesIO, upload do
    Streamlit). Ele não é fechado aqui.
    """
    for encoding in ENCODINGS:
        try:
            return _inspect(file, encoding, chunk_rows)
        except UnicodeDecodeError:
            continue  # byte inválido em algum ponto do arquivo: tentar o próximo
    raise AssertionError("latin-1 decodifica qualquer sequência de bytes")


def iter_chunks(
    file: BinaryIO, layout: CSVLayout, *, chunk_rows: int = CHUNK_ROWS
) -> Iterator[pd.DataFrame]:
    """Segunda passada: blocos já convertidos para os tipos do layout.

    Não há inferência aqui, só conversão com o formato decidido na primeira
    passada. Vazio vira nulo.
    """
    with _open_text(file, layout.encoding) as text:
        header, chunks = _read_rows(text, layout.delimiter, chunk_rows)
        if len(header) != len(layout.columns):
            raise CSVParseError("O arquivo mudou entre as duas leituras.")
        names = [c.name for c in layout.columns]
        for rows, _skipped in chunks:
            if not rows:
                continue
            raw = pd.DataFrame(rows, columns=names, dtype=str)
            yield pd.DataFrame(
                {
                    c.name: _convert(_column(raw, c.name), c, layout.br_numbers)
                    for c in layout.columns
                }
            )


def parse_csv(data: bytes, *, chunk_rows: int = CHUNK_ROWS) -> ParsedCSV:
    """As duas passadas sobre bytes em memória, com o resultado num DataFrame só."""
    file = io.BytesIO(data)
    layout = inspect_csv(file, chunk_rows=chunk_rows)
    chunks = list(iter_chunks(file, layout, chunk_rows=chunk_rows))
    if chunks:
        df = pd.concat(chunks, ignore_index=True)
    else:
        df = pd.DataFrame(columns=[c.name for c in layout.columns])
    return ParsedCSV(layout=layout, df=df)


def normalize_identifier(name: str) -> str:
    """'Data de Abertura' → 'data_de_abertura'. Serve para colunas e tabelas.

    Garante só caracteres [a-z0-9_], sem começar por dígito e com até 63 bytes.
    Mesmo assim, ao montar SQL use psycopg.sql.Identifier: normalizar não é escapar.
    """
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    result = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")
    if not result:
        result = "coluna"
    if result[0].isdigit():
        result = f"c_{result}"
    return result[:MAX_IDENTIFIER_LENGTH]


def normalize_column_names(header: list[str]) -> list[str]:
    """Normaliza o cabeçalho e resolve repetidos com sufixo: nome, nome_2, nome_3."""
    used: set[str] = set()
    names: list[str] = []
    for original in header:
        base = normalize_identifier(original)
        name, n = base, 1
        while name in used:
            n += 1
            suffix = f"_{n}"
            name = base[: MAX_IDENTIFIER_LENGTH - len(suffix)] + suffix
        used.add(name)
        names.append(name)
    return names


# --- leitura -----------------------------------------------------------------


@contextmanager
def _open_text(file: BinaryIO, encoding: str) -> Iterator[TextIO]:
    """Lê o arquivo binário como texto, do início, sem fechá-lo no final."""
    file.seek(0)
    text = io.TextIOWrapper(file, encoding=encoding, newline="")
    try:
        yield text
    finally:
        # Sem detach, o TextIOWrapper fecharia o arquivo de quem chamou
        text.detach()


def _read_rows(
    text: TextIO, delimiter: str, chunk_rows: int
) -> tuple[list[str], Iterator[tuple[list[list[str]], int]]]:
    """Cabeçalho e um gerador de (linhas válidas do bloco, linhas ignoradas)."""
    reader = csv.reader(text, delimiter=delimiter)
    header = next(reader, None)
    if not header or all(not name.strip() for name in header):
        raise CSVParseError("Arquivo vazio ou sem cabeçalho.")

    def chunks() -> Iterator[tuple[list[list[str]], int]]:
        rows: list[list[str]] = []
        skipped = 0
        for row in reader:
            if not row:  # linha em branco
                continue
            if len(row) != len(header):
                skipped += 1
                continue
            rows.append(row)
            if len(rows) == chunk_rows:
                yield rows, skipped
                rows, skipped = [], 0
        if rows or skipped:
            yield rows, skipped

    return header, chunks()


def _inspect(file: BinaryIO, encoding: str, chunk_rows: int) -> CSVLayout:
    with _open_text(file, encoding) as text:
        delimiter = _detect_delimiter(text.read(SNIFF_SAMPLE_CHARS))
        text.seek(0)
        header, chunks = _read_rows(text, delimiter, chunk_rows)
        names = normalize_column_names(header)
        inferences = [_ColumnInference(delimiter == ";") for _ in names]

        rows = skipped = 0
        for chunk, chunk_skipped in chunks:
            rows += len(chunk)
            skipped += chunk_skipped
            if not chunk:
                continue
            raw = pd.DataFrame(chunk, columns=names, dtype=str)
            for name, inference in zip(names, inferences):
                inference.update(_column(raw, name))

    columns = [
        Column(name, original, *inference.result())
        for name, original, inference in zip(names, header, inferences)
    ]
    return CSVLayout(encoding, delimiter, columns, rows, skipped)


def _detect_delimiter(sample: str) -> str:
    # Não cortar a amostra no meio de uma linha, o que confunde o Sniffer
    if len(sample) == SNIFF_SAMPLE_CHARS and "\n" in sample:
        sample = sample[: sample.rindex("\n")]
    try:
        return csv.Sniffer().sniff(sample, delimiters=DELIMITERS).delimiter
    except csv.Error:
        # Sniffer falha, por exemplo, com uma coluna só: escolher o mais frequente
        # na primeira linha, ou vírgula se nenhum aparecer
        first_line = sample.split("\n", 1)[0]
        counts = {d: first_line.count(d) for d in DELIMITERS}
        best = max(counts, key=lambda d: counts[d])
        return best if counts[best] > 0 else ","


# --- inferência e conversão --------------------------------------------------

# Um conversor recebe só valores não vazios e devolve a Series convertida,
# ou None se ALGUM valor não converter
type Converter = Callable[[pd.Series], pd.Series | None]

# Candidatos em ordem de preferência: (tipo, formato de data). TEXT é o que sobra.
_CANDIDATES: list[tuple[ColumnType, str | None]] = [
    (ColumnType.BIGINT, None),
    (ColumnType.NUMERIC, None),
    *((ColumnType.DATE, f) for f in DATE_FORMATS),
    *((ColumnType.TIMESTAMP, f) for f in TIMESTAMP_FORMATS),
]
_NUMERIC_TYPES = {ColumnType.BIGINT, ColumnType.NUMERIC}


class _ColumnInference:
    """Acompanha, bloco a bloco, quais tipos ainda servem para uma coluna."""

    def __init__(self, br_numbers: bool) -> None:
        self.br_numbers = br_numbers
        self.remaining = list(_CANDIDATES)
        self.seen_values = False

    def update(self, raw: pd.Series) -> None:
        if not self.remaining:
            return  # já é texto: nada mais a testar
        present = _clean(raw).dropna()
        if present.empty:
            return
        self.seen_values = True

        # Zero à esquerda (CEP, CPF) bloqueia só os tipos numéricos: 01/02/2025 é data
        if present.str.match(_LEADING_ZERO).any():
            self.remaining = [c for c in self.remaining if c[0] not in _NUMERIC_TYPES]

        # Rejeição rápida pela amostra; quem passa é conferido no bloco inteiro.
        # A amostra só muda a velocidade, nunca o resultado.
        sample = present.head(SAMPLE_SIZE)
        survivors = []
        for column_type, fmt in self.remaining:
            convert = _converter(column_type, fmt, self.br_numbers)
            if convert(sample) is not None and convert(present) is not None:
                survivors.append((column_type, fmt))
        self.remaining = survivors

    def result(self) -> tuple[ColumnType, str | None]:
        if not self.seen_values or not self.remaining:
            return ColumnType.TEXT, None
        return self.remaining[0]


def _column(df: pd.DataFrame, name: str) -> pd.Series:
    # df[nome] pode devolver DataFrame (se houver colunas repetidas), e os tipos
    # do pandas não sabem que aqui os nomes são únicos (normalize_column_names)
    return cast(pd.Series, df[name])


def _clean(raw: pd.Series) -> pd.Series:
    values = raw.str.strip()
    return values.where(values != "")  # vazio → nulo


def _convert(raw: pd.Series, column: Column, br_numbers: bool) -> pd.Series:
    values = _clean(raw)
    if column.type is ColumnType.TEXT:
        return values
    present = values.dropna()
    if present.empty:
        return pd.Series(index=values.index, dtype=_DTYPES[column.type])
    converted = _converter(column.type, column.date_format, br_numbers)(present)
    if converted is None:
        # A primeira passada garantiu que todos os valores convertem
        raise CSVParseError(f"Coluna '{column.name}' mudou entre as duas leituras.")
    # reindex devolve os vazios como nulo (<NA>, NaN ou NaT, conforme o tipo)
    return converted.reindex(values.index)


def _converter(column_type: ColumnType, fmt: str | None, br_numbers: bool) -> Converter:
    match column_type:
        case ColumnType.BIGINT:
            return partial(_to_bigint, br_numbers=br_numbers)
        case ColumnType.NUMERIC:
            return partial(_to_numeric, br_numbers=br_numbers)
        case ColumnType.DATE | ColumnType.TIMESTAMP if fmt is not None:
            return partial(_to_datetime, fmt=fmt)
    raise ValueError(f"Sem conversor para {column_type} ({fmt=})")


def _normalize_number(values: pd.Series, br_numbers: bool) -> pd.Series:
    if br_numbers:  # 1.234,56 → 1234.56
        values = values.str.replace(".", "", regex=False)
        values = values.str.replace(",", ".", regex=False)
    return values


def _to_bigint(values: pd.Series, br_numbers: bool) -> pd.Series | None:
    number = _normalize_number(values, br_numbers)
    if not number.str.fullmatch(_INTEGER).all():
        return None
    # astype("Int64") direto da string: to_numeric passaria por float
    # e perderia precisão acima de 2^53
    return number.astype("Int64")


def _to_numeric(values: pd.Series, br_numbers: bool) -> pd.Series | None:
    # to_numeric tem várias sobrecargas (escalar, lista, Series); com Series
    # de entrada a saída é Series, mas o checker não consegue deduzir sozinho
    number = cast(
        pd.Series, pd.to_numeric(_normalize_number(values, br_numbers), errors="coerce")
    )
    # to_numeric aceita "inf" e "infinity"; não queremos isso como número
    if number.isna().any() or number.abs().eq(float("inf")).any():
        return None
    return number


def _to_datetime(values: pd.Series, fmt: str) -> pd.Series | None:
    parsed = pd.to_datetime(values, format=fmt, errors="coerce")
    return None if parsed.isna().any() else parsed
