"""Tests for the report window: each listing appears in exactly one Tue/Fri report."""

from datetime import date

from src.pipeline import report_cutoff


def test_tuesday_covers_since_friday():
    assert report_cutoff(date(2026, 12, 1)) == "2026-11-27"  # Tue -> after Fri


def test_friday_covers_since_tuesday():
    assert report_cutoff(date(2026, 12, 4)) == "2026-12-01"  # Fri -> after Tue


def test_manual_run_other_day_uses_three_days():
    assert report_cutoff(date(2026, 12, 3)) == "2026-11-30"


class TestLastReportState:
    def test_round_trip(self, tmp_path):
        from src.pipeline import read_last_report, write_last_report
        p = tmp_path / "last_report.txt"
        write_last_report(p, date(2026, 11, 25))
        assert read_last_report(p) == "2026-11-25"

    def test_missing_file(self, tmp_path):
        from src.pipeline import read_last_report
        assert read_last_report(tmp_path / "nope.txt") is None

    def test_empty_file(self, tmp_path):
        from src.pipeline import read_last_report
        p = tmp_path / "e.txt"
        p.write_text("")
        assert read_last_report(p) is None

    def test_garbage_file(self, tmp_path):
        from src.pipeline import read_last_report
        p = tmp_path / "g.txt"
        p.write_text("<html>oops</html>")
        assert read_last_report(p) is None


class TestReportSince:
    def test_uses_last_report_when_known(self):
        from src.pipeline import report_since
        assert report_since("2026-11-25", date(2026, 11, 27)) == "2026-11-25"

    def test_falls_back_to_window(self):
        from src.pipeline import report_since
        assert report_since(None, date(2026, 12, 4)) == "2026-12-01"

    def test_future_state_falls_back(self):
        from src.pipeline import report_since
        assert report_since("2027-01-01", date(2026, 12, 4)) == "2026-12-01"


def _master(tmp_path, rows: list[dict]):
    """Write a master CSV with the given rows; return an AppConfig pointing at it."""
    import pandas as pd
    from src.config import AppConfig, DataConfig
    from src.storage import SCHEMA_COLUMNS, write_master
    base = {c: "" for c in SCHEMA_COLUMNS}
    base.update(property_type="apartment", size_category="3+kk", size_sqm="85",
                price_total="10000000", price_per_sqm="117647", location="Praha 8", district="Praha 8")
    path = tmp_path / "master.csv"
    write_master(pd.DataFrame([{**base, **r} for r in rows], columns=SCHEMA_COLUMNS), path)
    return AppConfig(data=DataConfig(master_csv=str(path)))


_HOUSE = {"property_id": "h", "property_type": "house", "size_category": "", "location": "Úvaly", "district": "Praha-východ"}


class TestReadRulePassing:
    def test_missing_file(self, tmp_path):
        from src.config import AppConfig, DataConfig
        from src.pipeline import _read_rule_passing
        assert _read_rule_passing(AppConfig(data=DataConfig(master_csv=str(tmp_path / "no.csv")))).empty

    def test_drops_old_rows(self, tmp_path):
        from src.pipeline import _read_rule_passing
        cfg = _master(tmp_path, [_HOUSE, {"property_id": "low", "price_total": "8500000"}, {"property_id": "ok"}])
        assert list(_read_rule_passing(cfg)["property_id"]) == ["ok"]

    def test_one_row(self, tmp_path):
        from src.pipeline import _read_rule_passing
        assert len(_read_rule_passing(_master(tmp_path, [{"property_id": "ok"}]))) == 1

    def test_run_score_purges_master(self, tmp_path, monkeypatch):
        from src import pipeline
        from src.storage import read_master
        cfg = _master(tmp_path, [_HOUSE, {"property_id": "ok"}])
        monkeypatch.setattr(pipeline, "load_config", lambda path: cfg)
        pipeline.run_score()
        assert list(read_master(cfg.data.master_csv)["property_id"]) == ["ok"]

    def test_run_score_purges_when_all_rows_fail(self, tmp_path, monkeypatch):
        from src import pipeline
        from src.storage import read_master
        cfg = _master(tmp_path, [_HOUSE])
        monkeypatch.setattr(pipeline, "load_config", lambda path: cfg)
        pipeline.run_score()
        assert read_master(cfg.data.master_csv).empty


class TestProfileConfig:
    def _write(self, tmp_path, text: str):
        path = tmp_path / "p.yaml"
        path.write_text(text)
        return path

    def test_friend_profile_ignores_owner_recipients(self, tmp_path, monkeypatch):
        from src.config import load_config
        monkeypatch.setenv("REPORT_RECIPIENTS", "owner@example.com")
        cfg = load_config(self._write(tmp_path, "sources: [sreality]\n"))
        assert cfg.email.report_recipients == []
        assert cfg.sources == ["sreality"]

    def test_owner_config_takes_env_recipients(self, tmp_path, monkeypatch):
        from src.config import load_config
        monkeypatch.setenv("REPORT_RECIPIENTS", "a@example.com, b@example.com")
        cfg = load_config(self._write(tmp_path, "email:\n  recipients_from_env: true\n"))
        assert cfg.email.report_recipients == ["a@example.com", "b@example.com"]

    def test_repo_config_keeps_env_recipients(self, monkeypatch):
        from src.config import load_config
        monkeypatch.setenv("REPORT_RECIPIENTS", "a@example.com")
        assert load_config("config.yaml").email.report_recipients == ["a@example.com"]

    def test_wishes_budget_defaults_to_price_max(self, tmp_path):
        from src.config import load_config
        cfg = load_config(self._write(tmp_path, "search:\n  price_max_czk: 9000000\nscoring:\n  wishes: {}\n"))
        assert cfg.scoring.wishes.budget_czk == 9_000_000

    def test_ingest_runs_only_listed_sources(self, tmp_path, monkeypatch):
        from src import pipeline
        from src.config import AppConfig
        ran = []
        monkeypatch.setattr(pipeline, "load_config", lambda path: AppConfig(sources=["sreality"]))
        monkeypatch.setattr(pipeline, "run_parse", lambda path: ran.append("email"))
        monkeypatch.setattr(pipeline, "run_scrape", lambda path: ran.append("sreality"))
        assert pipeline._ingest("x") == [] and ran == ["sreality"]

    def test_backfill_fills_blank_cells_only(self):
        import pandas as pd
        from src.storage import SCHEMA_COLUMNS, PropertyRecord, deduplicate_and_merge
        old = pd.DataFrame([{**{c: "" for c in SCHEMA_COLUMNS}, "property_id": "a", "price_total": "5", "condition": "Dobrý"}])
        new = PropertyRecord(property_id="a", price_total=5, condition="Špatný", floor=3, image_url="https://x/1.jpg")
        merged, added, updated = deduplicate_and_merge(old, [new])
        row = merged.iloc[0]
        assert (added, updated) == (0, 0)
        assert (row["condition"], row["floor"], row["image_url"]) == ("Dobrý", "3", "https://x/1.jpg")


def test_profiles_hide_names_in_logs(monkeypatch, tmp_path, caplog):
    """A failing profile logs its number and error type only: no Drive path, no traceback."""
    import logging

    import pytest

    from src import pipeline
    from src.config import AppConfig

    monkeypatch.chdir(tmp_path)
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "secretname.yaml").write_text("x: 1\n")
    monkeypatch.setattr(pipeline, "load_config", lambda *a: AppConfig())
    monkeypatch.setattr(pipeline, "download_folder", lambda *a: True)

    def boom(path):
        raise RuntimeError("rclone copyto Home Search/secretname failed")

    monkeypatch.setitem(pipeline.COMMANDS, "daily", boom)
    drive_logger = logging.getLogger("src.drive_sync")
    try:
        with caplog.at_level(logging.INFO), pytest.raises(SystemExit):
            pipeline.run_profiles("daily")
        assert drive_logger.disabled
        assert "Profile 1 of 1 failed: RuntimeError" in caplog.text
        assert "secretname" not in caplog.text
    finally:
        drive_logger.disabled = False
        for handler in logging.getLogger().handlers:
            handler.removeFilter(pipeline._drop_traceback)


def test_profiles_single_number(monkeypatch, tmp_path):
    """PROFILE_NUMBER runs only the profile at that position (sorted by file name)."""
    from src import pipeline
    from src.config import AppConfig

    monkeypatch.chdir(tmp_path)
    (tmp_path / "profiles").mkdir()
    for name in ("a", "b"):
        (tmp_path / "profiles" / f"{name}.yaml").write_text("x: 1\n")
    monkeypatch.setattr(pipeline, "load_config", lambda *a: AppConfig())
    monkeypatch.setattr(pipeline, "download_folder", lambda *a: True)
    monkeypatch.setattr(pipeline, "_hide_names_in_logs", lambda: None)
    ran = []
    monkeypatch.setitem(pipeline.COMMANDS, "daily", ran.append)
    monkeypatch.setenv("PROFILE_NUMBER", "2")
    pipeline.run_profiles("daily")
    assert ran == ["profiles/b.yaml"]
