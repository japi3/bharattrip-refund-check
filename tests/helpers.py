"""Build test workbooks (as bytes) from the sample file, with deliberate changes."""
import io

import pandas as pd

from refund_check import config


def sample_bytes() -> bytes:
    return config.DATA_FILE.read_bytes()


def workbook_bytes(change=None, drop_sheet=None, drop_column=None) -> bytes:
    """Sample workbook, optionally changed: change(sheets) edits the dict of DataFrames."""
    sheets = pd.read_excel(config.DATA_FILE, sheet_name=None, dtype=object)
    if change:
        change(sheets)
    if drop_sheet:
        sheets.pop(drop_sheet)
    if drop_column:
        sheet, column = drop_column
        sheets[sheet] = sheets[sheet].drop(columns=[column])
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name, index=False)
    return buffer.getvalue()
