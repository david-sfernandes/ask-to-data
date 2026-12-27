import io
from dataclasses import dataclass
from typing import BinaryIO

from ask_to_data.sources.csv.parser import ColumnType


@dataclass(frozen=True)
class CSVFile:
    name: str
    """Nome original do arquivo, como 'reclamacoes.csv'. Vira o nome da tabela."""
    file: BinaryIO
    """Conteúdo, com suporte a seek: é lido duas vezes. Não é fechado aqui."""

    @classmethod
    def from_bytes(cls, name: str, data: bytes) -> CSVFile:
        return cls(name, io.BytesIO(data))

    @property
    def size(self) -> int:
        size = self.file.seek(0, io.SEEK_END)
        self.file.seek(0)
        return size


@dataclass(frozen=True)
class ImportedTable:
    table: str
    file: str
    rows: int
    skipped_rows: int
    column_types: dict[str, ColumnType]


@dataclass(frozen=True)
class ImportResult:
    source_id: int
    source_name: str
    schema: str
    version: int
    total_bytes: int
    tables: list[ImportedTable]
