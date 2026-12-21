"""Drive the real Streamlit page with Streamlit's AppTest: click, filter, upload."""
from datetime import date

import pytest
from streamlit.testing.v1 import AppTest

from refund_check import config
from tests.helpers import workbook_bytes

APP = str(config.PROJECT_ROOT / "app.py")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def fresh() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    return at


def run_check(at: AppTest) -> AppTest:
    at.button(key="run").click().run()
    assert not at.exception, at.exception
    return at


def metric(at, label):
    return next(m.value for m in at.metric if m.label == label)


TABLES = ["exceptions_table", "counts_table", "conflicts_table"]  # order on the page


def table(at, key="exceptions_table"):
    # AppTest doesn't expose a table's key, so the first tables are found by their order
    assert len(at.dataframe) >= len(TABLES)
    return at.dataframe[TABLES.index(key)].value


@pytest.fixture(autouse=True)
def _no_real_model(monkeypatch):
    """The page never talks to the real model in these tests."""
    from refund_check import ai
    monkeypatch.setattr(ai, "default_client", lambda: ai.ScriptedClient())


def captions(at):
    return " ".join(c.value for c in at.caption)


@pytest.fixture(scope="module")
def ran():
    return run_check(fresh())


def test_first_load_asks_to_run():
    at = fresh()
    assert "press **Run check**" in at.info[0].value
    assert len(at.dataframe) == 0 and len(at.error) == 0
    assert "sample file" not in captions(at)  # no sample-file wording on the page


def test_run_on_sample_shows_results(ran):
    assert "BharatTrip_Refund_Data.xlsx" in at_subheader(ran)
    assert "30 Jun 2026" in at_subheader(ran)
    assert metric(ran, "Refunds checked") == "749"
    assert metric(ran, "In both trackers") == "664"
    assert metric(ran, "Refunds needing action") == "225"
    assert metric(ran, "Exception rows") == "266"
    assert metric(ran, "High priority rows") == "129"
    assert len(table(ran)) == 266
    assert "Showing 266 of 266 rows" in captions(ran)
    assert len(ran.warning) == 0


def at_subheader(at):
    return at.subheader[0].value


def test_downloads_present(ran):
    keys = {b.key for b in ran.get("download_button")}
    assert {"download_xlsx", "download_csv"} <= keys


def test_rule_counts_and_conflicts_tabs(ran):
    counts = table(ran, "counts_table")
    assert dict(zip(counts["Rule"], counts["Count"]))["13"] == 10
    conflicts = table(ran, "conflicts_table")
    assert len(conflicts) == 20


def test_filters(ran):
    at = ran
    at.multiselect(key="f_priority").set_value(["High"]).run()
    assert len(table(at)) == 129
    at.multiselect(key="f_rule").set_value(["13"]).run()
    assert len(table(at)) == 10 and set(table(at)["Rule"]) == {"13"}
    at.multiselect(key="f_priority").set_value([]).run()
    at.multiselect(key="f_rule").set_value([]).run()
    at.text_input(key="f_search").input("rf1245").run()
    got = table(at)
    assert set(got["Refund ID"]) == {"RF-1245"} and len(got) == 2
    assert "Showing 2 of 266 rows" in captions(at)
    at.text_input(key="f_search").input("").run()
    at.multiselect(key="f_owner").set_value(["Faizan K."]).run()
    assert set(table(at)["Owner name"]) == {"Faizan K."}
    at.multiselect(key="f_owner").set_value([]).run()
    assert len(table(at)) == 266


def test_changing_date_warns_until_rerun():
    at = run_check(fresh())
    at.date_input(key="snapshot").set_value(date(2026, 7, 10)).run()
    assert any("changed since the last run" in w.value for w in at.warning)
    assert "30 Jun 2026" in at_subheader(at)  # old results still shown
    run_check(at)
    assert len(at.warning) == 0
    assert "10 Jul 2026" in at_subheader(at)


def test_upload_good_file():
    def fewer_rows(sheets):
        sheets["Support_Tracker"] = sheets["Support_Tracker"].iloc[:100]
    at = fresh()
    at.file_uploader(key="upload").set_value(("june_trackers.xlsx", workbook_bytes(fewer_rows),
                                              XLSX)).run()
    run_check(at)
    assert "june_trackers.xlsx" in at_subheader(at)
    assert metric(at, "Refunds checked") != "749"
    assert len(at.error) == 0


def test_upload_bad_file_shows_plain_error():
    at = fresh()
    data = workbook_bytes(drop_sheet="Finance_Tracker")
    at.file_uploader(key="upload").set_value(("wrong.xlsx", data, XLSX)).run()
    run_check(at)
    assert len(at.error) == 1
    assert "Missing sheet 'Finance_Tracker'" in at.error[0].value
    assert len(at.dataframe) == 0  # no stale results under the error


def test_bad_upload_then_good_run_clears_error():
    at = fresh()
    at.file_uploader(key="upload").set_value(("bad.xlsx", b"not excel", XLSX)).run()
    run_check(at)
    assert len(at.error) == 1
    at.file_uploader(key="upload").set_value(None).run()  # back to the sample
    run_check(at)
    assert len(at.error) == 0 and metric(at, "Exception rows") == "266"


def test_short_columns_first(ran):
    cols = list(table(ran).columns)
    assert cols[:7] == ["Refund ID", "Priority", "Rule", "Exception", "Owner name",
                        "Owner team", "Days open"]
    assert "Conflicting records" not in cols


def test_error_clears_when_a_different_file_is_chosen():
    at = fresh()
    at.file_uploader(key="upload").set_value(
        ("wrong.xlsx", workbook_bytes(drop_sheet="Finance_Tracker"), XLSX)).run()
    run_check(at)
    assert len(at.error) == 1
    # pick another file but don't press Run yet: the old error must not stay on screen
    at.file_uploader(key="upload").set_value(("good.xlsx", workbook_bytes(), XLSX)).run()
    assert len(at.error) == 0
    assert "press **Run check**" in at.info[0].value
    run_check(at)
    assert "good.xlsx" in at_subheader(at)
