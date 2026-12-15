"""Configuration loader for home-searching pipeline."""

import os
from pathlib import Path
from typing import Any, Optional

import yaml
from pydantic import BaseModel, field_validator


class EmailConfig(BaseModel):
    address: str = ""
    app_password: str = ""
    alert_senders: list[str] = []
    report_recipients: list[str] = []
    recipients_from_env: bool = False  # only the owner's config may fall back to REPORT_RECIPIENTS
    report_days: list[int] = [0, 3]
    report_hour_cet: int = 9


class SearchConfig(BaseModel):
    sreality_region_id: int = 10  # Praha
    apartment_sub_cbs: str = "6,7,8,9,10,11,12"  # 3+kk .. 6+
    building_types: str = "1,2,3,4,6,7,8"  # all except 5 = panelová
    price_min_czk: int = 9_000_000
    price_max_czk: int = 13_500_000
    min_area_sqm: float = 79
    min_rooms: int = 3
    # Optional rules, used by friends' profiles; the defaults leave the owner's search unchanged.
    sreality_district_ids: str = ""  # "5006,5007" = Praha 6 + 7; empty = whole region
    districts: list[str] = []  # listing's district must be one of these; empty = any Prague district
    max_area_sqm: Optional[float] = None
    ownership: str = ""  # sreality ids; "1" = personal (not cooperative)
    allow_panel: bool = False
    price_margin_pct: float = 0  # listings this much over price_max are kept and flagged over budget
    fetch_details: bool = False  # one extra sreality request per new listing: floor, condition, tram

    @property
    def price_ceiling(self) -> int:
        """Highest price that still passes: the maximum plus the margin."""
        return int(self.price_max_czk * (1 + self.price_margin_pct / 100))


class TransitConfig(BaseModel):
    prague_score: int = 100


class NearPoint(BaseModel):
    """A place the person wants to walk to; closer listings get more points."""
    name: str
    lat: float
    lon: float
    full_within_m: float = 500
    zero_at_m: float = 1500
    points: float = 20


class WishesConfig(BaseModel):
    """Soft criteria: they move the score and are shown as misses, but never remove a listing."""
    budget_czk: Optional[int] = None  # filled from search.price_max_czk
    near_point: Optional[NearPoint] = None
    bad_condition_penalty: float = 25
    panel_penalty: float = 10
    transit_within_m: float = 800
    transit_penalty: float = 5
    park_within_m: float = 800
    park_bonus: float = 5
    shop_within_m: float = 500
    shop_bonus: float = 5
    bad_condition_is_miss: bool = True  # False: shown as a note only (fine when the price fits)
    neighbourhoods: list[str] = []  # preferred parts of town, matched in the listing's location text
    other_neighbourhood_penalty: float = 0  # elsewhere: these points off and a miss
    no_lift_penalty: float = 0  # > 0: a building without a lift loses these points and counts as a miss
    outdoor_bonus: float = 0  # balcony, terrace or loggia
    max_misses: int = 2  # listings with more misses are not shown


class ScoringConfig(BaseModel):
    weights: dict[str, float] = {
        "price_attractiveness": 0.45,
        "transit": 0.25,
        "room_count": 0.15,
        "property_type": 0.15,
    }
    price_cap_czk: int = 12_000_000
    price_penalty_per_million_over: int = 10
    room_scores: dict[str, int] = {}
    type_scores: dict[str, int] = {}
    transit: TransitConfig = TransitConfig()
    wishes: Optional[WishesConfig] = None  # set = price score plus wish points; unset = weighted model

    @field_validator("weights")
    @classmethod
    def weights_sum_to_one(cls, v: dict[str, float]) -> dict[str, float]:
        total = sum(v.values())
        if abs(total - 1.0) > 0.01:
            msg = f"Scoring weights must sum to 1.0, got {total}"
            raise ValueError(msg)
        return v


class EnricherConfig(BaseModel):
    request_delay_seconds: list[float] = [2.0, 4.0]
    max_retries: int = 1
    user_agent: str = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"


class DriveConfig(BaseModel):
    remote_folder: str = "Home Search - Prague"
    share_link: str = "https://drive.google.com/drive/folders/1YfuWoaifh662Qd1YdIUO6NBGO0GZqgKt"  # "" hides it


class DataConfig(BaseModel):
    master_csv: str = "data/master_v2.csv"
    last_report_file: str = "data/last_report.txt"  # ISO date of the last sent report, synced to Drive
    price_history_csv: str = "data/price_history.csv"
    failed_parses_dir: str = "data/failed_parses"
    parks_csv: str = "data/parks_praha.csv"


class AppConfig(BaseModel):
    email: EmailConfig = EmailConfig()
    search: SearchConfig = SearchConfig()
    scoring: ScoringConfig = ScoringConfig()
    enricher: EnricherConfig = EnricherConfig()
    drive: DriveConfig = DriveConfig()
    data: DataConfig = DataConfig()
    sources: list[str] = ["sreality", "email"]  # friends' profiles use sreality only


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load configuration from YAML file, with env var overrides."""
    config_path = Path(path)
    if not config_path.exists():
        msg = f"Config file not found: {config_path}"
        raise FileNotFoundError(msg)

    with open(config_path) as f:
        raw: dict[str, Any] = yaml.safe_load(f)

    config = AppConfig(**raw)

    # Environment variable overrides (secrets stay out of config.yaml)
    if addr := os.environ.get("EMAIL_ADDRESS"):
        config.email.address = addr
    if pw := os.environ.get("EMAIL_APP_PASSWORD"):
        config.email.app_password = pw
    # A friend's profile must never fall back to the owner's recipient list.
    if config.email.recipients_from_env and (recip := os.environ.get("REPORT_RECIPIENTS")):
        config.email.report_recipients = [r.strip() for r in recip.split(",")]
    if config.scoring.wishes and config.scoring.wishes.budget_czk is None:
        config.scoring.wishes.budget_czk = config.search.price_max_czk
    return config
