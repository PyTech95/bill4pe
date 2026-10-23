"""Legacy credential compatibility must not add query tokens to app logs."""
import logging
from core.logging_filters import QueryStringRedaction, install_query_redaction


def test_uvicorn_query_is_removed_without_losing_method_route_and_status():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1", "GET", "/api/reports/one/pdf?token=DO_NOT_LOG_TEST_CREDENTIAL&x=1", "1.1", 200), None)
    assert QueryStringRedaction().filter(record)
    assert "DO_NOT_LOG" not in record.getMessage() and "?" not in record.getMessage()
    assert "GET /api/reports/one/pdf" in record.getMessage() and "200" in record.getMessage()


def test_redaction_install_is_idempotent_and_other_record_shapes_stay_usable():
    logger = logging.getLogger("uvicorn.access")
    previous = list(logger.filters)
    try:
        install_query_redaction(); install_query_redaction()
        assert sum(isinstance(item, QueryStringRedaction) for item in logger.filters) == 1
        record = logging.LogRecord("example", logging.INFO, "", 0, "message %s", ("safe",), None)
        assert QueryStringRedaction().filter(record) and record.getMessage() == "message safe"
    finally:
        logger.filters[:] = previous
