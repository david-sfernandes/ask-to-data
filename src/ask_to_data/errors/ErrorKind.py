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
