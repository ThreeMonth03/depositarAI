"""Cache repeated full-text parsing during a single turn."""

from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from functools import lru_cache, wraps
from typing import TypeVar, cast

_Parser = Callable[[str], object]
_ParserFunc = TypeVar("_ParserFunc", bound=_Parser)


class _TurnCache:
    def __init__(self) -> None:
        self.parsers: dict[_Parser, _Parser] | None = {}


_turn_cache: ContextVar[_TurnCache | None] = ContextVar(
    "calendar_turn_cache", default=None
)


@contextmanager
def parser_cache() -> Iterator[None]:
    """Keep full-text parser results only while the block is running."""
    cache = _TurnCache()
    token = _turn_cache.set(cache)
    try:
        yield
    finally:
        # Child tasks may still have a copy of the context.
        cache.parsers = None
        _turn_cache.reset(token)


@asynccontextmanager
async def calendar_turn_cache() -> AsyncIterator[None]:
    """Keep full-text parser results only while one turn is running."""
    with parser_cache():
        yield


def _memoize_for_turn(parse: _ParserFunc) -> _ParserFunc:
    @wraps(parse)
    def cached(query: str) -> object:
        cache = _turn_cache.get()
        parsers = cache.parsers if cache is not None else None
        if parsers is None:
            return parse(query)
        if parse not in parsers:
            parsers[parse] = lru_cache(maxsize=32)(parse)
        return parsers[parse](query)

    # The wrapper preserves the signature of the parser it wraps.
    return cast(_ParserFunc, cached)
