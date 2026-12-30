from dataclasses import dataclass

from ask_to_data.errors.ErrorKind import ErrorKind
from ask_to_data.errors.QueryError import QueryError


@dataclass(frozen=True)
class ErrorInfo:
    kind: ErrorKind
    message: str

    @classmethod
    def from_error(cls, error: QueryError) -> ErrorInfo:
        return cls(kind=error.kind, message=error.message)

    @classmethod
    def infrastructure(cls, message: str) -> ErrorInfo:
        return cls(kind=ErrorKind.INFRASTRUCTURE, message=message)
