"""Configuration, dynamic brand customization, plan tiers, safety caps, and verified custom emoji IDs."""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple
from dotenv import load_dotenv

load_dotenv(dotenv_path=Path(__file__).with_name(".env"))


@dataclass(frozen=True)
class PlanTier:
    key: str
    name: str
    max_accounts: int
    max_ads: int
    max_groups_per_account: int
    remove_bio_label: bool
    remove_name_label: bool
    usd_30d: int
    usd_90d: int
    stars_30d: int
    stars_90d: int
    hourly_cap: int
    daily_cap: int
    min_send_delay: int


PLANS: Dict[str, PlanTier] = {
    "mob": PlanTier(
        key="mob",
        name="Free tier (Starter)",
        max_accounts=5,
        max_ads=3,
        max_groups_per_account=80,
        remove_bio_label=False,
        remove_name_label=False,
        usd_30d=0,
        usd_90d=0,
        stars_30d=0,
        stars_90d=0,
        hourly_cap=45,
        daily_cap=240,
        min_send_delay=8,
    ),
    "king": PlanTier(
        key="king",
        name="Ultra (King)",
        max_accounts=10,
        max_ads=5,
        max_groups_per_account=500,
        remove_bio_label=False,
        remove_name_label=False,
        usd_30d=2,
        usd_90d=4,
        stars_30d=150,
        stars_90d=300,
        hourly_cap=80,
        daily_cap=500,
        min_send_delay=6,
    ),
    "god": PlanTier(
        key="god",
        name="Pro (God)",
        max_accounts=15,
        max_ads=7,
        max_groups_per_account=500,
        remove_bio_label=True,
        remove_name_label=False,
        usd_30d=4,
        usd_90d=8,
        stars_30d=300,
        stars_90d=600,
        hourly_cap=110,
        daily_cap=800,
        min_send_delay=5,
    ),
    "max": PlanTier(
        key="max",
        name="Max (Non-believer)",
        max_accounts=20,
        max_ads=10,
        max_groups_per_account=500,
        remove_bio_label=True,
        remove_name_label=True,
        usd_30d=8,
        usd_90d=15,
        stars_30d=600,
        stars_90d=1150,
        hourly_cap=140,
        daily_cap=1200,
        min_send_delay=5,
    ),
}


# Real verified Telegram custom_emoji_id entities
PREMIUM_EMOJIS: Dict[str, Tuple[str, str]] = {
    "rocket": ("6041705726206808304", "🚀"),
    "gear": ("5893161718179173515", "⚙️"),
    "warn": ("5904692292324692386", "⚠️"),
    "phone": ("5895652322469482989", "📱"),
    "sparkle": ("5893321843149902412", "✨"),
    "briefcase": ("5893255507380014983", "💼"),
    "star": ("5839116473951328489", "⭐"),
    "crown": ("5807868868886009920", "👑"),
    "announce": ("5771695636411847302", "📢"),
    "chat": ("5891169510483823323", "💬"),
    "bot": ("5931415565955503486", "🤖"),
    "stats": ("5931472654660800739", "📊"),
    "heart": ("5395804191769763641", "❤️"),
}

EMOJI_ALIASES: Dict[str, str] = {
    "shield": "warn",
    "lock": "briefcase",
    "active": "sparkle",
    "stopped": "warn",
    "topic": "announce",
    "folder": "briefcase",
    "clock": "gear",
    "premium": "crown",
    "check": "sparkle",
    "fire": "rocket",
    "bolt": "rocket",
    "info": "stats",
}


def _resolve_emoji(key: str) -> Tuple[str, str]:
    resolved_key = EMOJI_ALIASES.get(key, key)
    return PREMIUM_EMOJIS.get(resolved_key, ("6041705726206808304", "🚀"))


def tg_emoji(key: str) -> str:
    """Render Bot API 9.4+ HTML custom emoji tag with strict alt-text fallback."""
    cid, alt = _resolve_emoji(key)
    if os.getenv("USE_CUSTOM_EMOJIS", "true").lower() == "true":
        return f'<tg-emoji emoji-id="{cid}">{alt}</tg-emoji>'
    return alt


def emoji_id(key: str) -> Optional[str]:
    if os.getenv("USE_CUSTOM_EMOJIS", "true").lower() == "true":
        return _resolve_emoji(key)[0]
    return None


def _parse_admin_ids(raw: str) -> Tuple[int, ...]:
    ids = []
    for part in raw.split(","):
        p = part.strip()
        if p.lstrip("-").isdigit():
            ids.append(int(p))
    return tuple(ids)


def _parse_required_chats(raw: str) -> Tuple[Tuple[str, str, str], ...]:
    """
    Parse FORCE_JOIN_CHATS formatted as:
      @chat1|Join @chat1|https://t.me/chat1,@chat2|Join @chat2|https://t.me/+invite
    """
    items = []
    for entry in raw.split(","):
        chunk = entry.strip()
        if not chunk:
            continue
        parts = [p.strip() for p in chunk.split("|")]
        if len(parts) == 3:
            items.append((parts[0], parts[1], parts[2]))
        elif len(parts) == 1:
            handle = parts[0]
            url = f"https://t.me/{handle.lstrip('@')}" if not handle.startswith("http") else handle
            items.append((handle, f"Join {handle}", url))
    return tuple(items)


@dataclass(frozen=True)
class Settings:
    bot_token: str = os.getenv("BOT_TOKEN", "")
    api_id: int = int(os.getenv("TG_API_ID", "0") or "0")
    api_hash: str = os.getenv("TG_API_HASH", "")
    encryption_key: str = os.getenv("SESSION_ENCRYPTION_KEY", "")
    db_path: str = os.getenv("DB_PATH", "flarevo_bot.db")

    # White-label Brand Customization (@flarevo default, override in .env)
    bot_name: str = os.getenv("BOT_NAME", "Flarevo Campaigns")
    brand_handle: str = os.getenv("BRAND_HANDLE", "@flarevo")
    support_contact: str = os.getenv("SUPPORT_CONTACT", "@flarevo")
    about_url: str = os.getenv("ABOUT_URL", "https://t.me/flarevo")
    powered_by_url: str = os.getenv("POWERED_BY_URL", "https://t.me/flarevo")
    tos_url: str = os.getenv("TOS_URL", "https://t.me/flarevo")
    bio_brand_label: str = os.getenv("BIO_BRAND_LABEL", "AdBot by @flarevo")
    name_brand_suffix: str = os.getenv("NAME_BRAND_SUFFIX", "| @flarevo")

    admin_ids: Tuple[int, ...] = _parse_admin_ids(os.getenv("ADMIN_IDS", ""))
    required_chats: Tuple[Tuple[str, str, str], ...] = _parse_required_chats(
        os.getenv("FORCE_JOIN_CHATS", "")
    )
    enforce_force_join: bool = os.getenv("ENFORCE_FORCE_JOIN", "false").lower() == "true"


settings = Settings()
