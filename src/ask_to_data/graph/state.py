from dataclasses import dataclass, field

from ask_to_data.catalog.models import Catalog
from ask_to_data.errors.ErrorInfo import ErrorInfo
from ask_to_data.graph.types import ChartSpec
from ask_to_data.query.executor import QueryResult


@dataclass
class GraphState:
    question: str
    source_id: int
    catalog: Catalog | None = None
    generated_sql: str | None = None
    explanation: str | None = None
    attempts: int = 0
    validated_sql: str | None = None
    error: ErrorInfo | None = None
    result: QueryResult | None = None
    answer: str | None = None
    charts: list[ChartSpec] = field(default_factory=list)
