"""Tests for the sreality v1 search API client."""

import re

import pytest
import requests
import responses

from src.config import SearchConfig
from src.parsers import sreality

CFG = SearchConfig()
SEARCH_URL = f"{sreality.SREALITY_API_BASE}/estates/search"


def _estate(**kw) -> dict:
    """Minimal v1 search result for a Prague 4+kk apartment."""
    est = {
        "hash_id": 778305612,
        "advert_name": "Prodej bytu 4+kk 113\xa0m²",
        "category_main_cb": {"name": "Byty", "value": 1},
        "category_sub_cb": {"name": "4+kk", "value": 8},
        "category_type_cb": {"name": "Prodej", "value": 1},
        "locality": {
            "city": "Praha", "citypart": "Hlubočepy", "district": "Praha 5",
            "street": "Ondráčkova", "gps_lat": 50.03, "gps_lon": 14.39,
            "city_seo_name": "praha", "citypart_seo_name": "hlubocepy",
        },
        "poi_train_distance": 1058,
        "price_czk": 9590000.0,
    }
    est.update(kw)
    return est


class TestEstateToRecord:
    def test_apartment(self):
        rec = sreality.estate_to_record(_estate())
        assert rec.property_type == "apartment"
        assert rec.size_category == "4+kk"
        assert rec.size_sqm == 113.0
        assert rec.price_total == 9_590_000
        assert rec.price_per_sqm == pytest.approx(84867.26, 0.01)
        assert rec.district == "Praha 5"
        assert rec.location == "Ondráčkova, Hlubočepy, Praha"
        assert (rec.lat, rec.lon) == (50.03, 14.39)
        assert rec.distance_to_train_km == 1.058
        assert rec.url.endswith("/detail/prodej/byt/4+kk/praha-hlubocepy/778305612")
        assert rec.source == "sreality"
        assert rec.image_url == ""

    def test_first_image(self):
        rec = sreality.estate_to_record(_estate(advert_images=["//d18-a.sdn.cz/a/1.jpeg", "//d18-a.sdn.cz/a/2.jpeg"]))
        assert rec.image_url == "https://d18-a.sdn.cz/a/1.jpeg"

    def test_house_has_no_disposition(self):
        rec = sreality.estate_to_record(_estate(
            advert_name="Prodej rodinného domu 211\xa0m², pozemek 735\xa0m²",
            category_main_cb={"value": 2}, category_sub_cb={"value": 37},
        ))
        assert rec.property_type == "house"
        assert rec.size_category == ""
        assert rec.size_sqm == 211.0
        assert "/dum/rodinny/" in rec.url

    def test_price_on_request(self):
        rec = sreality.estate_to_record(_estate(price_czk=1.0))
        assert rec.price_total is None
        assert rec.price_per_sqm is None

    def test_missing_gps_and_train(self):
        est = _estate(poi_train_distance=None)
        est["locality"] = {"city": "Úvaly", "district": "Praha-východ"}
        rec = sreality.estate_to_record(est)
        assert rec.lat is None and rec.lon is None
        assert rec.distance_to_train_km is None
        assert rec.location == "Úvaly"


class TestSearchParams:
    def test_apartment_params(self):
        p = sreality.search_params(CFG)
        assert p["category_main_cb"] == 1
        assert p["category_sub_cb"] == CFG.apartment_sub_cbs
        assert p["building_type"] == CFG.building_types
        assert p["price_from"] == CFG.price_min_czk and p["price_to"] == CFG.price_max_czk
        assert p["usable_area_from"] == 79
        assert p["locality_region_id"] == 10
        assert "locality_district_id" not in p


class TestFetch:
    @responses.activate
    def test_paginates(self):
        responses.get(SEARCH_URL, json={"pagination": {"total": 3}, "results": [_estate(hash_id=1), _estate(hash_id=2)]})
        responses.get(SEARCH_URL, json={"pagination": {"total": 3}, "results": [_estate(hash_id=3)]})
        out = sreality.fetch_all(requests.Session(), {}, limit=2, delay_range=(0, 0))
        assert [e["hash_id"] for e in out] == [1, 2, 3]

    @responses.activate
    def test_empty(self):
        responses.get(SEARCH_URL, json={"pagination": {"total": 0}, "results": []})
        assert sreality.fetch_all(requests.Session(), {}, delay_range=(0, 0)) == []

    @responses.activate
    def test_blocked_raises(self):
        responses.get(SEARCH_URL, status=403, body="<html>blocked</html>")
        with pytest.raises(sreality.SrealityBlockedError):
            sreality.fetch_all(requests.Session(), {}, delay_range=(0, 0))

    @responses.activate
    def test_non_json_raises(self):
        responses.get(SEARCH_URL, status=200, body="<html>captcha</html>")
        with pytest.raises(sreality.SrealityBlockedError):
            sreality.fetch_all(requests.Session(), {}, delay_range=(0, 0))

    @responses.activate
    def test_scrape_one_request(self):
        responses.get(SEARCH_URL, json={"pagination": {"total": 1}, "results": [_estate()]})
        sreality.scrape_listings(requests.Session(), CFG, delay_range=(0, 0))
        assert len(responses.calls) == 1

    @responses.activate
    def test_scrape_dedups_within_page(self):
        responses.get(SEARCH_URL, json={"pagination": {"total": 2}, "results": [_estate(), _estate()]})
        recs = sreality.scrape_listings(requests.Session(), CFG, delay_range=(0, 0))
        assert len(recs) == 1


class TestFailLoudly:
    @responses.activate
    def test_missing_results_raises(self):
        responses.get(SEARCH_URL, json={"status_code": 500, "status_message": "x"})
        with pytest.raises(sreality.SrealityBlockedError):
            sreality.fetch_all(requests.Session(), {}, delay_range=(0, 0))

    @responses.activate
    def test_missing_total_raises(self):
        responses.get(SEARCH_URL, json={"results": [_estate()]})
        with pytest.raises(sreality.SrealityBlockedError):
            sreality.fetch_all(requests.Session(), {}, delay_range=(0, 0))

    @responses.activate
    def test_zero_apartments_raises(self):
        responses.get(SEARCH_URL, json={"pagination": {"total": 0}, "results": []})
        with pytest.raises(sreality.SrealityBlockedError):
            sreality.scrape_listings(requests.Session(), CFG, delay_range=(0, 0))


def test_id_stable_when_slug_changes():
    a = sreality.estate_to_record(_estate())
    est = _estate()
    est["locality"] = {**est["locality"], "citypart_seo_name": "hlubocepy-ondrakove"}
    assert sreality.estate_to_record(est).property_id == a.property_id


DETAIL_URL = f"{sreality.SREALITY_API_BASE}/estates"
_DETAIL = {
    "floor_number": 3, "floors": 5,
    "building_condition": {"name": "Po rekonstrukci", "value": 9},
    "building_type": {"name": "Cihlová", "value": 2},
    "ownership": {"name": "Osobní", "value": 1},
    "elevator": {"name": "Ano", "value": 1}, "balcony": True, "terrace": False, "loggia": True,
    "advert_description": "Byt ve zvýšeném přízemí cihlového domu.",
    "labels_extended": {"transport": {"data": [
        {"name": "bus_public_transport", "distance": 184.0},
        {"name": "tram", "distance": 317.0}, {"name": "tram_2", "distance": 346.0},
    ]}},
}


class TestDetail:
    def test_parse(self):
        d = sreality.parse_detail(_DETAIL)
        assert (d["floor"], d["floors_total"]) == (3, 5)
        assert (d["condition"], d["ownership"], d["building_type"]) == ("Po rekonstrukci", "Osobní", "Cihlová")
        assert d["tram_m"] == 317.0
        assert d["raised_ground_floor"] is True
        assert (d["elevator"], d["outdoor"]) == ("ano", "balkon, lodžie")

    def test_parse_sparse(self):
        d = sreality.parse_detail({})
        assert d["floor"] is None and d["tram_m"] is None and d["condition"] == ""
        assert d["raised_ground_floor"] is False
        assert (d["elevator"], d["outdoor"]) == ("", "")
        assert sreality.parse_detail({"elevator": {"name": "- nezadáno", "value": 0}})["elevator"] == ""

    def test_profile_search_params(self):
        cfg = SearchConfig(sreality_district_ids="5006,5007", ownership="1", max_area_sqm=70, min_area_sqm=0,
                           price_min_czk=0, price_max_czk=9_000_000, price_margin_pct=5, building_types="")
        p = sreality.search_params(cfg)
        assert p["locality_district_id"] == "5006,5007" and p["ownership"] == "1"
        assert p["usable_area_to"] == 70 and p["price_to"] == 9_450_000
        assert not {"price_from", "usable_area_from", "building_type"} & set(p)

    @responses.activate
    def test_add_details_fills_and_skips_failures(self):
        responses.get(f"{DETAIL_URL}/1", json={"result": _DETAIL})
        responses.get(f"{DETAIL_URL}/2", status=500)
        recs = [sreality.estate_to_record(_estate(hash_id=h)) for h in (1, 2)]
        assert sreality.add_details(requests.Session(), recs, delay_range=(0, 0)) == 1
        assert recs[0].floor == 3 and recs[0].condition == "Po rekonstrukci"
        assert recs[1].floor is None

    @responses.activate
    def test_add_details_stops_when_blocked(self):
        responses.get(re.compile(f"{DETAIL_URL}/\\d+"), status=403)
        recs = [sreality.estate_to_record(_estate(hash_id=h)) for h in range(1, 8)]
        assert sreality.add_details(requests.Session(), recs, delay_range=(0, 0)) == 0
        assert len(responses.calls) == 3

    def test_search_distances(self):
        rec = sreality.estate_to_record(_estate(poi_metro_distance=834, poi_shop_distance=812, poi_small_shop_distance=163))
        assert (rec.metro_m, rec.shop_m) == (834, 163)
