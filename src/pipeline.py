"""Main pipeline entry points. Run via: python -m src.pipeline <command>"""

import base64
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

import pandas as pd
import requests

from src.config import AppConfig, load_config
from src.drive_sync import download_csv, download_folder, ensure_remote_folder, upload_csv
from src.geo import load_parks, nearest_park_m
from src.gmail_client import fetch_new_alerts, label_processed, send_html_email
from src.parsers import ceskereality, idnes, sreality
from src.region_filter import filter_master, filter_records
from src.reporter import generate_report_html, generate_scatter_plot
from src.scorer import identify_categorized_picks, identify_wish_picks, score_dataframe
from src.storage import PropertyRecord, deduplicate_and_merge, read_master, write_master

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _session(config: AppConfig) -> requests.Session:
    """HTTP session with the configured browser user agent."""
    session = requests.Session()
    session.headers.update({"User-Agent": config.enricher.user_agent})
    return session


def _merge(
    config: AppConfig, records: list[PropertyRecord], label: str, log_drops: bool = False,
) -> None:
    """Apply hard rules, then merge survivors into the master CSV."""
    records = filter_records(records, config.search, log_drops)
    if not records:
        logger.info("%s: nothing passed the rules", label)
        return
    path = config.data.master_csv
    merged, new_count, updated_count = deduplicate_and_merge(read_master(path), records)
    write_master(merged, path)
    logger.info("%s: %d new, %d updated, %d total", label, new_count, updated_count, len(merged))


def _read_rule_passing(config: AppConfig) -> pd.DataFrame:
    """Master rows that pass today's rules; old corridor/house rows drop out here."""
    return filter_master(read_master(config.data.master_csv), config.search)


def run_parse(config_path: str = "config.yaml") -> None:
    """Fetch iDNES/ceskereality alert emails, enrich iDNES from detail pages, merge."""
    config = load_config(config_path)
    emails = fetch_new_alerts(
        config.email.address, config.email.app_password, config.email.alert_senders,
    )
    if not emails:
        logger.info("No new alert emails.")
        return

    session = _session(config)
    delay = tuple(config.enricher.request_delay_seconds)
    records: list[PropertyRecord] = []
    processed: list[str] = []

    for em in emails:
        sender, html = em["sender"].lower(), em["html_body"]
        parsed: list = []
        if html and "ceskereality" in sender:
            parsed = ceskereality.parse_email_html(html)
            records.extend(ceskereality.email_listings_to_records(parsed))
        elif html and "idnes" in sender:
            parsed = idnes.parse_email_html(html)
            records.extend(idnes.email_listings_to_records(parsed, session, delay))
        # Domain + subject only (no addresses in public CI logs); 0 on a real alert means the format changed.
        logger.info("Email %s | %s: %d listings", sender.split("@")[-1].rstrip(">"), em["subject"], len(parsed))
        if parsed:  # 0 may be a parser bug: leave unlabelled so a fixed parser retries it
            processed.append(em["uid"])

    # Label only after a successful merge, so a failed run retries the same alerts.
    _merge(config, records, "Email alerts", log_drops=True)
    label_processed(config.email.address, config.email.app_password, processed)


def run_scrape(config_path: str = "config.yaml") -> None:
    """Fetch the full filtered sreality inventory and merge; first-seen date marks new listings."""
    config = load_config(config_path)
    session = _session(config)
    records = filter_records(sreality.scrape_listings(session, config.search), config.search)
    if config.search.fetch_details:
        # Only listings without a floor yet: new ones, plus earlier ones whose detail could not be read.
        master = read_master(config.data.master_csv)
        have = set(master.loc[master["floor"] != "", "property_id"])
        todo = [r for r in records if r.property_id not in have]
        sreality.add_details(session, todo, tuple(config.enricher.request_delay_seconds))
    parks = load_parks(config.data.parks_csv)
    for rec in records:
        rec.park_m = nearest_park_m(rec.lat, rec.lon, parks)
    _merge(config, records, "sreality")


def run_score(config_path: str = "config.yaml") -> None:
    """Re-score the master CSV; rows failing today's rules are purged."""
    config = load_config(config_path)
    df = _read_rule_passing(config)
    if df.empty:
        logger.info("No master rows pass the rules. Nothing to score.")
        if Path(config.data.master_csv).exists():  # never create a master from nothing
            write_master(df, config.data.master_csv)
        return
    write_master(score_dataframe(df, config.scoring), config.data.master_csv)


def report_cutoff(today: date) -> str:
    """Listings first seen after this date are new: Tue looks back to Fri, Fri (and manual runs) 3 days."""
    days = 4 if today.weekday() == 1 else 3
    return (today - timedelta(days=days)).isoformat()


def read_last_report(path: str | Path) -> Optional[str]:
    """ISO date of the last sent report, or None when the file is missing or unreadable."""
    try:
        return date.fromisoformat(Path(path).read_text().strip()).isoformat()
    except (OSError, ValueError):
        return None


def write_last_report(path: str | Path, day: date) -> None:
    """Record the date a report was sent."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(day.isoformat() + "\n")


def report_since(last_report: Optional[str], today: date) -> str:
    """Report listings first seen after the last sent report; fixed Tue/Fri window if unknown."""
    if last_report and last_report <= today.isoformat():
        return last_report
    return report_cutoff(today)


def _build_report(config: AppConfig, scored: pd.DataFrame, new_listings: pd.DataFrame) -> tuple[str, bytes]:
    """Report HTML and scatter plot PNG for the given new listings."""
    wishes = config.scoring.wishes
    if wishes:
        picks = identify_wish_picks(new_listings, max_misses=wishes.max_misses)
    else:
        picks = identify_categorized_picks(new_listings, per_category=5)
    pick_ids = {pid for cat in picks.values() for pid in cat["property_id"]}
    html = generate_report_html(
        categorized_picks=picks,
        total_count=len(scored),
        new_count=len(new_listings),
        weights=config.scoring.weights,
        share_link=config.drive.share_link,
        wishes=bool(wishes),
    )
    return html, generate_scatter_plot(scored, pick_ids)


def run_preview(config_path: str = "config.yaml") -> None:
    """Write the report to data/preview_<config>.html with pictures embedded; sends nothing.

    Shows what the next report would contain. Photos are downloaded and embedded so the
    file also displays where pages have no internet access.
    """
    config = load_config(config_path)
    scored = score_dataframe(_read_rule_passing(config), config.scoring)
    since = report_since(read_last_report(config.data.last_report_file), date.today())
    new_listings = scored[scored["scrape_date"] > since] if not scored.empty else scored
    if new_listings.empty:
        logger.info("No new listings since %s. No preview written.", since)
        return
    html, plot = _build_report(config, scored, new_listings)
    session = _session(config)

    def embed(match: re.Match) -> str:
        try:
            resp = session.get(match.group(1).replace("&amp;", "&"), timeout=20)
            resp.raise_for_status()
        except requests.RequestException:
            return match.group(0)
        return f'src="data:image/jpeg;base64,{base64.b64encode(resp.content).decode()}"'

    html = re.sub(r'src="(https://[^"]+)"', embed, html)
    html = html.replace("cid:scatter_plot", "data:image/png;base64," + base64.b64encode(plot).decode())
    out = Path("data") / f"preview_{Path(config_path).stem}.html"
    out.write_text(html)
    logger.info("Preview with %d new listings written to %s", len(new_listings), out)


def run_report(config_path: str = "config.yaml") -> None:
    """Score, pick and email the report for listings first seen since the last sent report."""
    config = load_config(config_path)
    df = _read_rule_passing(config)
    if df.empty:
        logger.info("Master CSV is empty. No report to send.")
        return

    scored = score_dataframe(df, config.scoring)
    write_master(scored, config.data.master_csv)

    since = report_since(read_last_report(config.data.last_report_file), date.today())
    logger.info("Reporting listings first seen after %s", since)
    new_listings = scored[scored["scrape_date"] > since]
    if new_listings.empty:
        logger.info("No new listings since last report. Skipping.")
        return

    if not config.email.report_recipients:
        logger.warning("No report recipients configured. Nothing sent.")
        return
    html, plot = _build_report(config, scored, new_listings)
    send_html_email(
        email_address=config.email.address,
        app_password=config.email.app_password,
        to=config.email.report_recipients,
        subject=f"Přehled nemovitostí -- {datetime.now().strftime('%d. %m. %Y')}",
        html_body=html,
        inline_images={"scatter_plot": plot},
    )
    write_last_report(config.data.last_report_file, date.today())
    logger.info("Report sent to %d recipients", len(config.email.report_recipients))


def run_sync_up(config_path: str = "config.yaml") -> None:
    """Upload master CSV to Google Drive via rclone."""
    config = load_config(config_path)
    master_path = Path(config.data.master_csv)
    if not master_path.exists():
        logger.info("No master CSV to upload.")
        return
    ensure_remote_folder(config.drive.remote_folder)
    upload_csv(master_path, config.drive.remote_folder)
    upload_csv(config.data.last_report_file, config.drive.remote_folder)  # skipped if absent


def run_sync_down(config_path: str = "config.yaml") -> None:
    """Download master CSV from Google Drive via rclone."""
    config = load_config(config_path)
    ensure_remote_folder(config.drive.remote_folder)
    download_csv(config.drive.remote_folder, Path(config.data.master_csv))
    download_csv(config.drive.remote_folder, Path(config.data.last_report_file))


def _ingest(config_path: str) -> list[str]:
    """Run both sources; one failing must not stop the other. Returns error messages."""
    errors = []
    sources = load_config(config_path).sources
    steps = [s for name, s in (("email", run_parse), ("sreality", run_scrape)) if name in sources]
    for step in steps:
        try:
            step(config_path)
        except Exception as exc:  # report at the end so the run is marked failed
            logger.exception("%s failed", step.__name__)
            errors.append(f"{step.__name__}: {exc}")
    return errors


def _finish(errors: list[str]) -> None:
    """Exit non-zero when a source failed, so GitHub emails a failure notice."""
    if errors:
        logger.error("Completed with errors: %s", errors)
        sys.exit(1)


def run_daily(config_path: str = "config.yaml") -> None:
    """Daily: pull CSV -> emails + sreality -> score -> push CSV."""
    run_sync_down(config_path)
    errors = _ingest(config_path)
    run_score(config_path)
    run_sync_up(config_path)
    _finish(errors)


def run_report_all(config_path: str = "config.yaml") -> None:
    """Report day: pull CSV -> emails + sreality -> report -> push CSV."""
    run_sync_down(config_path)
    errors = _ingest(config_path)
    run_report(config_path)
    run_sync_up(config_path)
    _finish(errors)


PROFILES_DIR = "profiles"  # friends' profile files, kept on Drive (the repository is public)


def _drop_traceback(record: logging.LogRecord) -> bool:
    record.exc_info = record.exc_text = None
    return True


def _hide_names_in_logs() -> None:
    """Run logs are public: no Drive paths (they name the person's folder and files) and no tracebacks."""
    logging.getLogger("src.drive_sync").disabled = True
    for handler in logging.getLogger().handlers:
        handler.addFilter(_drop_traceback)


def run_profiles(command: str) -> None:
    """Run one command for every profile file from Drive; one failing profile does not stop the rest."""
    if command not in ("daily", "report-all", "preview"):
        sys.exit(f"profiles: unsupported command {command!r}")
    drive = load_config().drive
    download_folder(f"{drive.remote_folder}/{PROFILES_DIR}", PROFILES_DIR)
    _hide_names_in_logs()
    failed = 0
    paths = sorted(Path(PROFILES_DIR).glob("*.yaml"))
    only = os.environ.get("PROFILE_NUMBER", "").strip()  # manual test of one profile, by its position
    for number, path in enumerate(paths, 1):  # numbers, not names: run logs are public
        if only and only != str(number):
            continue
        try:
            COMMANDS[command](str(path))
        except (Exception, SystemExit) as exc:
            logger.error("Profile %d of %d failed: %s", number, len(paths), type(exc).__name__)
            failed += 1
    logger.info("Profiles: %d run, %d failed", len(paths), failed)
    if failed:
        sys.exit(1)


COMMANDS = {
    "parse": run_parse,
    "scrape": run_scrape,
    "score": run_score,
    "report": run_report,
    "preview": run_preview,
    "sync-up": run_sync_up,
    "sync-down": run_sync_down,
    "daily": run_daily,
    "report-all": run_report_all,
}


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "profiles":
        run_profiles(sys.argv[2])
        return
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print("Usage: python -m src.pipeline <command>")
        print(f"Commands: {', '.join(COMMANDS)}, profiles <daily|report-all|preview>")
        sys.exit(1)
    config_path = sys.argv[2] if len(sys.argv) > 2 else "config.yaml"
    COMMANDS[sys.argv[1]](config_path)


if __name__ == "__main__":
    main()
