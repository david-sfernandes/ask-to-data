"""Criptografia das senhas de bancos externos (sources/secrets.py)."""

import pytest
from pydantic import SecretStr

from ask_to_data.config import Settings
from ask_to_data.errors import SecretKeyError
from ask_to_data.sources.secrets import decrypt_password, encrypt_password, generate_key


def _settings(key: str | None) -> Settings:
    # model_construct: sem ler o .env nem validar os campos obrigatórios do banco
    return Settings.model_construct(
        sources_secret_key=SecretStr(key) if key is not None else None
    )


def test_ida_e_volta():
    settings = _settings(generate_key())

    token = encrypt_password(settings, SecretStr("s3nh@ secreta"))

    assert "s3nh@" not in token
    assert decrypt_password(settings, token).get_secret_value() == "s3nh@ secreta"


def test_mesma_senha_gera_textos_diferentes():
    # Fernet usa um IV aleatório: o texto salvo não revela senhas repetidas
    settings = _settings(generate_key())
    assert encrypt_password(settings, SecretStr("x")) != encrypt_password(
        settings, SecretStr("x")
    )


def test_chave_diferente_nao_decripta():
    token = encrypt_password(_settings(generate_key()), SecretStr("x"))

    with pytest.raises(SecretKeyError, match="não é a mesma"):
        decrypt_password(_settings(generate_key()), token)


def test_sem_chave():
    with pytest.raises(SecretKeyError, match="gerar-chave"):
        encrypt_password(_settings(None), SecretStr("x"))


def test_chave_com_formato_invalido():
    with pytest.raises(SecretKeyError, match="inválida"):
        encrypt_password(_settings("curta-demais"), SecretStr("x"))
