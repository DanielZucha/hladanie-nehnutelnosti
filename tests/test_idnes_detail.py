"""Tests for iDNES detail-page parsing."""

from src.parsers import idnes

DETAIL_HTML = """
<html><body><dl>
<dt>Cena</dt><dd>Cena&zwj; na&zwj; vyžádání</dd>
<dt>Konstrukce budovy</dt><dd>cihlová</dd>
<dt>Užitná plocha</dt><dd>142 m<sup>2</sup></dd>
<dt>Plocha pozemku</dt><dd>329 m2</dd>
<dt>Počet místností</dt><dd>5</dd>
</dl></body></html>
"""


class TestDetailParams:
    def test_parses_fields(self):
        p = idnes.parse_detail_params(DETAIL_HTML)
        assert p["building_type"] == "cihlová"
        assert p["size_sqm"] == 142.0

    def test_empty_page(self):
        assert idnes.parse_detail_params("<html></html>") == {"building_type": "", "size_sqm": None}


def test_detail_fetch_failure_drops_listing(monkeypatch):
    monkeypatch.setattr(idnes, "enrich_from_page", lambda url, s: None)
    item = {"url": "https://reality.idnes.cz/detail/x/", "price": 9_000_000, "size_sqm": 100.0,
            "location": "Úvaly", "property_type": "house", "size_category": "", "block_text": ""}
    assert idnes.email_listings_to_records([item], session=None, delay_range=(0, 0)) == []
