"""Configuração do logging da aplicação.

Chamada UMA vez, pelo ponto de entrada (CLI e, depois, a interface). Os
outros módulos só criam o seu logger, sem configurar nada:

    logger = logging.getLogger(__name__)

O nome do arquivo é log.py, não logging.py: um módulo chamado logging
esconderia o logging da biblioteca padrão nos imports.
"""

import logging
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

# Bibliotecas que registram cada requisição em INFO: só avisos e erros delas
_NOISY_LOGGERS = ("httpx", "httpcore", "urllib3", "google_genai")


def configure_logging(log_dir: Path, level: int = logging.INFO) -> Path:
    """Grava os logs em log_dir/ask-to-data.log e devolve o caminho.

    Pode ser chamada de novo sem duplicar a saída: a configuração anterior é
    substituída (force=True). O Streamlit reexecuta o script a cada
    interação, então isso importa.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "ask-to-data.log"
    logging.basicConfig(
        filename=log_file,
        encoding="utf-8",
        level=level,
        format=LOG_FORMAT,
        force=True,
    )
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return log_file
