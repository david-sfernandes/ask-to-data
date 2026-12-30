from ask_to_data.errors.ErrorKind import ErrorKind


class QueryError(Exception):
    """A mensagem é escrita para o LLM ler na correção e para o usuário ver."""

    kind: ErrorKind
    message: str

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
