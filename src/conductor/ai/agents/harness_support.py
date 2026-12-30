"""Small helpers the agent harness modules share: a Conductor client and a bounded cache."""

from __future__ import annotations

import functools
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, Optional

# Entries kept in each per-execution cache of a worker process; the oldest goes first.
CACHE_LIMIT = 1024

# Clients kept per process, one per Configuration and client type.
CLIENT_CACHE_SIZE = 32

# The Configuration a caller outside a worker passed in; see using().
_configuration: ContextVar[Optional[Any]] = ContextVar("harness_configuration", default=None)


def put(cache: Dict[Any, Any], key: Any, value: Any) -> None:
    """Store *value*, dropping the oldest entry first when *cache* is full.

    Dropping one entry, not all, keeps the other runs' listings and parent
    chains, so a full cache does not make every run read its files again.
    No lock: threads writing at once may pass the limit by a few entries.
    """
    if len(cache) >= CACHE_LIMIT:
        try:
            cache.pop(next(iter(cache)), None)
        except (StopIteration, RuntimeError):  # another thread changed the cache meanwhile
            pass
    cache[key] = value


@contextmanager
def using(configuration: Optional[Any]) -> Iterator[None]:
    """Make the harness clients use *configuration* inside the block; None keeps the default."""
    token = _configuration.set(configuration)
    try:
        yield
    finally:
        _configuration.reset(token)


def _worker_configuration() -> Optional[Any]:
    """The Configuration of the worker running the current task, or None outside a task."""
    from conductor.client.context.task_context import current_task_context

    task = current_task_context()
    return task.configuration if task is not None else None


# Configuration() read from the environment, made on first use.
_default: Optional[Any] = None


def client(getter: str) -> Any:
    """A Conductor client, ``OrkesClients(configuration).<getter>()``, for the current Configuration.

    The Configuration is, in order: the one a caller passed to :func:`using`,
    the one of the worker running the current task (the runtime's own), or one
    read from the environment.
    """
    global _default
    config = _configuration.get() or _worker_configuration()
    if config is None:
        if _default is None:
            from conductor.client.configuration.configuration import Configuration

            _default = Configuration()
        config = _default
    return _cached_client(config, getter)


def file_client() -> Any:
    """The file client for the current Configuration."""
    return client("get_file_client")


def workflow_client() -> Any:
    """The workflow client for the current Configuration."""
    return client("get_workflow_client")


def task_client() -> Any:
    """The task client for the current Configuration."""
    return client("get_task_client")


@functools.lru_cache(maxsize=CLIENT_CACHE_SIZE)
def _cached_client(configuration: Any, getter: str) -> Any:
    """One client per Configuration object and client type, reused across calls.

    A new client opens a new connection: against a remote HTTPS server that
    costs a TLS handshake, about 160 ms a call measured on 2026-12-22, and a
    tool call makes several requests. A Configuration compares by identity, so
    two Configurations never share a client.
    """
    from conductor.client.orkes_clients import OrkesClients

    return getattr(OrkesClients(configuration=configuration), getter)()
