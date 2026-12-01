"""Application layer ports for Medical Services and Specialties."""

from __future__ import annotations

import abc


class IServiceUnitOfWork(abc.ABC):
    """Abstract interface for managing atomic persistence transactions."""

    @abc.abstractmethod
    def __enter__(self) -> IServiceUnitOfWork:
        raise NotImplementedError

    @abc.abstractmethod
    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        raise NotImplementedError

    @abc.abstractmethod
    def commit(self) -> None:
        """Commit the active transaction."""
        raise NotImplementedError

    @abc.abstractmethod
    def rollback(self) -> None:
        """Rollback the active transaction."""
        raise NotImplementedError
