from ask_to_data.errors.SourceError import SourceError


class SourceNotFoundError(SourceError):
    def __init__(self, source_id: int) -> None:
        super().__init__(
            f"Fonte de dados com id '{source_id}' não pode ser encontrada. Verifique o id."
        )
        self.source_id = source_id
