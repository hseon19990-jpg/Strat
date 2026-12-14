"""Modular SMMMAIN Telegram bot.

The original bot grew as a single script. The sections below are imported in
the same order as the original file, then receive the combined namespace.
That compatibility layer lets the refactor happen without changing callback
behaviour or deployment commands. New work should go in the smallest relevant
section instead of growing ``bot.py``.
"""

from importlib import import_module

_SECTION_NAMES = (
    "shared",
    "database",
    "users",
    "wheel",
    "accounts",
    "session_health",
    "referrals",
    "security",
    "number_admin",
    "buyback",
    "tg_numbers",
    "cheap_sessions",
    "star_market",
    "services",
    "legendary_comment",
    "ui",
    "onboarding",
    "messages",
    "callback_groups_01",
    "callback_groups_02",
    "callback_groups_03",
    "callback_groups_04",
    "order_inspect",
    "callbacks",
    "smm_payments",
    "payments",
    "reaction_operations",
    "funding",
    "funding_boost",
    "join_rewards",
    "application",
)

# وحدات اختيارية: إن لم يوجد ملفها في المستودع يُتجاوز بدل أن يتعطل الإقلاع.
_OPTIONAL_SECTIONS = {"join_rewards"}


def _load_section(name):
    try:
        return import_module(f".{name}", __name__)
    except ModuleNotFoundError as exc:
        if name in _OPTIONAL_SECTIONS and exc.name == f"{__name__}.{name}":
            return None
        raise


_sections = [m for m in (_load_section(n) for n in _SECTION_NAMES) if m is not None]
_namespace = {}
for _section in _sections:
    _namespace.update(
        {key: value for key, value in vars(_section).items() if not key.startswith("__")}
    )

# Functions resolve names in their defining module. Give every section the
# same final namespace so cross-domain calls retain the old runtime behaviour.
for _section in _sections:
    for _key, _value in _namespace.items():
        if not _key.startswith("__"):
            setattr(_section, _key, _value)

globals().update(_namespace)

__all__ = [key for key in _namespace if not key.startswith("_")]
