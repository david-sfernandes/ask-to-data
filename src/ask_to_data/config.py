"""Configurações da aplicação, lidas do ambiente e do arquivo .env."""

from functools import cache
from typing import Literal

from psycopg.conninfo import make_conninfo
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str

    app_db_user: str
    app_db_password: SecretStr
    readonly_db_user: str
    readonly_db_password: SecretStr

    # Soma dos arquivos de uma fonte de CSV (decisão 5)
    max_source_size_mb: int = 50

    # Chave Fernet que criptografa as senhas de bancos externos guardadas no
    # banco da aplicação. Gere com: uv run ask-to-data gerar-chave
    sources_secret_key: SecretStr | None = None

    llm_provider: Literal["google", "offline"] = "google"
    """offline: modelo falso, sem API (SELECT * da primeira tabela). Serve para
    testar a interface sem chave nem custo."""
    llm_model: str = "gemini-3.8-flash"
    google_api_key: SecretStr | None = None

    @property
    def model_label(self) -> str:
        """Modelo que responde, como fica no histórico."""
        return "offline" if self.llm_provider == "offline" else self.llm_model

    @property
    def max_source_bytes(self) -> int:
        return self.max_source_size_mb * 1024 * 1024

    @property
    def app_db_url(self) -> URL:
        """URL do SQLAlchemy para o usuário da aplicação.

        URL.create escapa a senha: concatenar numa string quebraria com '@' ou '/'.
        """
        return URL.create(
            "postgresql+psycopg",
            username=self.app_db_user,
            password=self.app_db_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )

    @property
    def readonly_conninfo(self) -> str:
        """String de conexão do psycopg para o usuário somente leitura.

        make_conninfo escapa os valores (senha com espaço ou aspas não quebra).
        """
        return make_conninfo(
            user=self.readonly_db_user,
            password=self.readonly_db_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            dbname=self.postgres_db,
        )


@cache
def get_settings() -> Settings:
    # Os campos obrigatórios vêm do ambiente; o type checker pode reclamar
    # da chamada sem argumentos, mas é assim que o pydantic-settings funciona
    return Settings()  # pyright: ignore[reportCallIssue]
