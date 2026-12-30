from decimal import Decimal
from typing import Any

from ask_to_data.graph.types import ChartSpec
from ask_to_data.query.executor import QueryResult

MAX_CHARTS = 3


def _is_numeric(rows: list[tuple[Any, ...]], column_index: int) -> bool:
    """Se os valores presentes (não nulos) na coluna são todos números."""
    values = [row[column_index] for row in rows if row[column_index] is not None]
    return bool(values) and all(
        isinstance(v, (int, float, Decimal)) and not isinstance(v, bool) for v in values
    )


def valid_charts(specs: list[ChartSpec], result: QueryResult) -> list[ChartSpec]:
    """Os gráficos que dá para desenhar com este resultado (no máximo 3)."""
    columns = set(result.columns)
    numeric = {c for i, c in enumerate(result.columns) if _is_numeric(result.rows, i)}

    valid = [
        spec
        for spec in specs
        if {spec.x, spec.y} <= columns
        and (spec.color is None or spec.color in columns)
        and spec.x != spec.y
        and spec.y in numeric
        and (spec.type != "scatter" or spec.x in numeric)
    ]
    return valid[:MAX_CHARTS]
