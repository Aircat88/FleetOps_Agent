"""Semantic Console themes and responsive width policy."""

from __future__ import annotations

from dataclasses import dataclass
import os


@dataclass(frozen=True, slots=True)
class ConsoleTheme:
    text: str
    muted: str
    accent: str
    success: str
    warning: str
    error: str
    surface: str
    border: str
    diff_added: str
    diff_removed: str
    selection: str
    color: bool = True


DARK_THEME = ConsoleTheme(
    text="#e5e7eb", muted="#9ca3af", accent="#22d3ee", success="#4ade80",
    warning="#facc15", error="#f87171", surface="#111827", border="#4b5563",
    diff_added="#4ade80", diff_removed="#f87171", selection="#164e63",
)
LIGHT_THEME = ConsoleTheme(
    text="#111827", muted="#4b5563", accent="#0369a1", success="#15803d",
    warning="#a16207", error="#b91c1c", surface="#ffffff", border="#6b7280",
    diff_added="#15803d", diff_removed="#b91c1c", selection="#bae6fd",
)
PLAIN_THEME = ConsoleTheme(*("" for _ in range(11)), color=False)


def select_theme(environment: dict[str, str] | None = None) -> ConsoleTheme:
    env = os.environ if environment is None else environment
    if "NO_COLOR" in env or env.get("TERM", "").casefold() == "dumb":
        return PLAIN_THEME
    colorfgbg = env.get("COLORFGBG", "")
    try:
        background = int(colorfgbg.rsplit(";", 1)[-1])
    except ValueError:
        return DARK_THEME
    return LIGHT_THEME if background >= 8 else DARK_THEME


@dataclass(frozen=True, slots=True)
class WidthPolicy:
    compact_logo: bool
    vertical_decisions: bool
    show_activity: bool
    show_mode: bool
    show_model: bool


def width_policy(columns: int) -> WidthPolicy:
    return WidthPolicy(
        compact_logo=columns < 64,
        vertical_decisions=columns < 80,
        show_activity=columns >= 120,
        show_mode=columns >= 120,
        show_model=columns >= 80,
    )
