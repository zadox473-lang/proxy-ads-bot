"""Bot API 9.4 - 10.5 helpers, icons, reactions, Stars subscriptions, and universal animated premium_loader."""

import asyncio
import html
import logging
import random
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Optional

import aiohttp
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import tg_emoji


def icon_button(
    text: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    custom_emoji_id: Optional[str] = None,
    style: Optional[str] = None,
) -> InlineKeyboardButton:
    """
    Build an InlineKeyboardButton with Bot API 9.4+ icon_custom_emoji_id & style,
    falling back gracefully on older aiogram pydantic models.
    """
    kwargs: Dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if custom_emoji_id:
        kwargs["icon_custom_emoji_id"] = custom_emoji_id
    if style:
        kwargs["style"] = style
    try:
        return InlineKeyboardButton(**kwargs)
    except Exception:
        kwargs.pop("icon_custom_emoji_id", None)
        kwargs.pop("style", None)
        return InlineKeyboardButton(**kwargs)


class _PremiumLoaderHandle:
    def __init__(
        self,
        bot: Any,
        chat_id: int,
        title: str,
        steps: List[str],
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.title = title
        self.steps = steps or ["Processing request..."]
        self.message: Any = None
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None
        self._finished = False

    def _render_frame(self, idx: int) -> str:
        bars = ["▰▰▱▱▱▱", "▰▰▰▰▱▱", "▰▰▰▰▰▱", "▰▰▰▰▰▰", "▱▰▰▰▰▰", "▱▱▰▰▰▰"]
        spin_keys = ["gear", "sparkle", "rocket", "bolt"]
        bar = bars[idx % len(bars)]
        icon = tg_emoji(spin_keys[idx % len(spin_keys)])
        step_txt = self.steps[idx % len(self.steps)]
        return (
            f"<blockquote>{icon} <b>{html.escape(self.title)}</b>\n"
            f"<i>{step_txt}</i>\n"
            f"<code>{bar}</code></blockquote>"
        )

    async def start(self) -> None:
        try:
            await self.bot.send_chat_action(self.chat_id, "typing")
        except Exception:
            pass
        try:
            self.message = await self.bot.send_message(self.chat_id, self._render_frame(0))
        except Exception:
            self.message = None
            return
        self._task = asyncio.create_task(self._animate())

    async def _animate(self) -> None:
        idx = 1
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=0.9)
                break
            except asyncio.TimeoutError:
                pass
            if self._stop_event.is_set() or self._finished or not self.message:
                break
            try:
                await self.bot.send_chat_action(self.chat_id, "typing")
                await self.message.edit_text(self._render_frame(idx))
            except Exception:
                pass
            idx += 1

    async def finish(
        self,
        final_html: str,
        reply_markup: Optional[InlineKeyboardMarkup] = None,
        disable_web_page_preview: bool = True,
    ) -> None:
        """Stop animation and morph the loader cleanly into the final message."""
        self._finished = True
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if self.message:
            try:
                await self.message.edit_text(
                    final_html,
                    reply_markup=reply_markup,
                    disable_web_page_preview=disable_web_page_preview,
                )
                return
            except Exception:
                pass
        await self.bot.send_message(
            self.chat_id,
            final_html,
            reply_markup=reply_markup,
            disable_web_page_preview=disable_web_page_preview,
        )

    async def cleanup(self, delete_message: bool = True) -> None:
        self._stop_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if delete_message and not self._finished and self.message:
            try:
                await self.message.delete()
            except Exception:
                pass


@asynccontextmanager
async def premium_loader(
    bot: Any,
    chat_id: int,
    title: str,
    steps: Optional[List[str]] = None,
    delete_on_exit: bool = True,
) -> AsyncIterator[_PremiumLoaderHandle]:
    """
    Universal animated custom-emoji loader used across the entire bot so users
    never see a blank gap during network/MTProto operations.
    """
    handle = _PremiumLoaderHandle(bot, chat_id, title, steps or ["Connecting securely..."])
    await handle.start()
    try:
        yield handle
    finally:
        await handle.cleanup(delete_message=delete_on_exit)


async def call_raw_bot_api(
    bot_token: str,
    method: str,
    payload: Dict[str, Any],
    http_session: Optional[aiohttp.ClientSession] = None,
) -> Dict[str, Any]:
    if not bot_token:
        return {"ok": False, "error": "missing_bot_token"}
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    owns_session = http_session is None
    sess = http_session or aiohttp.ClientSession()
    try:
        async with sess.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
            return await resp.json()
    except Exception as exc:
        logging.debug("Bot API %s call skipped: %s", method, exc)
        return {"ok": False, "error": str(exc)}
    finally:
        if owns_session:
            await sess.close()


async def stream_draft_status(
    bot_token: str,
    chat_id: int,
    steps: List[str],
    delay_sec: float = 0.25,
) -> None:
    """Bot API 9.5 / 10.4 sendMessageDraft progress streamer."""
    if not bot_token:
        return
    draft_id = random.randint(1000, 9999999)
    async with aiohttp.ClientSession() as sess:
        for text in steps:
            await call_raw_bot_api(
                bot_token,
                "sendMessageDraft",
                {
                    "chat_id": chat_id,
                    "draft_id": draft_id,
                    "text": text,
                    "parse_mode": "HTML",
                    "can_stop": True,
                    "keep_on_stop": False,
                },
                http_session=sess,
            )
            await asyncio.sleep(delay_sec)


async def configure_bot_settings_10_5(bot_token: str) -> None:
    """Bot API 10.5 setMySettings bootstrap."""
    await call_raw_bot_api(
        bot_token,
        "setMySettings",
        {
            "can_join_groups": True,
            "can_read_all_group_messages": False,
        },
    )


async def set_message_reaction(
    bot_token: str,
    chat_id: int,
    message_id: int,
    custom_emoji_id: Optional[str] = None,
    fallback_emoji: str = "⚡",
    is_big: bool = False,
) -> Dict[str, Any]:
    """React to a user message with a Telegram Premium custom emoji (or fallback emoji)."""
    reaction_obj: Dict[str, Any]
    if custom_emoji_id:
        reaction_obj = {"type": "custom_emoji", "custom_emoji_id": custom_emoji_id}
    else:
        reaction_obj = {"type": "emoji", "emoji": fallback_emoji}
    res = await call_raw_bot_api(
        bot_token,
        "setMessageReaction",
        {
            "chat_id": chat_id,
            "message_id": message_id,
            "reaction": [reaction_obj],
            "is_big": is_big,
        },
    )
    if not res.get("ok") and custom_emoji_id:
        return await call_raw_bot_api(
            bot_token,
            "setMessageReaction",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reaction": [{"type": "emoji", "emoji": fallback_emoji}],
                "is_big": False,
            },
        )
    return res


async def create_stars_subscription_link(
    bot_token: str,
    title: str,
    description: str,
    payload: str,
    stars_amount: int,
    subscription_period: int = 2592000,
) -> Optional[str]:
    """Create a recurring 30-day Telegram Stars (XTR) subscription invoice link."""
    res = await call_raw_bot_api(
        bot_token,
        "createInvoiceLink",
        {
            "title": title,
            "description": description,
            "payload": payload,
            "currency": "XTR",
            "prices": [{"label": title, "amount": stars_amount}],
            "subscription_period": subscription_period,
        },
    )
    if res.get("ok"):
        return res.get("result")
    return None


async def set_user_emoji_status(
    bot_token: str,
    user_id: int,
    custom_emoji_id: str,
    expiration_date: Optional[int] = None,
) -> Dict[str, Any]:
    """Bot API 8.0+ setUserEmojiStatus: updates the user's Telegram Premium emoji status."""
    payload: Dict[str, Any] = {
        "user_id": user_id,
        "emoji_status_custom_emoji_id": custom_emoji_id,
    }
    if expiration_date:
        payload["emoji_status_expiration_date"] = expiration_date
    return await call_raw_bot_api(bot_token, "setUserEmojiStatus", payload)
