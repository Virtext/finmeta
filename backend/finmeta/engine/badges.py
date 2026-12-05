"""Overlay badge values (SPEC \u00a78).

Turns Jellyfin MediaStreams + a TMDb vote score into the short strings the
compositor draws as text badges:

* resolution / hdr / audio  \u2192 detected by K9 ``engine.format_rules``
* rating                    \u2192 \u2605 7.8   (TMDb vote_average)

Missing data yields ``None`` so the caller omits the badge (SPEC \u00a78:
"Missing data \u2192 no badge, never a wrong badge").
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Sequence


def format_rating(vote_average: Optional[float]) -> Optional[str]:
    """TMDb vote_average to a \u2605 label (``None`` when no vote data)."""
    if vote_average is None:
        return None
    return f"\u2605 {vote_average:.1f}"


def _rule_value(element: str, streams: Sequence[Any], rules=None) -> Optional[str]:
    """Label for one rule-driven element via K9 format_rules (None => no badge)."""
    from finmeta.engine.format_rules import format_rule_value_for_element
    try:
        return format_rule_value_for_element(element, streams, rules)
    except Exception:
        # A misconfigured stored rule must not crash a whole plan; degrade to no badge.
        return None


def overlay_values(
    streams: Sequence[Any], vote_average: Optional[float],
    categories_rules: Optional[Dict[str, Any]] = None,
    status_label: Optional[str] = None,
    trending_rank: Optional[int] = None,
    network: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """Build the ``{overlay_name: value}`` map for all SPEC v1 overlays.

    resolution/hdr(dynamic range)/audio are detected by K9 format_rules against
    the item's MediaStreams -- an element with NO matching enabled rule yields
    ``None`` so it is never drawn (K9). rating stays TMDb-derived.
    ``status_label`` (K7a, TV shows only) is the already-formatted label
    from ``engine.tv_status.compute_tv_status`` (e.g. ``"NEW SEASON 12.11"``),
    or ``None`` for movies / shows with nothing worth showing.
    ``trending_rank`` (K7b) is a 1-10 rank from a configured MDBList
    trending list with ``rank_overlay`` on, formatted as ``"#<rank>"``, or
    ``None`` when the item isn't in any such list's top 10. ``network``
    (TV shows only) is the first entry of TMDb's own `networks`
    field (e.g. "Netflix"), or ``None`` for movies / shows TMDb has none for.
    Pass ``categories_rules`` (config overlays.format_rules) to override
    defaults.
    """
    values: Dict[str, Optional[str]] = {
        "resolution": _rule_value("resolution", streams, categories_rules),
        "hdr": _rule_value("hdr", streams, categories_rules),
        "audio": _rule_value("audio", streams, categories_rules),
        "rating": format_rating(vote_average),
        "status": status_label,
        "trending_rank": f"#{trending_rank}" if trending_rank else None,
        "network": network,
    }
    return values


def format_rating_value(key: str, value: float) -> str:
    """Canonical-scale K10 rating value (``engine.plan_builder.compute_ratings``)
    -> badge display string. Percent for the three 0-100 fields, one decimal
    otherwise (0-10 scale: imdb/tmdb/trakt; 0-5 scale: letterboxd, already
    rescaled to 0-10 by ``_to_scale`` before this is ever called).

    Single source of truth for both the apply renderer (``plan_builder.
    _overlay_poster``) and the editor's live preview (``api.routes_settings``)."""
    if key in ("rt_critic", "rt_audience", "metacritic"):
        return f"{int(round(value))}%"
    return f"{value:.1f}"


__all__ = [
    "format_rating", "overlay_values", "format_rating_value",
]
