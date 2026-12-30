"""Exceções da aplicação, agrupadas por domínio.

    errors/source.py   cadastro e importação de fontes de dados
    errors/query.py    validação e execução das consultas geradas

Importe sempre daqui, não dos módulos internos:

    from ask_to_data.errors import QueryError, SourceNotFoundError

Assim os módulos podem ser reorganizados sem mudar quem usa.
"""

from ask_to_data.errors.query import ErrorKind, QueryError
from ask_to_data.errors.source import (
    CSVImportError,
    CSVParseError,
    SourceError,
    SourceNotFoundError,
)

__all__ = [
    "CSVImportError",
    "CSVParseError",
    "ErrorKind",
    "QueryError",
    "SourceError",
    "SourceNotFoundError",
]
