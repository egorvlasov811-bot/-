"""Общее оформление сообщений бота: флаги лиг, короткие имена, плашки.

✅ — ставка, которую советуем; ❌ — что лучше пропустить (цена ниже честной
или перевеса нет). Уверенность — цветом: 🟢 высокая, 🟡 средняя, 🟠 низкая.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

MSK = timezone(timedelta(hours=3))
DIV = "━━━━━━━━━━━━━━"

FLAGS = {"PL": "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "ELC": "🏴󠁧󠁢󠁥󠁮󠁧󠁿", "PD": "🇪🇸", "BL1": "🇩🇪", "SA": "🇮🇹",
         "FL1": "🇫🇷", "DED": "🇳🇱", "PPL": "🇵🇹", "CL": "🏆", "EL": "🏆", "ECL": "🏆"}
CONF = {"высокая": "🟢 высокая", "средняя": "🟡 средняя", "низкая": "🟠 низкая"}
NUM = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]

_SUFFIX = re.compile(r"^(?:(?:FC|AFC|CF)\s+)|(?:\s+(?:FC|AFC|CF))$")


def esc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def short(name: str) -> str:
    """«Newcastle United FC» -> «Newcastle United» (служебные FC/AFC/CF)."""
    out = _SUFFIX.sub("", name or "").strip()
    return _SUFFIX.sub("", out).strip() or name


def flag(code: str) -> str:
    return FLAGS.get(code, "⚽")


def conf(level: str) -> str:
    return CONF.get(level, level)


def num(i: int) -> str:
    return NUM[i] if 0 <= i < len(NUM) else f"{i + 1}."


def msk(utc: str, fmt: str = "%d.%m %H:%M") -> str:
    try:
        return datetime.fromisoformat(utc.replace("Z", "+00:00")).astimezone(MSK).strftime(fmt)
    except (ValueError, AttributeError):
        return ""


def pct(x) -> str:
    return "—" if x is None else f"{x * 100:.0f}%"
