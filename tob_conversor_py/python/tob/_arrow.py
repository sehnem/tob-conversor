"""Arrow IPC bytes from the Rust core, turned into frames.

Polars reads the IPC bytes itself, so the default install needs no PyArrow.  PyArrow
is imported only by the pandas path, which goes through ``Table.to_pandas``; it ships
with the ``tob[pandas]`` extra.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    import pandas as pd


def ipc_bytes_to_polars(ipc_bytes: bytes) -> pl.DataFrame:
    """Deserialize Arrow IPC File bytes to a Polars DataFrame."""
    return pl.read_ipc(io.BytesIO(ipc_bytes))


def ipc_bytes_to_pandas(ipc_bytes: bytes) -> pd.DataFrame:
    """Deserialize Arrow IPC File bytes to a pandas DataFrame."""
    pa = _pyarrow()
    return pa.ipc.open_file(io.BytesIO(ipc_bytes)).read_all().to_pandas()


def ipc_stream_chunk_to_pandas(chunk_bytes: bytes) -> pd.DataFrame:
    """Deserialize a single IPC Stream chunk (schema + one batch) to a pandas DataFrame."""
    pa = _pyarrow()
    return pa.ipc.open_stream(io.BytesIO(chunk_bytes)).read_next_batch().to_pandas()


def _pyarrow():
    try:
        import pyarrow as pa
    except ImportError as err:
        raise ImportError(
            "The pandas engine needs PyArrow and pandas: pip install 'tob[pandas]'"
        ) from err
    return pa
