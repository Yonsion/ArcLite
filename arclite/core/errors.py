"""Unified exception hierarchy for ArcLite."""

from __future__ import annotations


class ArcLiteError(Exception):
    """Base exception for all ArcLite domain and engine errors."""


class EngineError(ArcLiteError):
    """Raised when an underlying GIS engine operation fails."""


class ValidationError(ArcLiteError):
    """Raised when schema, SQL, or cell pre-validation fails."""


class SchemaLockError(EngineError):
    """Raised when a dataset is locked by another process."""


class DriverMissingError(EngineError):
    """Raised when a required external driver (e.g. 64-bit Access ODBC) is missing."""


class CancelledError(ArcLiteError):
    """Raised when a background task is cancelled by the user."""


class PartialCommitError(EngineError):
    """Raised when a non-transactional sequential commit fails mid-batch."""

    def __init__(self, committed_fids: list[int], failed_fid: int, message: str) -> None:
        self.committed_fids = list(committed_fids)
        self.failed_fid = failed_fid
        self.message = message
        super().__init__(
            f"Commit aborted at OID {failed_fid} after {len(self.committed_fids)} committed: {message}"
        )
