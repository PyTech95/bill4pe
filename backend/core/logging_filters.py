"""Keep legacy download query credentials out of Uvicorn access messages."""
import logging


class QueryStringRedaction(logging.Filter):
    def filter(self, record):
        # Uvicorn's access record is (client, method, full_path, version, status).
        # Keep route/status diagnostics, while dropping every query parameter.
        if isinstance(record.args, tuple) and len(record.args) >= 3 and isinstance(record.args[2], str):
            parts = list(record.args)
            parts[2] = parts[2].split("?", 1)[0]
            record.args = tuple(parts)
        return True


def install_query_redaction():
    logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, QueryStringRedaction) for item in logger.filters):
        logger.addFilter(QueryStringRedaction())
