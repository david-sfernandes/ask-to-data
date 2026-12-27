import datetime as dt
import io

import pytest

from ask_to_data.sources.csv.parser import (
    ColumnType,
    CSVParseError,
    inspect_csv,
    iter_chunks,
    normalize_column_names,
    normalize_identifier,
    parse_csv,
)


def types(data: str, encoding: str = "utf-8") -> dict[str, ColumnType]:
    return parse_csv(data.encode(encoding)).column_types


def test_csv_brasileiro_com_ponto_e_virgula():
    result = parse_csv(
        b"Empresa;Valor Pago;Qtd;Data Abertura;CEP\n"
        b"Acme;1.234,56;3;31/12/2025;01310100\n"
        b"Beta;10,5;;01/02/2025;20040002\n"
    )
    assert result.delimiter == ";"
    assert result.column_types == {
        "empresa": ColumnType.TEXT,
        "valor_pago": ColumnType.NUMERIC,
        "qtd": ColumnType.BIGINT,
        "data_abertura": ColumnType.DATE,
        "cep": ColumnType.TEXT,
    }
    assert result.df["valor_pago"].tolist() == [1234.56, 10.5]
    assert result.df["qtd"].isna().tolist() == [False, True]
    assert result.df["cep"].tolist() == ["01310100", "20040002"]
    assert result.df["data_abertura"].dt.date.tolist() == [
        dt.date(2025, 12, 31),
        dt.date(2025, 2, 1),
    ]


def test_csv_internacional_com_virgula():
    assert types("price,when\n1.5,2025-01-31\n2,2025-02-01\n") == {
        "price": ColumnType.NUMERIC,
        "when": ColumnType.DATE,
    }


def test_encoding_cp1252_com_acento():
    result = parse_csv("Município;Total\nSão Paulo;10\n".encode("cp1252"))
    assert result.encoding == "cp1252"
    assert result.original_names == {"municipio": "Município", "total": "Total"}
    assert result.df["municipio"].tolist() == ["São Paulo"]


def test_bom_utf8_nao_vai_para_o_nome_da_coluna():
    result = parse_csv("\ufeffid;nome\n1;a\n".encode("utf-8"))
    assert list(result.column_types) == ["id", "nome"]


def test_timestamp():
    assert types("quando\n31/12/2025 10:30\n01/01/2026 00:00\n") == {
        "quando": ColumnType.TIMESTAMP
    }


def test_mistura_de_tipos_vira_texto():
    assert types("x\n10\nabc\n") == {"x": ColumnType.TEXT}


def test_coluna_toda_vazia_vira_texto():
    assert types("a;b\n1;\n2;\n") == {"a": ColumnType.BIGINT, "b": ColumnType.TEXT}


def test_zero_a_esquerda_nao_impede_data_nem_decimal():
    assert types("d;v\n01/02/2025;0,5\n05/03/2025;0\n") == {
        "d": ColumnType.DATE,
        "v": ColumnType.NUMERIC,
    }


def test_inteiro_grande_sem_perder_precisao():
    result = parse_csv(b"n\n9007199254740993\n\n")
    assert result.column_types == {"n": ColumnType.BIGINT}
    assert result.df["n"].tolist() == [9007199254740993]


def test_infinito_nao_e_numero():
    assert types("x\n1.5\ninf\n") == {"x": ColumnType.TEXT}


def test_linhas_com_colunas_erradas_sao_ignoradas():
    result = parse_csv(b"a;b\n1;2\n3\n4;5;6\n7;8\n")
    assert result.skipped_rows == 2
    assert result.df["a"].tolist() == [1, 7]


def test_quebra_de_linha_dentro_de_aspas():
    result = parse_csv(b'id;relato\n1;"linha 1\nlinha 2"\n')
    assert result.skipped_rows == 0
    assert result.df["relato"].tolist() == ["linha 1\nlinha 2"]


def test_so_cabecalho():
    result = parse_csv(b"a;b\n")
    assert len(result.df) == 0
    assert result.column_types == {"a": ColumnType.TEXT, "b": ColumnType.TEXT}


@pytest.mark.parametrize("data", [b"", b"\n\n", b";;\n1;2;3\n"])
def test_arquivo_sem_cabecalho(data):
    with pytest.raises(CSVParseError):
        parse_csv(data)


@pytest.mark.parametrize(
    ("original", "esperado"),
    [
        ("Data de Abertura", "data_de_abertura"),
        ("  Região/UF  ", "regiao_uf"),
        ("2025", "c_2025"),
        ("???", "coluna"),
        ("x" * 100, "x" * 63),
    ],
)
def test_normalize_identifier(original, esperado):
    assert normalize_identifier(original) == esperado


def test_nomes_repetidos_ganham_sufixo():
    assert normalize_column_names(["Nome", "nome", "NOME", ""]) == [
        "nome",
        "nome_2",
        "nome_3",
        "coluna",
    ]


def test_valor_invalido_depois_da_amostra_ainda_derruba_o_tipo():
    linhas = "\n".join(["10"] * 500 + ["abc"])
    assert types(f"x\n{linhas}\n") == {"x": ColumnType.TEXT}


# --- leitura em blocos --------------------------------------------------------
# chunk_rows pequeno força vários blocos com poucos dados


def test_valor_invalido_num_bloco_posterior_derruba_o_tipo():
    result = parse_csv(b"x;y\n1;10\n2;20\n3;abc\n", chunk_rows=2)
    assert result.column_types == {"x": ColumnType.BIGINT, "y": ColumnType.TEXT}
    assert result.df["y"].tolist() == ["10", "20", "abc"]


def test_zero_a_esquerda_num_bloco_posterior_bloqueia_numero():
    result = parse_csv(b"cep\n20040002\n30140071\n01310100\n", chunk_rows=2)
    assert result.column_types == {"cep": ColumnType.TEXT}
    assert result.df["cep"].tolist() == ["20040002", "30140071", "01310100"]


def test_coluna_vazia_em_um_bloco_inteiro():
    result = parse_csv(b"a;b\n1;\n2;\n3;4,5\n", chunk_rows=2)
    assert result.column_types == {"a": ColumnType.BIGINT, "b": ColumnType.NUMERIC}
    assert result.df["b"].isna().tolist() == [True, True, False]


def test_linhas_ignoradas_somadas_entre_blocos():
    result = parse_csv(b"a;b\n1;2\nx\n3;4\ny\n5;6\n", chunk_rows=1)
    assert result.skipped_rows == 2
    assert result.layout.rows == 3
    assert result.df["a"].tolist() == [1, 3, 5]


def test_byte_invalido_no_fim_do_arquivo_troca_o_encoding():
    # O TextIOWrapper decodifica aos poucos: o erro só aparece depois de
    # vários KB, e a leitura recomeça com cp1252
    data = b"nome\n" + b"Ana\n" * 10_000 + "São Paulo\n".encode("cp1252")
    result = parse_csv(data, chunk_rows=1000)
    assert result.encoding == "cp1252"
    assert result.df["nome"].iloc[-1] == "São Paulo"


def test_formato_de_data_decidido_na_primeira_passada():
    result = parse_csv(b"d\n2025-01-31\n2025-02-01\n", chunk_rows=1)
    assert result.layout.columns[0].date_format == "%Y-%m-%d"
    assert result.df["d"].dt.day.tolist() == [31, 1]


def test_arquivo_continua_aberto_e_reutilizavel():
    file = io.BytesIO(b"a\n1\n2\n")
    layout = inspect_csv(file)
    assert not file.closed
    assert sum(len(chunk) for chunk in iter_chunks(file, layout)) == 2
    assert not file.closed
