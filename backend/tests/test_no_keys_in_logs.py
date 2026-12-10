"""API keys must never reach the log: not in a URL, not in a request line."""
import logging



def test_httpx_request_lines_are_not_logged():
    import main  # noqa: F401  (sets up logging)
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)
