"""Tests for the hard listing rules (Prague, apartment, size, price, walls)."""

import pandas as pd
import pytest

from src.config import SearchConfig
from src.region_filter import filter_master, filter_records, is_prague, passes_rules
from src.storage import SCHEMA_COLUMNS, PropertyRecord

CFG = SearchConfig()


def _rec(**kw) -> PropertyRecord:
    """Valid Prague apartment; override fields per test."""
    base = dict(
        url="u", property_type="apartment", size_category="3+kk", size_sqm=85.0,
        price_total=9_000_000, location="Vítkova, Praha 8 - Karlín",
        district="Praha 8", building_type="cihlová",
    )
    base.update(kw)
    return PropertyRecord(**base)


def _uvaly(**kw) -> PropertyRecord:
    """Úvaly house near the station: passed the old corridor rule, fails now."""
    base = dict(
        property_type="house", size_category="", location="Smrková, Úvaly",
        district="Praha-východ", lat=50.074, lon=14.73, distance_to_train_km=1.2,
    )
    base.update(kw)
    return _rec(**base)


class TestIsPrague:
    @pytest.mark.parametrize("loc,dist", [
        ("Vítkova, Praha 8 - Karlín", "Praha 8"),
        ("Broumarská, Praha 9 - Kyje", ""),
        ("Somewhere", "Praha"),
    ])
    def test_prague(self, loc, dist):
        assert is_prague(loc, dist)

    @pytest.mark.parametrize("loc,dist", [
        ("Smrková, Úvaly, okres Praha-východ", "Praha-východ"),
        ("Úvaly", "Praha-východ"),
        ("Jesenice, okres Praha-západ", ""),
        ("", ""),
    ])
    def test_not_prague(self, loc, dist):
        assert not is_prague(loc, dist)


class TestRegion:
    def test_prague_passes_without_gps(self):
        assert passes_rules(_rec(lat=None, lon=None), CFG)

    def test_corridor_with_station_fails(self):
        assert not passes_rules(_uvaly(), CFG)

    def test_corridor_apartment_fails(self):
        assert not passes_rules(_uvaly(property_type="apartment", size_category="3+kk"), CFG)

    def test_text_without_praha_fails(self):
        # Accepted loss: a Prague listing whose text lacks "Praha" is dropped.
        assert not passes_rules(_rec(location="Újezd nad Lesy", district=""), CFG)


class TestListingRules:
    def test_small_fails(self):
        assert not passes_rules(_rec(size_sqm=78.9), CFG)

    def test_size_unknown_fails(self):
        assert not passes_rules(_rec(size_sqm=None), CFG)

    @pytest.mark.parametrize("cat", ["2+kk", "2+1", "1+kk"])
    def test_small_disposition_fails(self, cat):
        assert not passes_rules(_rec(size_category=cat), CFG)

    @pytest.mark.parametrize("cat", ["3+kk", "3+1", "4+kk", "5+1", "6+kk"])
    def test_disposition_passes(self, cat):
        assert passes_rules(_rec(size_category=cat), CFG)

    def test_house_fails(self):
        assert not passes_rules(_rec(property_type="house", size_category=""), CFG)

    @pytest.mark.parametrize("price", [8_999_999, 13_500_001, 10**12])
    def test_price_out_of_range_fails(self, price):
        assert not passes_rules(_rec(price_total=price), CFG)

    @pytest.mark.parametrize("price", [9_000_000, 13_500_000])
    def test_price_bounds_pass(self, price):
        assert passes_rules(_rec(price_total=price), CFG)

    def test_price_on_request_passes(self):
        assert passes_rules(_rec(price_total=None), CFG)

    def test_panel_fails(self):
        assert not passes_rules(_rec(building_type="panelová"), CFG)

    @pytest.mark.parametrize("bt", ["cihlová", "smíšená", "dřevostavba", ""])
    def test_non_panel_passes(self, bt):
        assert passes_rules(_rec(building_type=bt), CFG)

    def test_land_fails(self):
        assert not passes_rules(_rec(property_type="land"), CFG)


class TestFilterRecords:
    def test_empty(self):
        assert filter_records([], CFG) == []

    def test_one_kept_one_dropped(self):
        kept = filter_records([_rec(url="a"), _rec(url="b", size_sqm=50.0)], CFG)
        assert [r.url for r in kept] == ["a"]


class TestDropDiagnostics:
    def test_non_prague_is_region(self, caplog):
        caplog.set_level("INFO")
        filter_records([_rec(location="Beroun", district="Beroun")], CFG)
        assert "'region': 1" in caplog.text

    def test_log_drops_names_location(self, caplog):
        caplog.set_level("INFO")
        filter_records([_rec(location="Beroun", district="Beroun")], CFG, log_drops=True)
        assert "Dropped region: Beroun" in caplog.text

    def test_no_per_record_log_by_default(self, caplog):
        caplog.set_level("INFO")
        filter_records([_rec(location="Beroun", district="Beroun")], CFG)
        assert "Dropped region" not in caplog.text

    def test_empty_input(self, caplog):
        caplog.set_level("INFO")
        assert filter_records([], CFG, log_drops=True) == []
        assert caplog.text == ""


def _row(**kw) -> dict:
    """Master CSV row as read_master gives it (all strings); valid Prague apartment."""
    base = {c: "" for c in SCHEMA_COLUMNS}
    base.update(
        url="u", property_type="apartment", size_category="3+kk", size_sqm="85.0",
        price_total="10000000", location="Vítkova, Praha 8 - Karlín", district="Praha 8",
        building_type="cihlová",
    )
    base.update(kw)
    return base


class TestFilterMaster:
    def test_empty(self):
        df = pd.DataFrame(columns=SCHEMA_COLUMNS)
        out = filter_master(df, CFG)
        assert out.empty and list(out.columns) == SCHEMA_COLUMNS

    def test_one_passing_row_kept(self):
        assert len(filter_master(pd.DataFrame([_row()]), CFG)) == 1

    def test_corridor_house_dropped(self):
        df = pd.DataFrame([_row(property_type="house", location="Smrková, Úvaly", district="Praha-východ")])
        assert filter_master(df, CFG).empty

    def test_low_price_dropped(self):
        assert filter_master(pd.DataFrame([_row(price_total="8500000")]), CFG).empty

    @pytest.mark.parametrize("na", ["", "nan", "None"])
    def test_price_na_kept(self, na):
        assert len(filter_master(pd.DataFrame([_row(price_total=na)]), CFG)) == 1

    def test_price_overflow_dropped(self):
        assert filter_master(pd.DataFrame([_row(price_total="1e12")]), CFG).empty

    def test_size_missing_dropped(self):
        assert filter_master(pd.DataFrame([_row(size_sqm="")]), CFG).empty

    def test_float_string_price_kept(self):
        assert len(filter_master(pd.DataFrame([_row(price_total="9000000.0")]), CFG)) == 1

    def test_keeps_order_and_resets_index(self):
        df = pd.DataFrame([_row(url="a"), _row(url="b", size_sqm="50"), _row(url="c")])
        out = filter_master(df, CFG)
        assert list(out["url"]) == ["a", "c"] and list(out.index) == [0, 1]


class TestProfileRules:
    """Optional rules used by friends' profiles."""

    CFG = SearchConfig(
        districts=["Praha 6", "Praha 7"], max_area_sqm=70, min_area_sqm=0, min_rooms=2,
        price_min_czk=0, price_max_czk=9_000_000, price_margin_pct=5, allow_panel=True,
    )

    def _ok(self, **kw) -> PropertyRecord:
        return _rec(**{"size_category": "2+kk", "size_sqm": 55.0, "price_total": 8_000_000,
                       "district": "Praha 6", "location": "Břevnov, Praha", **kw})

    def test_passes(self):
        assert passes_rules(self._ok(), self.CFG)

    def test_other_district_fails(self):
        assert not passes_rules(self._ok(district="Praha 5"), self.CFG)

    def test_too_large_fails(self):
        assert not passes_rules(self._ok(size_sqm=71.0), self.CFG)

    def test_panel_allowed(self):
        assert passes_rules(self._ok(building_type="Panelová"), self.CFG)

    def test_price_margin(self):
        assert passes_rules(self._ok(price_total=9_450_000), self.CFG)
        assert not passes_rules(self._ok(price_total=9_450_001), self.CFG)
