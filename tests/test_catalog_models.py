"""Testes do contrato do catálogo (sem banco)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from ask_to_data.catalog.models import (
    Catalog,
    Column,
    ColumnRef,
    ColumnStats,
    Relation,
    RelationKind,
    Table,
)


def make_catalog() -> Catalog:
    return Catalog(
        schema_name="src_anatel",
        include_values=True,
        generated_at=datetime(2026, 12, 27, tzinfo=UTC),
        tables=[
            Table(
                name="reclamacoes",
                estimated_rows=81_113,
                columns=[
                    Column(
                        name="marca",
                        data_type="text",
                        nullable=True,
                        description="Marca",
                        stats=ColumnStats(
                            estimated_distinct=12,
                            null_fraction=0.0,
                            common_values=["CLARO", "VIVO", "TIM"],
                        ),
                    ),
                    Column(name="co_municipio", data_type="bigint", nullable=True),
                ],
            ),
            Table(
                name="municipios",
                columns=[
                    Column(name="co_municipio", data_type="bigint", nullable=False)
                ],
            ),
        ],
        relations=[
            Relation(
                source=ColumnRef(table="reclamacoes", column="co_municipio"),
                target=ColumnRef(table="municipios", column="co_municipio"),
                kind=RelationKind.INFERRED,
            )
        ],
    )


def test_ida_e_volta_pelo_json_preserva_tudo():
    """É assim que o catálogo vai para o JSONB e volta."""
    catalog = make_catalog()
    data = catalog.model_dump(mode="json")

    assert data["relations"][0]["kind"] == "inferred"  # enum vira texto no JSON
    assert Catalog.model_validate(data) == catalog


def test_busca_de_tabela_e_coluna():
    catalog = make_catalog()
    table = catalog.table("reclamacoes")

    assert table is not None
    assert table.column("marca") is not None
    assert table.column("nao_existe") is None
    assert catalog.table("nao_existe") is None


def test_campo_desconhecido_no_json_e_erro():
    data = make_catalog().model_dump(mode="json")
    data["tables"][0]["campo_novo"] = 1

    with pytest.raises(ValidationError, match="campo_novo"):
        Catalog.model_validate(data)


def test_catalogo_nao_pode_ser_alterado_depois_de_gerado():
    catalog = make_catalog()
    with pytest.raises(ValidationError):
        catalog.schema_name = "outro"  # type: ignore[misc]


def test_relacao_formata_referencia():
    relation = make_catalog().relations[0]
    assert f"{relation.source} → {relation.target}" == (
        "reclamacoes.co_municipio → municipios.co_municipio"
    )
