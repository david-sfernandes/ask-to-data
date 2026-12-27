"""Leitura de CSV para DataFrame, com inferência de tipos conservadora.

Regras em docs/decisoes.md (decisão 3). Resumo:
- encoding: UTF-8, senão cp1252, senão latin-1 (que nunca falha);
- separador: csv.Sniffer; se for ';', números no formato brasileiro (1.234,56);
- cada coluna recebe o primeiro tipo que converte TODOS os valores não vazios:
  bigint → numeric → date → timestamp → text;
- valores com zero à esquerda (CEP, CPF) impedem tipos numéricos;
- linhas com número de colunas diferente do cabeçalho são ignoradas e contadas.

Este módulo não fala com o banco: só transforma bytes em DataFrame + tipos.
"""

import csv
import io
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial

import pandas as pd

ENCODINGS = ("utf-8-sig", "cp1252", "latin-1")
DELIMITERS = ";,\t|"
SNIFF_SAMPLE_CHARS = 64 * 1024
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


class CSVParseError(ValueError):
    """O arquivo não pôde ser lido como CSV (vazio, sem cabeçalho...)."""


@dataclass(frozen=True)
class ParsedCSV:
    df: pd.DataFrame
    """Colunas já convertidas e com nomes normalizados. Vazio vira nulo."""
    column_types: dict[str, ColumnType]
    """Nome normalizado → tipo inferido, na ordem das colunas."""
    original_names: dict[str, str]
    """Nome normalizado → cabeçalho original (útil para descrições do catálogo)."""
    encoding: str
    delimiter: str
    skipped_rows: int
    """Linhas ignoradas por terem número de colunas diferente do cabeçalho."""


def parse_csv(data: bytes) -> ParsedCSV:
    """Lê o conteúdo de um CSV e infere o tipo de cada coluna."""
    text, encoding = _decode(data)
    delimiter = _detect_delimiter(text)

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    header = next(reader, None)
    if not header or all(not name.strip() for name in header):
        raise CSVParseError("Arquivo vazio ou sem cabeçalho.")

    rows: list[list[str]] = []
    skipped = 0
    for row in reader:
        if not row:  # linha em branco
            continue
        if len(row) != len(header):
            skipped += 1
            continue
        rows.append(row)

    names = normalize_column_names(header)
    raw = pd.DataFrame(rows, columns=names, dtype=str)

    br_numbers = delimiter == ";"
    column_types: dict[str, ColumnType] = {}
    converted: dict[str, pd.Series] = {}
    for name in names:
        column_type, series = _infer_column(raw[name], br_numbers)
        column_types[name] = column_type
        converted[name] = series

    return ParsedCSV(
        df=pd.DataFrame(converted, index=raw.index),
        column_types=column_types,
        original_names=dict(zip(names, header)),
        encoding=encoding,
        delimiter=delimiter,
        skipped_rows=skipped,
    )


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


def _decode(data: bytes) -> tuple[str, str]:
    for encoding in ENCODINGS:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise AssertionError("latin-1 decodifica qualquer sequência de bytes")


def _detect_delimiter(text: str) -> str:
    sample = text[:SNIFF_SAMPLE_CHARS]
    # Não cortar a amostra no meio de uma linha, o que confunde o Sniffer
    if len(text) > SNIFF_SAMPLE_CHARS and "\n" in sample:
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


# Um conversor recebe só valores não vazios e devolve a Series convertida,
# ou None se ALGUM valor não converter
type Converter = Callable[[pd.Series], pd.Series | None]


def _infer_column(raw: pd.Series, br_numbers: bool) -> tuple[ColumnType, pd.Series]:
    values = raw.str.strip()
    values = values.where(values != "")  # vazio → nulo
    present = values.dropna()
    if present.empty:
        return ColumnType.TEXT, values

    # Zero à esquerda (CEP, CPF) bloqueia só os tipos numéricos: 01/02/2025 é data
    allow_numbers = not present.str.match(_LEADING_ZERO).any()

    # Rejeição rápida: um tipo que falha na amostra não é testado na coluna
    # inteira. Quem passa na amostra ainda é conferido em todos os valores,
    # então a amostra só afeta a velocidade, nunca o resultado.
    sample = present.head(SAMPLE_SIZE)
    for column_type, convert in _candidates(br_numbers, allow_numbers):
        if convert(sample) is None:
            continue
        converted = convert(present)
        if converted is not None:
            # reindex devolve os vazios como nulo (<NA>, NaN ou NaT, conforme o tipo)
            return column_type, converted.reindex(values.index)

    return ColumnType.TEXT, values


def _candidates(
    br_numbers: bool, allow_numbers: bool
) -> list[tuple[ColumnType, Converter]]:
    """Tipos a testar, na ordem de preferência. TEXT não entra: é o que sobra."""
    candidates: list[tuple[ColumnType, Converter]] = []
    if allow_numbers:
        candidates += [
            (ColumnType.BIGINT, partial(_to_bigint, br_numbers=br_numbers)),
            (ColumnType.NUMERIC, partial(_to_numeric, br_numbers=br_numbers)),
        ]
    candidates += [
        (ColumnType.DATE, partial(_to_datetime, fmt=f)) for f in DATE_FORMATS
    ]
    candidates += [
        (ColumnType.TIMESTAMP, partial(_to_datetime, fmt=f)) for f in TIMESTAMP_FORMATS
    ]
    return candidates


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
    number = pd.to_numeric(_normalize_number(values, br_numbers), errors="coerce")
    # to_numeric aceita "inf" e "infinity"; não queremos isso como número
    if number.isna().any() or number.abs().eq(float("inf")).any():
        return None
    return number


def _to_datetime(values: pd.Series, fmt: str) -> pd.Series | None:
    parsed = pd.to_datetime(values, format=fmt, errors="coerce")
    return None if parsed.isna().any() else parsed
