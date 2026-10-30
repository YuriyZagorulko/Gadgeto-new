"""
Custom exceptions for the Royal Toys price-list downloader.
"""


class ConfigurationError(Exception):
    """Raised when required configuration is missing or invalid."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)


class AuthenticationError(Exception):
    """Raised when authentication with Royal Toys fails."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)


class NetworkError(Exception):
    """Raised when transient DNS/network errors block the export flow."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)


class DownloadError(Exception):
    """Raised when downloading the price list fails.

    :param message: human-readable cause
    :param status_code: HTTP status code if the failure was an HTTP response
    """

    def __init__(self, message: str, status_code: int | None = None) -> None:
        self.message = message
        self.status_code = status_code
        super().__init__(self.message)


class GenerationFailed(Exception):
    """Raised when the export page cannot produce a ready-for-download link."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)


class GenerationTimeout(Exception):
    """Raised when export generation exceeds the allowed window.

    The task text sets this to 300 seconds for the whole flow.
    """

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(self.message)
