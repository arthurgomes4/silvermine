import pytest

from silvermine.extraction.metadata import derive_table_metadata


def test_spec_example_metadata():
    cells = [["Year", "Capacity"], ["2026", "120 GW"]]
    assert derive_table_metadata(cells, ["Table 1"]) == ("GW", ["2026"])


def test_header_annotation_provides_units():
    cells = [["Year", "Capacity (GW)"], ["2026", "120"]]
    assert derive_table_metadata(cells)[0] == "GW"


def test_mixed_units_stay_unknown():
    cells = [["Capacity"], ["120 GW"], ["130 MW"]]
    assert derive_table_metadata(cells)[0] is None


def test_periods_keep_source_order_and_remove_duplicates():
    cells = [["Year", "Year"], ["2026", "2026"], ["2025", "2026"]]
    assert derive_table_metadata(cells)[1] == ["2026", "2025"]


def test_years_outside_period_columns_are_ignored():
    cells = [["Year", "Note"], ["2026", "reference 1999"]]
    assert derive_table_metadata(cells)[1] == ["2026"]


@pytest.mark.parametrize("cells", [[], [["Capacity"], ["120 GW"]]])
def test_tables_without_periods_return_empty_list(cells):
    assert derive_table_metadata(cells)[1] == []
