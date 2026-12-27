"""Guardar e ler o catálogo de uma fonte (tabela app.source_catalogs).

Rodam na sessão recebida: quem chama controla a transação.
"""

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ask_to_data.catalog.models import Catalog
from ask_to_data.db.models import SourceCatalog


def save_catalog(
    session: Session, source_id: int, catalog: Catalog, *, import_version: int | None
) -> None:
    """Grava o catálogo, substituindo o anterior da fonte se houver."""
    values = {
        "source_id": source_id,
        "import_version": import_version,
        "generated_at": catalog.generated_at,
        "catalog": catalog.model_dump(mode="json"),
    }
    # INSERT ... ON CONFLICT DO UPDATE (upsert): numa instrução só, sem ler antes
    # para decidir entre INSERT e UPDATE
    statement = insert(SourceCatalog).values(values)
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[SourceCatalog.source_id],
            set_={k: statement.excluded[k] for k in values if k != "source_id"},
        )
    )


def load_catalog(session: Session, source_id: int) -> Catalog | None:
    row = session.get(SourceCatalog, source_id)
    # model_validate também confere se o JSON salvo ainda tem o formato atual
    return None if row is None else Catalog.model_validate(row.catalog)
