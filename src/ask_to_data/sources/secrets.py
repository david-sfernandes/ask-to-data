"""Criptografia das senhas de bancos externos (Fernet, chave no .env).

A senha digitada na tela precisa ficar guardada para as próximas consultas.
Ela vai para app.source_connections criptografada; a chave fica só no ambiente
(SOURCES_SECRET_KEY). Quem tem o banco sem o .env não lê as senhas.
"""

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr

from ask_to_data.config import Settings
from ask_to_data.errors import SecretKeyError

KEY_HELP = "Gere uma com `uv run ask-to-data gerar-chave` e coloque em SOURCES_SECRET_KEY no .env."


def generate_key() -> str:
    return Fernet.generate_key().decode()


def has_key(settings: Settings) -> bool:
    return settings.sources_secret_key is not None


def encrypt_password(settings: Settings, password: SecretStr) -> str:
    return _fernet(settings).encrypt(password.get_secret_value().encode()).decode()


def decrypt_password(settings: Settings, token: str) -> SecretStr:
    try:
        return SecretStr(_fernet(settings).decrypt(token.encode()).decode())
    except InvalidToken as error:
        raise SecretKeyError(
            "Não consegui ler a senha salva desta fonte: SOURCES_SECRET_KEY não é "
            "a mesma usada no cadastro. Exclua e cadastre a fonte de novo."
        ) from error


def _fernet(settings: Settings) -> Fernet:
    key = settings.sources_secret_key
    if key is None:
        raise SecretKeyError(f"Falta a chave das senhas de bancos externos. {KEY_HELP}")
    try:
        return Fernet(key.get_secret_value().encode())
    except ValueError as error:  # chave com formato errado
        raise SecretKeyError(f"SOURCES_SECRET_KEY inválida. {KEY_HELP}") from error
