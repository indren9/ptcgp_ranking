"""Text columns must be parsed whatever their pandas dtype (object or string)."""
import pandas as pd
import pytest

from core.matrices import topmeta_post_alias
from reporting.tables import _numeric_series


@pytest.mark.parametrize("dtype", [object, "string"])
def test_percent_text_is_parsed(dtype):
    values = pd.Series(["12,5%", "40%"], dtype=dtype)

    assert _numeric_series(pd.DataFrame({"Share": values}), ["Share"]).tolist() == [12.5, 40.0]


@pytest.mark.parametrize("dtype", [object, "string"])
def test_deck_column_is_found_by_its_text_dtype(dtype):
    frame = pd.DataFrame({"Label": pd.Series(["a", "b"], dtype=dtype), "Share": pd.Series(["60%", "40%"], dtype=dtype)})

    meta = topmeta_post_alias(frame, {})

    assert meta["Share_%"].tolist() == [60.0, 40.0]
