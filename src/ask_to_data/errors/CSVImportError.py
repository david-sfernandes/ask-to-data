from ask_to_data.errors.SourceError import SourceError


class CSVImportError(SourceError):
    """A importação foi recusada; nada foi gravado no banco."""
