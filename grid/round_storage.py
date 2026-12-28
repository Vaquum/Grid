"""Limen's gzip-jsonl-v1 and gzip-jsonl-v2 wire formats, without importing
its runtime. v2 (Limen 6.0) also moves a round's predictions and
probabilities to content-addressed blobs in round_signals/.

Offsets count compressed bytes. Publish a round only after its gzip trailer
validates; an unfinished last member can arrive in a later poll.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import zlib
from collections.abc import Callable, Iterable, Iterator
from typing import Any, BinaryIO, cast

FORMAT = "gzip-jsonl-v1"
FORMAT_V2 = "gzip-jsonl-v2"
COMPACT_FORMATS = (FORMAT, FORMAT_V2)
SIGNALS = "round_signals"
PLAIN = "round_data.jsonl"
COMPACT = PLAIN + ".gz"
RETAINED = "round_data.grid.jsonl.gz"
DESCRIPTOR = ".grid-retained.json"
MEMBER_LIMIT = 512 * 1024 * 1024
MARKET_LIMIT = 128 * 1024 * 1024
RETENTION_VERSIONS = frozenset(("5.29.0", "5.30.2", "6.0.1"))
Json = dict[str, Any]


def round_name(names: Iterable[str], metadata: Json) -> str:
    have = set(names)
    if DESCRIPTOR in have:
        return RETAINED
    storage = metadata.get("round_storage")
    if storage not in (None, *COMPACT_FORMATS) or {PLAIN, COMPACT} <= have:
        raise ValueError("Conflicting or unknown round storage")
    if (storage is None and (COMPACT in have or "round_market" in have)) \
            or (storage in COMPACT_FORMATS and PLAIN in have) \
            or (storage != FORMAT_V2 and SIGNALS in have):
        raise ValueError("Round storage conflicts with metadata")
    return COMPACT if storage in COMPACT_FORMATS else PLAIN


def round_path(directory: str) -> str:
    try:
        with open(os.path.join(directory, "metadata.json")) as stream:
            metadata: Any = json.load(stream)
    except FileNotFoundError:
        metadata = {}
    if not isinstance(metadata, dict):
        raise ValueError("Invalid round storage metadata")
    name = round_name(os.listdir(directory), cast(Json, metadata))
    return os.path.join(directory, name)


class Members:
    """Incremental gzip members; callback receives payload and wire offsets."""

    def __init__(self, emit: Callable[[bytes, int, int], None],
                 limit: int = MEMBER_LIMIT) -> None:
        self.emit = emit
        self.limit = limit
        self.offset = 0
        self.start = 0
        self.decoder = zlib.decompressobj(31)
        self.data = bytearray()

    def feed(self, chunk: bytes) -> None:
        while chunk:
            try:
                self.data.extend(self.decoder.decompress(
                    chunk, self.limit - len(self.data) + 1))
            except zlib.error as exc:
                raise ValueError("Corrupt gzip member at byte %d: %s"
                                 % (self.start, exc)) from exc
            if len(self.data) > self.limit:
                raise ValueError("Decompressed member size limit exceeded")
            unused = self.decoder.unused_data
            self.offset += len(chunk) - len(unused)
            if not self.decoder.eof:
                return
            self.emit(bytes(self.data), self.start, self.offset)
            self.start = self.offset
            self.data.clear()
            self.decoder = zlib.decompressobj(31)
            chunk = unused


def frames(stream: BinaryIO, *, compact: bool, tail: bool = True,
           limit: int = MEMBER_LIMIT) -> Iterator[tuple[bytes, int, int]]:
    """Complete records with offsets relative to the stream's initial seek."""
    if not compact:
        while raw := stream.readline(limit + 1):
            end = stream.tell()
            if len(raw) > limit:
                raise ValueError("Round size limit exceeded")
            if not raw.endswith(b"\n") and tail:
                return
            yield raw, end - len(raw), end
        return
    base = stream.tell()
    pending: list[tuple[bytes, int, int]] = []
    decoder = Members(lambda raw, start, end: pending.append(
        (raw, base + start, base + end)), limit)
    while chunk := stream.read(65536):
        decoder.feed(chunk)
        yield from pending
        pending.clear()
    if not tail and decoder.offset != decoder.start:
        raise ValueError("Incomplete gzip member")


def _finite_return(value: Any) -> bool:
    if value is None:
        return True
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _blob(read: Callable[[str], bytes], name: str) -> Any:
    raw = read(name)
    blobs = list(frames(io.BytesIO(raw), compact=True, tail=False,
                        limit=MARKET_LIMIT))
    if len(blobs) != 1:
        raise ValueError("Expected one gzip member in " + name)
    payload = blobs[0][0]
    if hashlib.sha256(payload).hexdigest() != \
            name.rsplit("/", 1)[-1].removesuffix(".json.gz"):
        raise ValueError("%s digest mismatch: %s" % (
            "Signal" if name.startswith(SIGNALS) else "Market", name))
    return json.loads(payload)


def _signal(value: Any) -> bool:
    if not isinstance(value, list):
        return False
    return all(v is None or type(v) in (bool, int) or (
        type(v) is float and math.isfinite(v)) for v in cast(list[Any], value))


def externalize_signals(record: Json, write: Callable[[str, bytes], None]
                        ) -> Json:
    """Replace each valid prediction and probability vector with the
    reference Limen's v2 writer gives it, passing every blob's path and
    payload to write."""
    for field in ("preds", "probs"):
        value: Any = record.get(field)
        if not _signal(value):
            continue
        payload = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode()
        digest = hashlib.sha256(payload).hexdigest()
        write(SIGNALS + "/" + digest + ".json.gz", payload)
        ref = {"sha256": digest, "count": len(cast(list[Any], value))}
        record = {(k + "_ref" if k == field else k): (ref if k == field else v)
                  for k, v in record.items()}
    return record


def restore_signals(record: Json, read: Callable[[str], bytes]) -> Json:
    """Hydrate v2 prediction and probability references after verifying
    each blob's digest and count, and that the vectors align."""
    fields = [f for f in ("preds", "probs") if f + "_ref" in record]
    if not fields:
        return record
    record = dict(record)
    for field in fields:
        ref: Any = record.pop(field + "_ref")
        if field in record or not isinstance(ref, dict) or \
                set(cast(Json, ref)) != {"sha256", "count"}:
            raise ValueError("Invalid %s reference" % field)
        digest: Any = cast(Json, ref)["sha256"]
        count: Any = cast(Json, ref)["count"]
        if not isinstance(digest, str) or \
                re.fullmatch("[0-9a-f]{64}", digest) is None or \
                type(count) is not int or count < 0:
            raise ValueError("Invalid %s reference" % field)
        value = _blob(read, SIGNALS + "/" + digest + ".json.gz")
        if not _signal(value) or len(value) != count:
            raise ValueError("Invalid %s payload or count" % field)
        record[field] = value
    lengths = {len(cast(list[Any], record[f])) for f in ("preds", "probs")
               if _signal(record.get(f))}
    execution: Any = record.get("execution")
    position: Any = cast(Json, execution).get("pos") \
        if isinstance(execution, dict) else None
    if isinstance(position, list):
        lengths.add(len(cast(list[Any], position)))
    if len(lengths) > 1:
        raise ValueError("Signal lengths differ from predictions or "
                         "execution alignment")
    return record


def restore(record: Json, read: Callable[[str], bytes]) -> Json:
    """Hydrate content-addressed signals and market after verifying bytes
    and shape."""
    record = restore_signals(record, read)
    if "market_ref" not in record:
        return record
    digest = record["market_ref"]
    if "market" in record or not isinstance(digest, str) or \
            re.fullmatch("[0-9a-f]{64}", digest) is None:
        raise ValueError("Invalid market reference")
    market: Any = _blob(read, "round_market/" + digest + ".json.gz")
    values: Any = cast(Json, market).get("ret") \
        if isinstance(market, dict) else None
    preds: Any = record.get("preds")
    if not isinstance(market, dict) or set(cast(Json, market)) != {"ret"} \
            or not isinstance(values, list):
        raise ValueError("Invalid market returns")
    returns = cast(list[Any], values)
    # Limen 5.30 can omit predictions while retaining execution/market.
    # Such records still need a verifiable per-bar alignment witness.
    if not isinstance(preds, list):
        execution: Any = record.get("execution")
        preds = cast(Json, execution).get("pos") \
            if isinstance(execution, dict) else None
        if not isinstance(preds, list):
            raise ValueError("Missing execution positions for "
                             "market alignment")
    if len(returns) != len(cast(list[Any], preds)) or any(
                not _finite_return(v) for v in returns):
        raise ValueError("Invalid market returns or prediction length")
    return {("market" if k == "market_ref" else k):
            (market if k == "market_ref" else v) for k, v in record.items()}


def read_local(directory: str, name: str) -> bytes:
    with open(os.path.join(directory, name), "rb") as stream:
        return stream.read()
