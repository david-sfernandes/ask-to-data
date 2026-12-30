"""Erros de fontes de dados: cadastro, importação e leitura de CSV."""


class SourceError(Exception):
    """Base dos erros de fonte de dados: a interface pode capturar só esta."""


class SourceNotFoundError(SourceError):
    """Não existe fonte com o id pedido (ex.: apagada em outra aba)."""

    source_id: int

    def __init__(self, source_id: int) -> None:
        super().__init__(
            f"Fonte de dados com id '{source_id}' não pode ser encontrada. "
            "Verifique o id."
        )
        self.source_id = source_id


class CSVImportError(SourceError):
    """A importação foi recusada; nada foi gravado no banco."""


class ExternalConnectionError(SourceError):
    """Não foi possível conectar ou ler o banco externo. A mensagem é para o
    usuário e nunca inclui a senha."""


class SecretKeyError(SourceError):
    """SOURCES_SECRET_KEY ausente, inválida ou diferente da usada ao cadastrar."""


class CSVParseError(ValueError):
    """O arquivo não pôde ser lido como CSV (vazio, sem cabeçalho...).

    Não herda de SourceError: é um erro interno do parser, que o importador
    converte em CSVImportError com o nome do arquivo na mensagem.
    """
