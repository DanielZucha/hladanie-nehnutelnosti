"""Report generation: HTML email with outlier table and scatter plot. Czech language."""

import io
import logging
from datetime import datetime
from html import escape

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# Czech month names for date formatting
_CZ_MONTHS = {
    1: "ledna", 2: "února", 3: "března", 4: "dubna",
    5: "května", 6: "června", 7: "července", 8: "srpna",
    9: "září", 10: "října", 11: "listopadu", 12: "prosince",
}

# Czech property type labels
_CZ_TYPES = {
    "house": "dům",
    "apartment": "byt",
}


def _cz_date(dt: datetime) -> str:
    """Format date in Czech: '30. března 2026'."""
    return f"{dt.day}. {_CZ_MONTHS[dt.month]} {dt.year}"


def generate_scatter_plot(df: pd.DataFrame, outlier_ids: set[str]) -> bytes:
    """Generate 2D scatter plot: X=price efficiency, Y=usable area.

    Returns PNG bytes.
    """
    plot_df = df.copy()
    plot_df["composite_score"] = pd.to_numeric(plot_df["composite_score"], errors="coerce")
    plot_df["price_score"] = pd.to_numeric(plot_df.get("price_score", 0), errors="coerce")
    plot_df["size_sqm"] = pd.to_numeric(plot_df["size_sqm"], errors="coerce")
    plot_df = plot_df.dropna(subset=["price_score"])

    x = plot_df["price_score"].fillna(0)
    y = plot_df["size_sqm"].fillna(0)

    is_outlier = plot_df["property_id"].isin(outlier_ids)

    fig, ax = plt.subplots(figsize=(10, 7))

    ax.scatter(
        x[~is_outlier], y[~is_outlier],
        c="#94a3b8", alpha=0.5, s=30, label="Ostatní nabídky",
    )
    ax.scatter(
        x[is_outlier], y[is_outlier],
        c="#ef4444", alpha=0.9, s=80, label="Top výběr", zorder=5,
    )

    ax.set_xlabel("Cenová výhodnost (vyšší = levnější za m²)", fontsize=11)
    ax.set_ylabel("Užitná plocha (m²)", fontsize=11)
    ax.set_title("Přehled nemovitostí", fontsize=13)
    ax.legend(loc="upper left")
    ax.set_xlim(-5, 105)
    ax.grid(True, alpha=0.3)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=120, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf.read()


_SDN_THUMB = "?fl=res,400,300,3|shr,,20|jpg,90"  # sreality's image server refuses links without a size


def _photo_cell(row: pd.Series) -> str:
    """Linked thumbnail of the listing's first photo; empty when there is none."""
    src = str(row.get("image_url") or "").strip()
    if not src.startswith("https://"):
        return ""
    if ".sdn.cz/" in src and "?" not in src:
        src += _SDN_THUMB
    return (
        f'<a href="{escape(str(row.get("url", "#")), quote=True)}">'
        f'<img src="{escape(src, quote=True)}" width="160" alt="" '
        'style="display: block; width: 160px; border-radius: 6px;" /></a>'
    )


def generate_report_html(
    categorized_picks: dict[str, "pd.DataFrame"],
    total_count: int,
    new_count: int,
    weights: dict[str, float],
    scatter_cid: str = "scatter_plot",
    share_link: str = "",
    wishes: bool = False,
) -> str:
    """Generate HTML report email body in Czech with categorized picks."""
    now = _cz_date(datetime.now())

    _SECTION_CONFIG = {
        "top_composite": {
            "title": "Nejlepší celkové skóre",
            "color": "#ef4444",
            "description": "Nejlepší kombinace ceny, dostupnosti, dispozice a typu nemovitosti.",
        },
        "best_value": {
            "title": "Cenově nejvýhodnější",
            "color": "#22c55e",
            "description": "Nejnižší cena za m² -- stojí za prozkoumání.",
        },
        "largest": {
            "title": "Největší plocha",
            "color": "#3b82f6",
            "description": "Nejvíc metrů čtverečních v cenovém rozpětí.",
        },
        "matches_all": {
            "title": "Splňuje vše",
            "color": "#22c55e",
            "description": "Nové nabídky, které odpovídají všem přáním, seřazené podle skóre.",
        },
        "worth_considering": {
            "title": "Ke zvážení",
            "color": "#f59e0b",
            "description": "Jedno nebo dvě přání nesplňují, ale jinak vycházejí zajímavě. "
                           "Co nesedí, je uvedeno červeně.",
        },
    }

    sections_html = ""
    for category_key, section in _SECTION_CONFIG.items():
        picks = categorized_picks.get(category_key)
        if picks is None or picks.empty:
            continue

        rows_html = ""
        for i, (_, row) in enumerate(picks.iterrows(), 1):
            price_fmt = _format_price(row.get("price_total"))
            ppsqm_fmt = _format_price(row.get("price_per_sqm"))
            score = row.get("composite_score", "?")
            comment = _wish_comment(row) if wishes else _generate_comment(row)
            prop_type = _CZ_TYPES.get(str(row.get("property_type", "")), "?")
            size_cat = row.get("size_category", "")
            label = f"{prop_type} {size_cat}".strip()

            rows_html += f"""
            <tr style="border-bottom: 1px solid #e2e8f0;">
                <td style="padding: 8px;">{i}</td>
                <td style="padding: 8px; width: 160px;">{_photo_cell(row)}</td>
                <td style="padding: 8px;">
                    <a href="{row.get('url', '#')}" style="color: #2563eb;">
                        {label}
                    </a>
                </td>
                <td style="padding: 8px;">{row.get('location', '?')}</td>
                <td style="padding: 8px;">{price_fmt}</td>
                <td style="padding: 8px;">{ppsqm_fmt}/m²</td>
                <td style="padding: 8px;">{row.get('size_sqm', '?')} m²</td>
                <td style="padding: 8px; font-weight: bold;">{score}</td>
                <td style="padding: 8px; font-size: 0.9em; color: #475569;">{comment}</td>
            </tr>
            """

        sections_html += f"""
        <h2 style="color: #334155; margin-top: 25px;">
            <span style="color: {section['color']};">&#9679;</span> {section['title']}
        </h2>
        <p style="color: #64748b; font-size: 0.9em; margin-top: -8px;">{section['description']}</p>

        <table style="width: 100%; border-collapse: collapse; font-size: 0.95em;">
            <thead>
                <tr style="background: #f8fafc; border-bottom: 2px solid #cbd5e1;">
                    <th style="padding: 8px; text-align: left;">#</th>
                    <th style="padding: 8px; text-align: left;">Foto</th>
                    <th style="padding: 8px; text-align: left;">Nemovitost</th>
                    <th style="padding: 8px; text-align: left;">Lokalita</th>
                    <th style="padding: 8px; text-align: left;">Cena</th>
                    <th style="padding: 8px; text-align: left;">Kč/m²</th>
                    <th style="padding: 8px; text-align: left;">Plocha</th>
                    <th style="padding: 8px; text-align: left;">Skóre</th>
                    <th style="padding: 8px; text-align: left;">Proč</th>
                </tr>
            </thead>
            <tbody>
                {rows_html}
            </tbody>
        </table>
        """

    drive_html = f"""
        <div style="background: #f1f5f9; padding: 12px 16px; border-radius: 8px; margin-top: 30px;">
            <a href="{escape(share_link, quote=True)}" style="color: #2563eb; font-weight: bold;">
                Všechny nabídky na Google Drive
            </a>
        </div>""" if share_link else ""
    score_text = (
        "cenu za m² a vaše přání (pěší dostupnost, stav, typ domu, MHD, park, obchod)"
        if wishes else _weights_text(weights)
    )

    html = f"""
    <html>
    <body style="font-family: -apple-system, BlinkMacSystemFont, sans-serif; max-width: 900px; margin: 0 auto; padding: 20px;">
        <h1 style="color: #1e293b;">Přehled nemovitostí -- {now}</h1>

        <div style="background: #f1f5f9; padding: 12px 16px; border-radius: 8px; margin-bottom: 20px;">
            <strong>{total_count}</strong> sledovaných nabídek celkem |
            <strong>{new_count}</strong> nových od posledního reportu
        </div>

        {sections_html}

        <h2 style="color: #334155; margin-top: 30px;">Přehled trhu</h2>
        <img src="cid:{scatter_cid}" style="width: 100%; max-width: 700px;" alt="Graf nemovitostí" />

        {drive_html}

        <hr style="margin-top: 20px; border: none; border-top: 1px solid #e2e8f0;" />
        <p style="font-size: 0.85em; color: #94a3b8;">
            Generováno automaticky. Skóre zohledňuje: {score_text}.
        </p>
    </body>
    </html>
    """
    return html


_CZ_WEIGHTS = {
    "price_attractiveness": "cenovou výhodnost",
    "transit": "dopravní dostupnost",
    "room_count": "počet pokojů",
    "property_type": "typ nemovitosti",
}


def _weights_text(weights: dict[str, float]) -> str:
    """'cenovou výhodnost (45 %), ...' from the configured weights."""
    return ", ".join(f"{_CZ_WEIGHTS.get(k, k)} ({round(v * 100)} %)" for k, v in weights.items())


def _format_price(val) -> str:
    """Format price as '5 900 000 Kč'."""
    try:
        num = int(float(val))
        return f"{num:,} Kč".replace(",", " ")
    except (ValueError, TypeError):
        return "?"


def _wish_comment(row: pd.Series) -> str:
    """Floor, condition, misses (red) and notes (grey) for a profile with wishes."""
    def num(key: str):
        v = pd.to_numeric(row.get(key), errors="coerce")
        return None if pd.isna(v) else int(v)

    facts = []
    floor, total = num("floor"), num("floors_total")
    if floor is not None and floor >= 1:
        facts.append(f"{floor}. podlaží" + (f" z {total}" if total else ""))
    condition = str(row.get("condition") or "").strip()
    if condition and condition.lower() != "nan":
        facts.append(condition.lower())

    def items(key: str) -> list[str]:
        val = str(row.get(key) or "")
        return [escape(x) for x in val.split("; ") if x and x.lower() != "nan"]

    lines = [escape(", ".join(facts))] if facts else []
    if misses := items("wish_misses"):
        lines.append(f'<span style="color: #dc2626; font-weight: bold;">Nesplňuje: {", ".join(misses)}</span>')
    if notes := items("wish_notes"):
        lines.append(f'<span style="color: #64748b;">{", ".join(notes)}</span>')
    return "<br>".join(lines)


def _generate_comment(row: pd.Series) -> str:
    """Generate a one-line Czech comment for why this property is interesting."""
    parts = []

    price = row.get("price_total")
    try:
        price_val = int(float(price))
        if price_val <= 8_000_000:
            parts.append("Velmi výhodná cena")
        elif price_val <= 12_000_000:
            parts.append("V rozpočtu")
        else:
            over = (price_val - 12_000_000) / 1_000_000
            parts.append(f"{over:.1f}M nad limitem")
    except (ValueError, TypeError):
        pass

    size_cat = str(row.get("size_category", ""))
    if size_cat and size_cat.startswith(("4", "5")):
        parts.append(f"{size_cat}")

    return ". ".join(parts) if parts else "Dobré celkové skóre"
