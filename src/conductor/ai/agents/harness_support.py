"""Small helpers the agent harness modules share: a lazy client and a bounded cache."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, Iterator, Optional

# Entries kept in each per-execution cache of a worker process before it is cleared.
CACHE_LIMIT = 1024

# The Configuration a caller outside a worker passed in; see using().
_configuration: ContextVar[Optional[Any]] = ContextVar("harness_configuration", default=None)


def put(cache: Dict[Any, Any], key: Any, value: Any) -> None:
    """Store *value*, clearing *cache* first when it is full.

    No lock: threads writing at once may pass the limit by a few entries
    until the next call clears the cache.
    """
    if len(cache) >= CACHE_LIMIT:
        cache.clear()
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
    from conductor.client.context.task_context import _task_context_var

    task = _task_context_var.get()
    return task.configuration if task is not None else None


class LazyClient:
    """A Conductor client per Configuration, made on first use.

    The Configuration is, in order: the one a caller passed to :func:`using`,
    the one of the worker running the current task (the runtime's own), or a
    default ``Configuration()`` read from the environment.
    """

    def __init__(self, getter: str):
        self._getter = getter  # the OrkesClients method that makes the client
        self._default = None
        # id(configuration) -> (configuration, client). The entry holds the
        # Configuration, so its id is not reused while the entry exists.
        self._clients: Dict[int, Any] = {}

    def _configuration(self):
        config = _configuration.get() or _worker_configuration()
        if config is not None:
            return config
        if self._default is None:
            from conductor.client.configuration.configuration import Configuration

            self._default = Configuration()
        return self._default

    def get(self):
        """The client for the current Configuration.

        No lock: threads asking at once for a new Configuration may each make
        a client; the last one stored is kept.
        """
        config = self._configuration()
        found = self._clients.get(id(config))
        if found is None:
            from conductor.client.orkes_clients import OrkesClients

            client = getattr(OrkesClients(configuration=config), self._getter)()
            found = (config, client)
            put(self._clients, id(config), found)
        return found[1]
