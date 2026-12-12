"""The default install needs only Polars; pandas and DuckDB are optional extras."""

from __future__ import annotations

import io
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import tob
from conftest import needs_duckdb


def _run(code: str, path: Path) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in a fresh interpreter with a PyArrow import that fails."""
    prelude = "import sys; sys.modules['pyarrow'] = None\nimport tob\n"
    return subprocess.run(
        [sys.executable, "-c", prelude + textwrap.dedent(code), str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_polars_engine_needs_no_pyarrow(tob3_file: Path) -> None:
    done = _run(
        """
        df = tob.read_tob(sys.argv[1], engine="polars")
        assert df.shape == (2, 3), df.shape
        with tob.scan_tob(sys.argv[1]) as lf:
            assert len(lf.collect()) == 2
        """,
        tob3_file,
    )
    assert done.returncode == 0, done.stderr


@needs_duckdb
def test_duckdb_engine_needs_no_pyarrow(tob3_file: Path) -> None:
    done = _run(
        """
        rel = tob.read_tob(sys.argv[1], engine="duckdb")
        assert rel.count("*").fetchall()[0][0] == 2
        assert rel.count("*").fetchall()[0][0] == 2  # the relation runs again
        """,
        tob3_file,
    )
    assert done.returncode == 0, done.stderr


def test_pandas_engine_explains_the_missing_extra(
    tob3_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    with pytest.raises(ImportError, match=r"tob\[pandas\]"):
        tob.read_tob(tob3_file, engine="pandas")
    with pytest.raises(ImportError, match=r"tob\[pandas\]"):
        next(tob.read_tob_chunks(tob3_file))


def test_polars_frame_equals_the_pyarrow_conversion(tob3_file: Path) -> None:
    """Reading the IPC bytes in Polars gives the frame ``pl.from_arrow`` always gave."""
    pa = pytest.importorskip("pyarrow")
    import polars as pl
    from tob._core import to_arrow_ipc

    ipc = to_arrow_ipc(str(tob3_file), True)
    through_pyarrow = pl.from_arrow(pa.ipc.open_file(io.BytesIO(ipc)).read_all())
    direct = tob.read_tob(tob3_file, engine="polars", include_record=True)
    assert direct.schema == through_pyarrow.schema
    assert direct.equals(through_pyarrow)
