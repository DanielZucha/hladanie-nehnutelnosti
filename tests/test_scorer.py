"""Tests for scoring without greenery and the categorized report picks."""

import pandas as pd
from src.config import ScoringConfig
from src.scorer import identify_categorized_picks, score_dataframe

CFG = ScoringConfig(
    weights={"price_attractiveness": 0.45, "transit": 0.25, "room_count": 0.15, "property_type": 0.15},
    room_scores={"3+kk": 60, "4+kk": 100},
    type_scores={"apartment_with_garden": 70, "apartment_without_garden": 40},
)


def _df(rows: list[dict]) -> pd.DataFrame:
    """Rows as the master CSV stores them (all strings)."""
    base = {
        "property_id": "x", "property_type": "apartment", "size_category": "3+kk",
        "size_sqm": "85", "price_total": "9000000", "price_per_sqm": "105882",
        "location": "Praha 8", "district": "Praha 8", "distance_to_train_km": "",
        "garden_present": "",
    }
    return pd.DataFrame([{**base, **r} for r in rows], columns=list(base), dtype=str)


def test_empty():
    out = score_dataframe(_df([]), CFG)
    assert out.empty


def test_one_record_scores():
    out = score_dataframe(_df([{}]), CFG)
    assert out.loc[0, "transit_dim"] == 100
    assert "greenery_dim" not in out.columns
    assert 0 < out.loc[0, "composite_score"] <= 100


def test_transit_constant():
    out = score_dataframe(_df([{"distance_to_train_km": "9.9"}]), CFG)
    assert out.loc[0, "transit_dim"] == 100


def test_type_scores():
    out = score_dataframe(_df([{"garden_present": "True"}, {"garden_present": ""}]), CFG)
    assert list(out["type_dim"]) == [70, 40]


def test_price_score_ignores_type():
    rows = [{"property_type": "house"}, {"property_type": "apartment"}, {"price_per_sqm": "60000"}, {"price_per_sqm": "150000"}]
    out = score_dataframe(_df(rows), CFG)
    assert out.loc[0, "price_score"] == out.loc[1, "price_score"]


def test_na_price_scores_neutral():
    out = score_dataframe(_df([{"price_total": "", "price_per_sqm": ""}]), CFG)
    assert out.loc[0, "price_score"] is None or pd.isna(out.loc[0, "price_score"])
    assert out.loc[0, "composite_score"] > 0


def test_picks_largest_category():
    rows = [{"property_id": str(i), "size_sqm": str(80 + i), "price_per_sqm": str(100000 + i * 1000)} for i in range(20)]
    picks = identify_categorized_picks(score_dataframe(_df(rows), CFG), top_n=10, per_category=5)
    assert set(picks) == {"top_composite", "best_value", "largest"}
    taken = set(picks["top_composite"]["property_id"]) | set(picks["best_value"]["property_id"])
    largest = picks["largest"]
    assert not taken & set(largest["property_id"])
    sizes = pd.to_numeric(largest["size_sqm"]).tolist()
    assert sizes == sorted(sizes, reverse=True)


def test_picks_empty():
    picks = identify_categorized_picks(score_dataframe(_df([]), CFG))
    assert all(p.empty for p in picks.values())


def test_picks_skip_same_property_listed_twice():
    rows = [{"property_id": "a"}, {"property_id": "b"}, {"property_id": "c", "size_sqm": "120"}]
    picks = identify_categorized_picks(score_dataframe(_df(rows), CFG), top_n=10)
    assert len(picks["top_composite"]) == 2


class TestWishes:
    """Soft criteria: points, misses and notes."""

    from src.config import NearPoint, WishesConfig
    W = WishesConfig(budget_czk=9_000_000, near_point=NearPoint(name="ÚVN", lat=50.0904, lon=14.3634))

    def _score(self, **row):
        from src.scorer import score_wishes
        return score_wishes({"price_total": "8000000", **row}, self.W)

    def test_unknown_values_are_neutral(self):
        assert self._score() == (0.0, [], [])

    def test_near_point_full_and_fading(self):
        at_door, _, notes = self._score(lat="50.0904", lon="14.3634")
        assert at_door == 20.0 and notes == ["ÚVN 0 m"]
        one_km, _, _ = self._score(lat="50.0994", lon="14.3634")  # about 1 km north
        assert 8 < one_km < 12
        assert self._score(lat="50.1104", lon="14.3634") == (0.0, [], [])  # over 2 km

    def test_bad_condition_and_panel_are_misses(self):
        pts, misses, _ = self._score(condition="Před rekonstrukcí", building_type="Panelová")
        assert pts == -35.0
        assert misses == ["stav: před rekonstrukcí", "panelový dům"]

    def test_good_conditions_equal(self):
        assert self._score(condition="Dobrý") == self._score(condition="Po rekonstrukci") == (0.0, [], [])

    def test_over_budget_is_a_miss_without_penalty(self):
        assert self._score(price_total="9300000") == (0.0, ["nad rozpočet"], [])

    def test_transit(self):
        assert self._score(metro_m="1200", tram_m="900")[1] == ["tramvaj i metro dál než 10 min"]
        assert self._score(metro_m="1200", tram_m="300")[1] == []
        assert self._score(metro_m="1200")[1] == []  # tram unknown: not a miss

    def test_park_and_shop_bonus(self):
        assert self._score(park_m="300", shop_m="200")[0] == 10.0
        assert self._score(park_m="900", shop_m="600")[0] == 0.0

    def test_second_profile_wishes(self):
        from src.config import WishesConfig
        from src.scorer import score_wishes
        w = WishesConfig(neighbourhoods=["Podolí", "Nusle"], other_neighbourhood_penalty=10, no_lift_penalty=15,
                         outdoor_bonus=5, bad_condition_penalty=0, bad_condition_is_miss=False)
        assert score_wishes({"location": "Na Lysině, Podolí, Praha", "elevator": "ano", "outdoor": "balkon"}, w) \
            == (5.0, [], ["balkon"])
        assert score_wishes({"location": "Krč, Praha", "elevator": "ne"}, w) == (-25.0, ["jiná čtvrť", "bez výtahu"], [])
        assert score_wishes({"metro_m": "1200", "tram_m": "900"}, w.model_copy(update={"transit_penalty": 0}))[1] == []
        assert score_wishes({"condition": "Před rekonstrukcí"}, w) == (0.0, [], ["stav: před rekonstrukcí"])
        assert score_wishes({"location": "Krč, Praha", "elevator": "ne", "outdoor": "balkon"}, self.W) == (0.0, [], [])

    def test_floor_notes_do_not_change_score(self):
        assert self._score(floor="1", floors_total="5") == (0.0, [], ["přízemí"])
        assert self._score(floor="1", floors_total="5", raised_ground_floor="True")[2] == ["zvýšené přízemí"]
        assert self._score(floor="5", floors_total="5") == (0.0, [], ["poslední patro"])
        assert self._score(floor="3", floors_total="5") == (0.0, [], [])
        assert self._score(floor="0", floors_total="5") == (0.0, [], ["přízemí"])
        assert self._score(floor="-1", floors_total="5") == (0.0, ["suterén"], [])

    def test_dataframe_and_picks(self):
        from src.scorer import identify_wish_picks
        cfg = ScoringConfig(wishes=self.W, price_penalty_per_million_over=0)
        rows = [
            {"property_id": "ok", "price_per_sqm": "100000", "location": "a"},
            {"property_id": "cheap-panel", "price_per_sqm": "80000", "location": "b", "building_type": "Panelová"},
            {"property_id": "three", "price_per_sqm": "90000", "location": "c", "building_type": "Panelová",
             "condition": "Špatný", "price_total": "9300000"},
        ]
        base = {"property_type": "apartment", "size_category": "2+kk", "size_sqm": "50",
                "price_total": "8000000", "garden_present": ""}
        scored = score_dataframe(pd.DataFrame([{**base, **r} for r in rows]).astype(str).replace("nan", ""), cfg)
        picks = identify_wish_picks(scored, max_misses=2)
        assert list(picks["matches_all"]["property_id"]) == ["ok"]
        assert list(picks["worth_considering"]["property_id"]) == ["cheap-panel"]  # three misses: hidden
        assert scored.set_index("property_id").loc["cheap-panel", "composite_score"] == 90.0  # 100 - 10
