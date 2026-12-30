"""Bounded upstream reads. The caller owns the stream context and deadline."""

import asyncio
from dataclasses import dataclass
import zlib

import httpx

RESPONSE_LIMIT = 2 * 1024 * 1024
ERROR_LIMIT = 20_000
REQUEST_SECONDS = 90


@dataclass(frozen=True)
class Body:
    data: bytes
    truncated: bool = False


class EncodingError(ValueError):
    """Undecodable, ambiguous or unsupported content coding."""


def media_type(response: httpx.Response) -> str:
    return response.headers.get("content-type", "").partition(";")[0].strip().lower()


async def read_body(response: httpx.Response, limit: int, *, stop_at=None) -> Body:
    """Cap encoded and decoded bytes, including expansion in a single chunk."""
    if response.is_stream_consumed:
        # Some in-process transports provide an already decoded response.
        content = response.content
        end = stop_at(content[:limit]) if stop_at else None
        if end is not None:
            return Body(content[:end])
        return Body(content[:limit], len(content) > limit)
    coding = response.headers.get("content-encoding", "").lower().strip()
    if coding in ("", "identity"):
        decoder = None
    elif coding in ("gzip", "deflate"):
        decoder = zlib.decompressobj(31 if coding == "gzip" else 15)
    else:
        raise EncodingError
    seen = 0
    data = bytearray()
    async for chunk in response.aiter_raw():
        # A buffered transport can yield repeatedly without yielding control.
        await asyncio.sleep(0)
        seen += len(chunk)
        if not decoder and stop_at:
            # Bytes already buffered beyond the first terminal must not affect
            # the result. Inspect the permitted prefix before rejecting overflow.
            cap = min(RESPONSE_LIMIT, limit)
            data.extend(chunk[:cap - len(data)])
            end = stop_at(data)
            if end is not None:
                return Body(bytes(data[:end]))
            if seen > cap:
                return Body(bytes(data), True)
            continue
        if seen > RESPONSE_LIMIT:
            return Body(bytes(data), True)
        remaining = limit + 1 - len(data)
        try:
            part = decoder.decompress(chunk, remaining) if decoder else chunk[:remaining]
        except zlib.error:
            raise EncodingError from None
        data.extend(part)
        if len(data) > limit:
            return Body(bytes(data[:limit]), True)
        if decoder and decoder.unused_data:
            raise EncodingError
    if decoder and seen and not decoder.eof:
        raise EncodingError
    return Body(bytes(data))
