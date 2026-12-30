"""Erros das consultas geradas pelo LLM: o tipo decide o caminho no grafo."""

from enum import StrEnum


class ErrorKind(StrEnum):
    INVALID = "invalid"
    """O LLM pode corrigir (coluna errada, sintaxe): volta para gerar o SQL."""
    SECURITY = "security"
    """Tentativa de fazer algo não permitido: encerra, sem nova tentativa."""
    TIMEOUT = "timeout"
    """A consulta passou do tempo limite: encerra com aviso."""
    INFRASTRUCTURE = "infrastructure"
    """Banco fora do ar, conexão caiu: encerra; não é culpa do SQL."""


class QueryError(Exception):
    """A mensagem é escrita para o LLM ler na correção e para o usuário ver."""

    kind: ErrorKind
    message: str

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
