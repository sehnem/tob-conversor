from __future__ import annotations

import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Literal, overload

if TYPE_CHECKING:
    import duckdb
    import pandas as pd
    import polars as pl

from tob._core import FrameStats, Header, to_parquet
from tob._core import read_header as _read_header
from tob._core import scan_frames as _scan_frames
from tob._lazy import TobLazyFrame
from tob.duckdb import open_tob

__all__ = [
    "FrameStats",
    "Header",
    "TobLazyFrame",
    "open_tob",
    "read_header",
    "read_tob",
    "read_tob_chunks",
    "scan_frames",
    "scan_tob",
    "to_parquet",
]


def read_header(path: str | Path) -> Header:
    """Parse the 6-line ASCII TOB header without reading binary data."""
    return _read_header(str(Path(path)))


def scan_frames(path: str | Path) -> FrameStats:
    """Report what a file's frames are, without decoding any measurements.

    A TOB3 file is a pre-allocated ring buffer, so most of a card image is
    usually *not* data: past the logger's write pointer it holds whatever was
    there before.  This walks the frames and counts them, which answers two
    questions a row count cannot:

    * ``frames_accepted == 0`` — the declared table was never written to this
      card.  An empty file, not a mislabelled or unreadable one.
    * ``recovered`` — the rows that are there came from the second, widened
      pass over a damaged fragment rather than from a clean read, so they are
      worth flagging in a provenance log.

    Examples
    --------
    >>> stats = tob.scan_frames("card.dat")  # doctest: +SKIP
    >>> stats.frames_accepted, stats.frames_read  # doctest: +SKIP
    (620883, 2055272)
    """
    return _scan_frames(str(Path(path)))


@overload
def read_tob(
    path: str | Path,
    *,
    engine: Literal["pandas"] = ...,
    include_record: bool = ...,
    utc: bool = ...,
) -> pd.DataFrame: ...
@overload
def read_tob(
    path: str | Path, *, engine: Literal["polars"], include_record: bool = ..., utc: bool = ...
) -> pl.DataFrame: ...
@overload
def read_tob(
    path: str | Path, *, engine: Literal["duckdb"], include_record: bool = ..., utc: bool = ...
) -> duckdb.DuckDBPyRelation: ...
def read_tob(
    path: str | Path,
    *,
    engine: Literal["pandas", "polars", "duckdb"] = "pandas",
    include_record: bool = False,
    utc: bool = True,
) -> pd.DataFrame | pl.DataFrame | duckdb.DuckDBPyRelation:
    """Read a TOB file eagerly into a DataFrame.

    Parameters
    ----------
    path:
        Path to the TOB binary file.
    engine:
        Output format — ``"pandas"``, ``"polars"``, or ``"duckdb"``.
    include_record:
        Include the logger RECORD number as a column.
    utc:
        When ``False``, strip the UTC timezone from the TIMESTAMP column so it
        becomes a naive datetime.  The values are not shifted — they remain UTC.
    """
    from tob._arrow import ipc_bytes_to_pandas, ipc_bytes_to_polars
    from tob._core import to_arrow_ipc

    ipc_bytes = to_arrow_ipc(str(Path(path)), include_record)
    if not ipc_bytes:
        raise ValueError(f"No data written from {path!r} — file may be empty or invalid")

    if engine == "pandas":
        return _strip_utc_pandas(ipc_bytes_to_pandas(ipc_bytes), utc=utc)
    elif engine == "polars":
        return _strip_utc_polars(ipc_bytes_to_polars(ipc_bytes), utc=utc)
    elif engine == "duckdb":
        return _read_duckdb(ipc_bytes_to_polars(ipc_bytes))
    else:
        raise ValueError(f"Unknown engine {engine!r}. Choose 'pandas', 'polars', or 'duckdb'")


def scan_tob(
    path: str | Path,
    *,
    include_record: bool = False,
) -> TobLazyFrame:
    """Return a lazy Polars frame backed by a temporary Arrow IPC file.

    The IPC file is kept on disk until the ``TobLazyFrame`` is garbage-
    collected or explicitly closed.  Use as a context manager for deterministic
    cleanup::

        with tob.scan_tob("data.dat") as lf:
            result = lf.filter(pl.col("AirTC") > 20).collect()
    """
    from tob._core import to_arrow_ipc_file_py

    path = Path(path)
    tmpdir = tempfile.TemporaryDirectory()
    try:
        out_path = Path(tmpdir.name) / "data.arrow"
        rows = to_arrow_ipc_file_py(str(path), str(out_path), include_record)
        if rows == 0:
            tmpdir.cleanup()
            raise ValueError(f"No data written from {path!r} — file may be empty or invalid")
        import polars as pl

        frame = pl.scan_ipc(out_path)
        return TobLazyFrame(frame, tmpdir)
    except Exception:
        tmpdir.cleanup()
        raise


def read_tob_chunks(
    path: str | Path,
    *,
    chunksize: int = 65536,
    include_record: bool = False,
    utc: bool = True,
) -> Iterator[pd.DataFrame]:
    """Iterate over a TOB file in chunks, yielding one pandas DataFrame per batch.

    Suitable for files larger than available RAM: only one batch is held in
    memory at a time.

    Parameters
    ----------
    path:
        Path to the TOB binary file.
    chunksize:
        Approximate number of rows per yielded DataFrame.
    include_record:
        Include the logger RECORD number as a column.
    utc:
        When ``False``, strip the UTC timezone from the TIMESTAMP column.
    """
    from tob._arrow import ipc_stream_chunk_to_pandas
    from tob._core import TobReader

    for chunk_bytes in TobReader(str(Path(path)), include_record, chunksize):
        yield _strip_utc_pandas(ipc_stream_chunk_to_pandas(chunk_bytes), utc=utc)


# ── Engine implementations ────────────────────────────────────────────────────


def _strip_utc_pandas(df: pd.DataFrame, *, utc: bool) -> pd.DataFrame:
    if not utc:
        df["TIMESTAMP"] = df["TIMESTAMP"].dt.tz_convert(None)
    return df


def _strip_utc_polars(df: pl.DataFrame, *, utc: bool) -> pl.DataFrame:
    if not utc:
        import polars as pl

        df = df.with_columns(pl.col("TIMESTAMP").dt.replace_time_zone(None))
    return df


class _ArrowStream:
    """Hands a Polars frame to DuckDB through the Arrow C stream interface.

    Registering the frame itself makes DuckDB convert it with PyArrow.  This wrapper
    exposes only ``__arrow_c_stream__``, so no PyArrow is needed, and each scan asks
    Polars for a fresh stream, so the relation can run more than once.
    """

    def __init__(self, frame: pl.DataFrame) -> None:
        self._frame = frame

    def __arrow_c_stream__(self, requested_schema: object = None) -> object:
        return self._frame.__arrow_c_stream__(requested_schema)


def _read_duckdb(frame: pl.DataFrame) -> duckdb.DuckDBPyRelation:
    import duckdb

    conn = duckdb.connect()
    conn.register("tob_data", _ArrowStream(frame))
    return conn.sql("SELECT * FROM tob_data")
