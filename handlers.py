"""All aiogram 3.x handlers: white-label @flarevo branding, rich Ad Manager, Admin Panel, Safety Shield, and Bot API 9.4-10.5 features."""

import asyncio
import html
import re
import time
from typing import List

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from bot_api_extensions import (
    create_stars_subscription_link,
    icon_button,
    premium_loader,
    set_message_reaction,
    set_user_emoji_status,
)
from config import PLANS, emoji_id, settings, tg_emoji
from database import Database
from worker import UserbotEngine, apply_human_variation

router = Router(name="flarevo_adbot_router")
HTML_TAG_RE = re.compile(r"<[^>]+>")


class BotStates(StatesGroup):
    waiting_phone = State()
    waiting_otp = State()
    waiting_2fa = State()
    waiting_ad_message = State()
    waiting_ad_title = State()
    waiting_ad_topic = State()
    waiting_auto_reply = State()
    waiting_aj_groups = State()
    waiting_aj_addlist = State()
    waiting_admin_user_id = State()
    waiting_admin_announce = State()


def is_admin(user_id: int) -> bool:
    return user_id in settings.admin_ids


def _user_display_name(u: dict) -> str:
    full = (u.get("full_name") or "").strip()
    uname = (u.get("username") or "").strip()
    if full:
        return full
    if uname:
        return f"@{uname}"
    return f"User {u.get('user_id')}"


async def sync_tg_user(db: Database, tg_user) -> dict:
    full = (getattr(tg_user, "full_name", "") or "").strip()
    if not full:
        fn = getattr(tg_user, "first_name", "") or ""
        ln = getattr(tg_user, "last_name", "") or ""
        full = f"{fn} {ln}".strip()
    uname = getattr(tg_user, "username", "") or ""
    return await db.ensure_user(tg_user.id, full_name=full, username=uname)


async def is_force_join_enabled(db: Database) -> bool:
    override = await db.get_setting("force_join_override", "")
    if override == "1":
        return bool(settings.required_chats)
    if override == "0":
        return False
    return settings.enforce_force_join and bool(settings.required_chats)


async def is_maintenance_blocked(db: Database, user_id: int) -> bool:
    if is_admin(user_id):
        return False
    return (await db.get_setting("maintenance_mode", "0")) == "1"


async def is_banned_blocked(db: Database, user_id: int) -> bool:
    if is_admin(user_id):
        return False
    u = await db.get_user(user_id)
    return bool(u.get("is_banned"))


async def check_force_join(bot: Bot, db: Database, user_id: int) -> bool:
    if is_admin(user_id) or not await is_force_join_enabled(db):
        return True
    for chat_ref, _, _ in settings.required_chats:
        try:
            member = await bot.get_chat_member(chat_ref, user_id)
            if member.status in ("left", "kicked"):
                return False
        except Exception:
            continue
    return True


def build_force_join_kb() -> InlineKeyboardMarkup:
    rows = [
        [icon_button(label, url=invite_url, custom_emoji_id=emoji_id("announce"))]
        for _, label, invite_url in settings.required_chats
    ]
    rows.append([icon_button("Check Membership", callback_data="menu_main", custom_emoji_id=emoji_id("star"), style="primary")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def build_dashboard_payload(db: Database, user_id: int, worker: UserbotEngine):
    user = await db.ensure_user(user_id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    accounts = await db.list_accounts(user_id)
    slots = await db.list_ad_slots(user_id)
    live_ads = sum(
        1 for s in slots if s.get("is_set") and s.get("is_enabled", 1) and s["slot_index"] <= plan.max_ads
    )

    running = worker.is_broadcast_running(user_id) or bool(user.get("broadcast_running"))
    status_icon = tg_emoji("active") if running else tg_emoji("stopped")
    status_word = "running" if running else "stopped"
    interval_min = max(1, int(user.get("cycle_interval", 300)) // 60)

    exp = int(user.get("plan_expires_at", 0) or 0)
    plan_extra = ""
    if plan.key != "mob" and exp > time.time():
        days_left = max(1, int((exp - time.time()) // 86400))
        plan_extra = f" ({days_left}d left)"
    elif is_admin(user_id):
        plan_extra = " (Owner)"

    jitter_lbl = "ON" if user.get("jitter_enabled", 1) else "OFF"
    sent_total = int(user.get("total_sent", 0) or 0)

    text = (
        f"<b>Powered by {html.escape(settings.brand_handle)}</b> {tg_emoji('rocket')}\n\n"
        f"{tg_emoji('phone')} <b>Hosted Accounts:</b> <i>{len(accounts)}/{plan.max_accounts}</i>\n"
        f"{tg_emoji('chat')} <b>Active Ads:</b> <i>{live_ads}/{plan.max_ads}</i>\n"
        f"{status_icon} <b>Broadcast Status:</b> <i>{status_word}</i>\n"
        f"{tg_emoji('clock')} <b>Interval:</b> <i>{interval_min} minutes</i>\n"
        f"{tg_emoji('crown')} <b>Current Plan:</b> <i>{plan.name}{plan_extra}</i>\n"
        f"{tg_emoji('shield')} <b>Safety Shield:</b> <i>Jitter {jitter_lbl} | Sent: {sent_total}</i>\n\n"
        f"<blockquote><b>Support &amp; Updates:</b> <i>{html.escape(settings.support_contact)}</i></blockquote>"
    )

    run_label = "Stop Ads" if running else "Run Ads"
    run_cb = "stop_broadcast" if running else "start_broadcast"
    run_icon = emoji_id("stopped") if running else emoji_id("rocket")

    rows = [
        [
            icon_button("Add Account", callback_data="host_account", custom_emoji_id=emoji_id("phone"), style="primary"),
            icon_button(f"Accounts ({len(accounts)})", callback_data="accounts_menu", custom_emoji_id=emoji_id("stats")),
        ],
        [
            icon_button("Manage Ads", callback_data="set_msg", custom_emoji_id=emoji_id("chat")),
            icon_button("Interval & Delays", callback_data="set_delay", custom_emoji_id=emoji_id("gear")),
        ],
        [
            icon_button(
                run_label,
                callback_data=run_cb,
                custom_emoji_id=run_icon,
                style="danger" if running else "success",
            )
        ],
        [
            icon_button("Auto Reply", callback_data="auto_reply", custom_emoji_id=emoji_id("bot")),
            icon_button("Auto Join", callback_data="auto_join", custom_emoji_id=emoji_id("sparkle")),
        ],
        [
            icon_button("Safety & Health", callback_data="safety_menu", custom_emoji_id=emoji_id("shield")),
            icon_button("Premium Plans", callback_data="go_premium", custom_emoji_id=emoji_id("crown")),
        ],
        [
            icon_button("About Bot", url=settings.about_url, custom_emoji_id=emoji_id("announce")),
            icon_button(f"{settings.brand_handle}", url=settings.powered_by_url, custom_emoji_id=emoji_id("heart")),
        ],
    ]
    if is_admin(user_id):
        rows.append([icon_button("Admin Panel", callback_data="admin_panel", custom_emoji_id=emoji_id("crown"), style="primary")])

    return text, InlineKeyboardMarkup(inline_keyboard=rows)


# ===== ENTRY & COMMANDS =====
@router.message(Command("start"))
async def cmd_start(message: Message, bot: Bot, db: Database, state: FSMContext) -> None:
    await state.clear()
    if not message.from_user:
        return

    await set_message_reaction(bot.token, message.chat.id, message.message_id, emoji_id("rocket"), "🚀")

    if await is_banned_blocked(db, message.from_user.id):
        await message.answer(
            f"{tg_emoji('warn')} <b>Access Suspended</b>\n\n"
            f"<i>Your account has been banned by an administrator. Contact {html.escape(settings.support_contact)} for assistance.</i>"
        )
        return

    if await is_maintenance_blocked(db, message.from_user.id):
        await message.answer(
            f"{tg_emoji('warn')} <b>Maintenance Mode Active</b>\n\n"
            f"<i>{html.escape(settings.bot_name)} is currently undergoing scheduled maintenance. Please check {html.escape(settings.brand_handle)} shortly.</i>"
        )
        return

    if not await check_force_join(bot, db, message.from_user.id):
        await message.answer(
            f"{tg_emoji('warn')} <b>Access denied</b> - <i>Join our official channels below to unlock {html.escape(settings.bot_name)}.</i>",
            reply_markup=build_force_join_kb(),
        )
        return

    await sync_tg_user(db, message.from_user)
    welcome_text = (
        f"<b>Welcome to {html.escape(settings.bot_name)}! New era of Telegram Automation.</b> {tg_emoji('rocket')}\n\n"
        "<blockquote expandable><i>Turn multiple alt accounts into smart, rate-limited ad-bots with multi-slot campaigns, "
        "forum topic targeting, spintax Human Behaviour, DM Auto-Reply, and automated Premium tier branding controls.</i></blockquote>\n\n"
        f"{tg_emoji('shield')} <b>Read our <a href=\"{settings.tos_url}\">Terms of Service</a> before continuing.</b>\n\n"
        f"<b><i>By continuing you agree to our <a href=\"{settings.tos_url}\">Terms of Service</a>. "
        f"Open your dashboard to launch with {html.escape(settings.brand_handle)}.</i></b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"), style="primary")]
        ]
    )
    await message.answer(welcome_text, reply_markup=kb, disable_web_page_preview=True)


async def _guard_user_command(message: Message, db: Database) -> bool:
    if not message.from_user:
        return False
    await sync_tg_user(db, message.from_user)
    if await is_banned_blocked(db, message.from_user.id):
        await message.answer(
            f"{tg_emoji('warn')} <b>Access Suspended</b>\n\n"
            f"<i>Your account has been banned by an administrator. Contact {html.escape(settings.support_contact)} for assistance.</i>"
        )
        return False
    if await is_maintenance_blocked(db, message.from_user.id):
        await message.answer(
            f"{tg_emoji('warn')} <b>Maintenance Mode Active</b>\n\n"
            f"<i>{html.escape(settings.bot_name)} is currently undergoing scheduled maintenance. Please check {html.escape(settings.brand_handle)} shortly.</i>"
        )
        return False
    return True


@router.message(Command("ads"))
async def cmd_ads(message: Message, db: Database) -> None:
    if not await _guard_user_command(message, db):
        return
    assert message.from_user is not None
    text, kb = await render_ad_slots_overview(db, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("safety"))
async def cmd_safety(message: Message, db: Database) -> None:
    if not await _guard_user_command(message, db):
        return
    assert message.from_user is not None
    text, kb = await _render_safety_menu(db, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("premium"))
async def cmd_premium(message: Message, db: Database) -> None:
    if not await _guard_user_command(message, db):
        return
    assert message.from_user is not None
    text, kb = await _render_premium_menu(db, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("accounts"))
async def cmd_accounts(message: Message, db: Database) -> None:
    if not await _guard_user_command(message, db):
        return
    assert message.from_user is not None
    text, kb = await _render_accounts_menu(db, message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.message(Command("admin"))
async def cmd_admin(message: Message, db: Database, worker: UserbotEngine, state: FSMContext) -> None:
    await state.clear()
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer(f"{tg_emoji('warn')} Admin access denied.")
        return
    text, kb = await _render_admin_panel(db, worker)
    await message.answer(text, reply_markup=kb)


@router.message(Command("grant"))
async def cmd_admin_grant(message: Message, db: Database, worker: UserbotEngine) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        await message.answer(f"{tg_emoji('warn')} Unauthorized admin command.")
        return

    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer(
            f"{tg_emoji('gear')} Usage: <code>/grant &lt;user_id&gt; &lt;mob|king|god|max&gt; [days]</code>"
        )
        return

    try:
        target_uid = int(parts[1])
        plan_key = parts[2].lower()
        days = int(parts[3]) if len(parts) >= 4 else 30
    except ValueError:
        await message.answer(f"{tg_emoji('warn')} Invalid numeric arguments.")
        return

    if plan_key not in PLANS:
        await message.answer(f"{tg_emoji('warn')} Invalid plan. Choose: mob, king, god, max.")
        return

    await db.ensure_user(target_uid)
    await db.set_user_plan(target_uid, plan_key, duration_days=days)
    updated_profiles = await worker.sync_user_branding(target_uid)
    await message.answer(
        f"{tg_emoji('crown')} Granted <b>{PLANS[plan_key].name}</b> ({days}d) to <code>{target_uid}</code>.\n"
        f"{tg_emoji('sparkle')} Auto-synced branding on <b>{updated_profiles}</b> hosted account(s)."
    )


@router.message(Command("status_emoji"))
async def cmd_status_emoji(message: Message, bot: Bot, db: Database) -> None:
    if not message.from_user:
        return
    cid = emoji_id("rocket") or "6041705726206808304"
    res = await set_user_emoji_status(bot.token, message.from_user.id, cid)
    if res.get("ok"):
        await db.update_user(message.from_user.id, emoji_status_id=cid)
        await message.answer(f"{tg_emoji('rocket')} Premium Emoji Status updated on your Telegram profile!")
    else:
        await message.answer(
            f"{tg_emoji('info')} Grant Emoji Status permission in Telegram settings first to apply {tg_emoji('rocket')} automatically."
        )


@router.callback_query(F.data == "menu_main")
async def cb_menu_main(
    callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine, state: FSMContext
) -> None:
    await state.clear()
    await worker.cancel_pending_login(callback.from_user.id)
    await sync_tg_user(db, callback.from_user)
    if await is_banned_blocked(db, callback.from_user.id):
        await callback.answer("Your account is banned from using this bot.", show_alert=True)
        return
    if await is_maintenance_blocked(db, callback.from_user.id):
        await callback.answer("Maintenance mode is active. Please try again later.", show_alert=True)
        return
    if not await check_force_join(bot, db, callback.from_user.id):
        await callback.answer("Please join all required channels first!", show_alert=True)
        return

    text, kb = await build_dashboard_payload(db, callback.from_user.id, worker)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


# ===== ADMIN PANEL (SUBSCRIPTIONS, USERS, ANNOUNCEMENTS, SAFETY) =====
async def _render_admin_panel(db: Database, worker: UserbotEngine):
    s = await db.get_admin_summary()
    maint = (await db.get_setting("maintenance_mode", "0")) == "1"
    fj_on = await is_force_join_enabled(db)
    live_tasks = len([t for t in worker.broadcast_tasks.values() if not t.done()])
    pc = s.get("plan_counts", {})

    text = (
        f"{tg_emoji('crown')} <b>Admin Control Panel — {html.escape(settings.brand_handle)}</b>\n\n"
        f"{tg_emoji('stats')} <b>Total Users:</b> <i>{s.get('total_users', 0)} (Paid: {s.get('paid_users', 0)} | Banned: {s.get('banned_users', 0)})</i>\n"
        f"{tg_emoji('crown')} <b>Tiers:</b> <i>Mob:{pc.get('mob',0)} | King:{pc.get('king',0)} | God:{pc.get('god',0)} | Max:{pc.get('max',0)}</i>\n"
        f"{tg_emoji('phone')} <b>Hosted Accounts:</b> <i>{s.get('total_accounts', 0)} total | {s.get('healthy_accounts', 0)} healthy | {s.get('flood_accounts', 0)} flood/cooldown</i>\n"
        f"{tg_emoji('rocket')} <b>Live Broadcasts:</b> <i>{live_tasks} active tasks</i>\n"
        f"{tg_emoji('announce')} <b>Traffic:</b> <i>{s.get('total_sent', 0)} sent | {s.get('total_errors', 0)} skipped</i>\n"
        f"{tg_emoji('gear')} <b>System Toggles:</b> <i>Maintenance: {'ON' if maint else 'OFF'} | Force-Join: {'ON' if fj_on else 'OFF'}</i>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Users & Subscriptions", callback_data="admin_users_0", custom_emoji_id=emoji_id("crown"), style="primary"),
                icon_button("Find User ID", callback_data="admin_find_user", custom_emoji_id=emoji_id("stats")),
            ],
            [
                icon_button("Broadcast Alert", callback_data="admin_announce", custom_emoji_id=emoji_id("announce")),
                icon_button("Global Safety Logs", callback_data="admin_logs", custom_emoji_id=emoji_id("shield")),
            ],
            [
                icon_button(
                    f"Maintenance: {'ON' if maint else 'OFF'}",
                    callback_data="admin_toggle_maint",
                    custom_emoji_id=emoji_id("warn"),
                    style="danger" if maint else None,
                ),
                icon_button(
                    f"Force-Join: {'ON' if fj_on else 'OFF'}",
                    callback_data="admin_toggle_fj",
                    custom_emoji_id=emoji_id("lock"),
                ),
            ],
            [
                icon_button("Stop All Broadcasts", callback_data="admin_stop_all", custom_emoji_id=emoji_id("stopped"), style="danger"),
                icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("gear")),
            ],
        ]
    )
    return text, kb


async def _render_admin_users(db: Database, page: int = 0):
    limit = 6
    offset = max(0, page) * limit
    users = await db.list_users_paginated(offset=offset, limit=limit + 1)
    has_next = len(users) > limit
    page_users = users[:limit]

    lines = [
        f"{tg_emoji('crown')} <b>Users &amp; Subscriptions (Page {page + 1})</b>\n",
        "<i>Tap any user's name below to view Full Name, Username, User ID &amp; manage Plan/Ban:</i>\n",
    ]
    rows: List[List] = []

    for u in page_users:
        uid = u["user_id"]
        dname = _user_display_name(u)
        uname_str = f" (@{u['username']})" if u.get("username") else ""
        plan_k = u.get("plan", "mob")
        is_banned = bool(u.get("is_banned"))
        exp = int(u.get("plan_expires_at", 0) or 0)
        exp_txt = "Lifetime" if exp == 0 else f"{max(0, int((exp - time.time()) // 86400))}d"
        ban_tag = " [BANNED]" if is_banned else ""
        lines.append(
            f"{tg_emoji('warn' if is_banned else ('crown' if plan_k != 'mob' else 'phone'))} "
            f"<b>{html.escape(dname)}</b>{html.escape(uname_str)} — "
            f"<b>{plan_k.upper()}</b> ({exp_txt}){ban_tag} | Sent:{u.get('total_sent',0)}"
        )
        btn_label = f"{dname[:22]}{' [BANNED]' if is_banned else f' • {plan_k.upper()}'}"
        rows.append(
            [
                icon_button(
                    btn_label,
                    callback_data=f"admin_user_{uid}",
                    custom_emoji_id=emoji_id("warn" if is_banned else ("crown" if plan_k != "mob" else "phone")),
                    style="danger" if is_banned else None,
                )
            ]
        )

    nav_row: List = []
    if page > 0:
        nav_row.append(icon_button("Prev", callback_data=f"admin_users_{page - 1}"))
    if has_next:
        nav_row.append(icon_button("Next", callback_data=f"admin_users_{page + 1}"))
    if nav_row:
        rows.append(nav_row)

    rows.append(
        [
            icon_button("Lookup User ID", callback_data="admin_find_user", custom_emoji_id=emoji_id("stats")),
            icon_button("Admin Home", callback_data="admin_panel", custom_emoji_id=emoji_id("gear")),
        ]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_admin_user_detail(db: Database, target_uid: int):
    user = await db.ensure_user(target_uid)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    accounts = await db.list_accounts(target_uid)
    slots = [s for s in await db.list_ad_slots(target_uid) if s.get("is_set")]

    full_name = (user.get("full_name") or "").strip() or "Not recorded yet"
    username = f"@{user['username']}" if user.get("username") else "Not set"
    banned = bool(user.get("is_banned"))
    status_icon = tg_emoji("warn") if banned else tg_emoji("active")
    status_text = "BANNED" if banned else "Active"

    exp = int(user.get("plan_expires_at", 0) or 0)
    exp_str = "No expiry (Free/Owner)" if exp == 0 else f"{max(0, int((exp - time.time()) // 86400))} days remaining"

    text = (
        f"{tg_emoji('crown')} <b>User &amp; Subscription Inspector</b>\n\n"
        f"{tg_emoji('bot')} <b>Full Name:</b> <i>{html.escape(full_name)}</i>\n"
        f"{tg_emoji('chat')} <b>Username:</b> <i>{html.escape(username)}</i>\n"
        f"{tg_emoji('stats')} <b>User ID:</b> <code>{target_uid}</code>\n"
        f"{status_icon} <b>Account Status:</b> <i>{status_text}</i>\n\n"
        f"{tg_emoji('star')} <b>Current Plan:</b> <i>{plan.name}</i>\n"
        f"{tg_emoji('clock')} <b>Plan Expiry:</b> <i>{exp_str}</i>\n"
        f"{tg_emoji('phone')} <b>Hosted Accounts:</b> <i>{len(accounts)}/{plan.max_accounts}</i> | <b>Ads:</b> <i>{len(slots)}/{plan.max_ads}</i>\n"
        f"{tg_emoji('rocket')} <b>Broadcast Running:</b> <i>{'YES' if user.get('broadcast_running') else 'NO'} | Sent: {user.get('total_sent', 0)}</i>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Add Plan", callback_data=f"admin_addplan_{target_uid}", custom_emoji_id=emoji_id("crown"), style="primary"),
                icon_button("Remove Plan", callback_data=f"admin_rmplan_{target_uid}", custom_emoji_id=emoji_id("warn")),
            ],
            [
                icon_button(
                    "Unban User" if banned else "Ban User",
                    callback_data=f"admin_ban_{target_uid}",
                    custom_emoji_id=emoji_id("shield" if banned else "warn"),
                    style="success" if banned else "danger",
                ),
                icon_button("Force Stop Ads", callback_data=f"admin_stopuser_{target_uid}", custom_emoji_id=emoji_id("stopped")),
            ],
            [
                icon_button("Sync Branding", callback_data=f"admin_syncbrand_{target_uid}", custom_emoji_id=emoji_id("sparkle")),
                icon_button("Back to Users", callback_data="admin_users_0", custom_emoji_id=emoji_id("stats")),
            ],
            [icon_button("Admin Home", callback_data="admin_panel", custom_emoji_id=emoji_id("gear"))],
        ]
    )
    return text, kb


async def _render_admin_add_plan(db: Database, target_uid: int):
    user = await db.ensure_user(target_uid)
    dname = _user_display_name(user)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    text = (
        f"{tg_emoji('crown')} <b>Add / Upgrade Plan</b>\n\n"
        f"{tg_emoji('bot')} <b>User:</b> <i>{html.escape(dname)}</i> (<code>{target_uid}</code>)\n"
        f"{tg_emoji('star')} <b>Current Plan:</b> <i>{plan.name}</i>\n\n"
        "<i>Choose a plan duration below to activate immediately and sync account branding:</i>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Ultra (King) 30d", callback_data=f"admin_setplan_{target_uid}_king_30", custom_emoji_id=emoji_id("star")),
                icon_button("Ultra (King) 90d", callback_data=f"admin_setplan_{target_uid}_king_90", custom_emoji_id=emoji_id("star")),
            ],
            [
                icon_button("Pro (God) 30d", callback_data=f"admin_setplan_{target_uid}_god_30", custom_emoji_id=emoji_id("crown")),
                icon_button("Pro (God) 90d", callback_data=f"admin_setplan_{target_uid}_god_90", custom_emoji_id=emoji_id("crown")),
            ],
            [
                icon_button("Max 30d", callback_data=f"admin_setplan_{target_uid}_max_30", custom_emoji_id=emoji_id("rocket"), style="primary"),
                icon_button("Max 90d", callback_data=f"admin_setplan_{target_uid}_max_90", custom_emoji_id=emoji_id("rocket"), style="primary"),
            ],
            [
                icon_button("Extend +30 Days", callback_data=f"admin_extend_{target_uid}_30", custom_emoji_id=emoji_id("sparkle"), style="success"),
                icon_button("Back to User", callback_data=f"admin_user_{target_uid}", custom_emoji_id=emoji_id("gear")),
            ],
        ]
    )
    return text, kb


@router.callback_query(F.data == "admin_panel")
async def cb_admin_panel(callback: CallbackQuery, db: Database, worker: UserbotEngine, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    await state.clear()
    text, kb = await _render_admin_panel(db, worker)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_users_"))
async def cb_admin_users(callback: CallbackQuery, db: Database) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    page = int(callback.data.split("_")[-1])
    text, kb = await _render_admin_users(db, page)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "admin_find_user")
async def cb_admin_find_user(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    await state.set_state(BotStates.waiting_admin_user_id)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{tg_emoji('stats')} Send the numeric Telegram <b>User ID</b> to manage their subscription:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Back", callback_data="admin_panel")]]
            ),
        )


@router.message(BotStates.waiting_admin_user_id)
async def msg_admin_lookup_user(message: Message, db: Database, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.lstrip("-").isdigit():
        await message.answer(f"{tg_emoji('warn')} Please send a valid numeric Telegram User ID.")
        return
    await state.clear()
    text, kb = await _render_admin_user_detail(db, int(raw))
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_user_"))
async def cb_admin_user_detail(callback: CallbackQuery, db: Database) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    target_uid = int(callback.data.split("_")[-1])
    text, kb = await _render_admin_user_detail(db, target_uid)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_addplan_"))
async def cb_admin_add_plan_menu(callback: CallbackQuery, db: Database) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    target_uid = int(callback.data.split("_")[-1])
    text, kb = await _render_admin_add_plan(db, target_uid)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_rmplan_"))
async def cb_admin_rm_plan(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    target_uid = int(callback.data.split("_")[-1])
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Removing User Plan...",
        ["Resetting subscription to Free tier...", "Syncing hosted account branding..."],
    ):
        await db.ensure_user(target_uid)
        await db.set_user_plan(target_uid, "mob", duration_days=0)
        updated = await worker.sync_user_branding(target_uid)
    text, kb = await _render_admin_user_detail(db, target_uid)
    if callback.message:
        await callback.message.edit_text(
            f"{text}\n\n{tg_emoji('warn')} <i>Plan removed (reset to Free tier). Synced {updated} account(s).</i>",
            reply_markup=kb,
        )


@router.callback_query(F.data.startswith("admin_ban_"))
async def cb_admin_ban_toggle(callback: CallbackQuery, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    target_uid = int(callback.data.split("_")[-1])
    if is_admin(target_uid):
        await callback.answer("Cannot ban a configured bot owner.", show_alert=True)
        return
    user = await db.ensure_user(target_uid)
    new_banned = not bool(user.get("is_banned"))
    if new_banned:
        await worker.stop_broadcast(target_uid)
    await db.set_user_banned(target_uid, new_banned)
    await callback.answer(
        f"User {target_uid} BANNED and broadcasts stopped." if new_banned else f"User {target_uid} UNBANNED.",
        show_alert=True,
    )
    text, kb = await _render_admin_user_detail(db, target_uid)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_setplan_"))
async def cb_admin_set_plan(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    parts = callback.data.split("_")
    target_uid = int(parts[2])
    plan_key = parts[3]
    days = int(parts[4])
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Updating Subscription...",
        [
            f"Applying {PLANS[plan_key].name} ({days}d)...",
            "Syncing automated bio &amp; name branding...",
        ],
    ):
        await db.ensure_user(target_uid)
        await db.set_user_plan(target_uid, plan_key, duration_days=days)
        await worker.sync_user_branding(target_uid)
    text, kb = await _render_admin_user_detail(db, target_uid)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_extend_"))
async def cb_admin_extend_plan(callback: CallbackQuery, db: Database) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    parts = callback.data.split("_")
    target_uid = int(parts[2])
    days = int(parts[3])
    await db.extend_user_plan(target_uid, extra_days=days)
    await callback.answer(f"Extended subscription by +{days} days!", show_alert=True)
    text, kb = await _render_admin_user_detail(db, target_uid)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_stopuser_"))
async def cb_admin_stop_user(callback: CallbackQuery, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    target_uid = int(callback.data.split("_")[-1])
    await worker.stop_broadcast(target_uid)
    await callback.answer(f"Broadcast stopped for user {target_uid}.", show_alert=True)
    text, kb = await _render_admin_user_detail(db, target_uid)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin_syncbrand_"))
async def cb_admin_sync_brand(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    target_uid = int(callback.data.split("_")[-1])
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Syncing Account Branding...",
        ["Connecting hosted Telegram accounts...", "Applying plan bio &amp; name rules..."],
    ):
        await worker.sync_user_branding(target_uid)
    text, kb = await _render_admin_user_detail(db, target_uid)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "admin_toggle_maint")
async def cb_admin_toggle_maint(callback: CallbackQuery, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    cur = await db.get_setting("maintenance_mode", "0")
    nxt = "0" if cur == "1" else "1"
    await db.set_setting("maintenance_mode", nxt)
    await callback.answer(f"Maintenance mode {'ENABLED' if nxt == '1' else 'DISABLED'}.", show_alert=True)
    text, kb = await _render_admin_panel(db, worker)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "admin_toggle_fj")
async def cb_admin_toggle_fj(callback: CallbackQuery, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    if not settings.required_chats:
        await callback.answer("Set FORCE_JOIN_CHATS in .env first!", show_alert=True)
        return
    cur = await is_force_join_enabled(db)
    await db.set_setting("force_join_override", "0" if cur else "1")
    await callback.answer(f"Force-Join {'DISABLED' if cur else 'ENABLED'}.", show_alert=True)
    text, kb = await _render_admin_panel(db, worker)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "admin_stop_all")
async def cb_admin_stop_all(callback: CallbackQuery, db: Database, worker: UserbotEngine) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    stopped = await worker.stop_all_broadcasts()
    await callback.answer(f"Stopped {stopped} running broadcast task(s).", show_alert=True)
    text, kb = await _render_admin_panel(db, worker)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "admin_logs")
async def cb_admin_logs(callback: CallbackQuery, db: Database) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    logs = await db.list_global_logs(limit=12)
    lines = [f"{tg_emoji('shield')} <b>Global Safety &amp; Flood Events</b>\n"]
    if not logs:
        lines.append("<i>No safety warnings or FloodWaits logged.</i>")
    else:
        for lg in logs:
            lines.append(
                f"• U<code>{lg['user_id']}</code> | A#{lg['account_id']} | <b>{html.escape(lg['status'])}</b>: <i>{html.escape(lg.get('detail') or '')}</i>"
            )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Admin Home", callback_data="admin_panel", custom_emoji_id=emoji_id("gear"))]]
            ),
        )


@router.callback_query(F.data == "admin_announce")
async def cb_admin_announce(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_admin(callback.from_user.id):
        await callback.answer("Admin access required.", show_alert=True)
        return
    await state.set_state(BotStates.waiting_admin_announce)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{tg_emoji('announce')} Send the announcement message (HTML &amp; Premium Emojis supported) to broadcast to all bot users:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Cancel", callback_data="admin_panel")]]
            ),
        )


@router.message(BotStates.waiting_admin_announce)
async def msg_admin_send_announce(message: Message, bot: Bot, db: Database, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    body = message.html_text or message.text or ""
    await state.clear()
    if not body:
        return
    async with premium_loader(
        bot,
        message.chat.id,
        "Broadcasting Announcement...",
        ["Loading registered users...", "Sending formatted announcement safely..."],
    ) as loader:
        user_ids = await db.list_all_user_ids()
        sent, failed = 0, 0
        for uid in user_ids:
            try:
                await bot.send_message(uid, body, disable_web_page_preview=True)
                sent += 1
                await asyncio.sleep(0.05)
            except Exception:
                failed += 1
        await loader.finish(
            f"{tg_emoji('sparkle')} Announcement delivered to <b>{sent}</b> user(s) ({failed} skipped).",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Admin Panel", callback_data="admin_panel", custom_emoji_id=emoji_id("crown"))]]
            ),
        )


# ===== HOST & MANAGE ACCOUNTS =====
async def _render_accounts_menu(db: Database, user_id: int):
    user = await db.ensure_user(user_id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    accounts = await db.list_accounts(user_id)

    lines = [
        f"{tg_emoji('phone')} <b>Hosted Accounts ({len(accounts)}/{plan.max_accounts})</b>\n",
        f"<i>Plan branding rule:</i> {'Clean bio & name (Max)' if plan.remove_name_label else ('Clean bio (Pro)' if plan.remove_bio_label else 'Bot branding label active')}\n",
    ]
    rows: List[List] = []

    if not accounts:
        lines.append(f"{tg_emoji('warn')} <i>No accounts hosted yet. Tap Add Account below.</i>")
    else:
        for acc in accounts:
            st_emoji = tg_emoji("active") if acc.get("is_active") and acc.get("health_status") == "active" else tg_emoji("warn")
            uname = acc.get("username") or acc["phone"]
            warm = "Warmup" if acc.get("warmup_mode") else "Full"
            lines.append(
                f"{st_emoji} <code>{html.escape(acc['phone'])}</code> ({html.escape(uname)}) — "
                f"<i>{acc.get('health_status', 'active')} | {acc.get('sent_this_hour', 0)}/hr | {warm}</i>"
            )
            rows.append(
                [
                    icon_button(
                        f"{uname} ({acc.get('health_status', 'active')})",
                        callback_data=f"acc_view_{acc['id']}",
                        custom_emoji_id=emoji_id("phone"),
                    )
                ]
            )

    rows.append(
        [
            icon_button("Add Account", callback_data="host_account", custom_emoji_id=emoji_id("sparkle"), style="primary"),
            icon_button("Sync Branding", callback_data="sync_all_branding", custom_emoji_id=emoji_id("crown")),
        ]
    )
    rows.append([icon_button("Back", callback_data="menu_main", custom_emoji_id=emoji_id("gear"))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "accounts_menu")
async def cb_accounts_menu(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    await state.clear()
    text, kb = await _render_accounts_menu(db, callback.from_user.id)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("acc_view_"))
async def cb_acc_view(callback: CallbackQuery, db: Database) -> None:
    acc_id = int(callback.data.split("_")[-1])
    acc = await db.get_account(callback.from_user.id, acc_id)
    if not acc:
        await callback.answer("Account not found.", show_alert=True)
        return

    active_txt = "Enabled" if acc.get("is_active") else "Paused"
    warm_txt = "ON (extra safe delays)" if acc.get("warmup_mode") else "OFF (standard)"
    brand_txt = "Cleaned" if acc.get("branding_cleaned") else "Standard"
    err_line = f"\n{tg_emoji('warn')} <b>Last alert:</b> <i>{html.escape(acc.get('last_error') or 'None')}</i>"

    text = (
        f"{tg_emoji('phone')} <b>Account Inspector</b>\n\n"
        f"<b>Phone:</b> <code>{html.escape(acc['phone'])}</code>\n"
        f"<b>Username:</b> <i>{html.escape(acc.get('username') or 'N/A')}</i>\n"
        f"<b>State:</b> <i>{active_txt} ({acc.get('health_status', 'active')})</i>\n"
        f"<b>Warmup Shield:</b> <i>{warm_txt}</i>\n"
        f"<b>Sent (hr / day):</b> <i>{acc.get('sent_this_hour', 0)} / {acc.get('sent_today', 0)}</i>\n"
        f"<b>Branding Status:</b> <i>{brand_txt}</i>"
        f"{err_line}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button(
                    "Pause" if acc.get("is_active") else "Enable",
                    callback_data=f"acc_toggle_{acc_id}",
                    custom_emoji_id=emoji_id("gear"),
                ),
                icon_button(
                    "Warmup: ON" if acc.get("warmup_mode") else "Warmup: OFF",
                    callback_data=f"acc_warmup_{acc_id}",
                    custom_emoji_id=emoji_id("shield"),
                ),
            ],
            [
                icon_button("Check Health", callback_data=f"acc_sync_{acc_id}", custom_emoji_id=emoji_id("sparkle"), style="primary"),
                icon_button("Remove Account", callback_data=f"acc_delete_{acc_id}", custom_emoji_id=emoji_id("warn"), style="danger"),
            ],
            [icon_button("Back to Accounts", callback_data="accounts_menu")],
        ]
    )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("acc_toggle_"))
async def cb_acc_toggle(callback: CallbackQuery, db: Database) -> None:
    acc_id = int(callback.data.split("_")[-1])
    acc = await db.get_account(callback.from_user.id, acc_id)
    if acc:
        new_val = 0 if acc.get("is_active") else 1
        await db.update_account(acc_id, is_active=new_val)
        await callback.answer("Account enabled!" if new_val else "Account paused.", show_alert=True)
    await cb_acc_view(callback, db)


@router.callback_query(F.data.startswith("acc_warmup_"))
async def cb_acc_warmup(callback: CallbackQuery, db: Database) -> None:
    acc_id = int(callback.data.split("_")[-1])
    acc = await db.get_account(callback.from_user.id, acc_id)
    if acc:
        new_val = 0 if acc.get("warmup_mode") else 1
        await db.update_account(acc_id, warmup_mode=new_val)
        await callback.answer("Warmup mode enabled!" if new_val else "Warmup mode disabled.", show_alert=True)
    await cb_acc_view(callback, db)


@router.callback_query(F.data.startswith("acc_sync_"))
async def cb_acc_sync(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine) -> None:
    acc_id = int(callback.data.split("_")[-1])
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Checking Account Health...",
        ["Connecting via MTProto...", "Verifying authorization &amp; cooldowns..."],
    ) as loader:
        _, msg = await worker.sync_account_health(callback.from_user.id, acc_id)
        await loader.finish(
            f"{tg_emoji('sparkle')} <b>Health Check:</b> <i>{html.escape(msg)}</i>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Back to Account", callback_data=f"acc_view_{acc_id}", custom_emoji_id=emoji_id("phone"))]]
            ),
        )


@router.callback_query(F.data.startswith("acc_delete_"))
async def cb_acc_delete(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    acc_id = int(callback.data.split("_")[-1])
    await db.remove_account(callback.from_user.id, acc_id)
    await callback.answer("Hosted account removed.", show_alert=True)
    await cb_accounts_menu(callback, db, state)


@router.callback_query(F.data == "sync_all_branding")
async def cb_sync_all_branding(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine, state: FSMContext) -> None:
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Syncing Account Branding...",
        ["Reading plan tier permissions...", "Updating hosted profile metadata..."],
    ) as loader:
        count = await worker.sync_user_branding(callback.from_user.id)
        await loader.finish(
            f"{tg_emoji('crown')} Synced plan branding on <b>{count}</b> account(s).",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Back to Accounts", callback_data="accounts_menu", custom_emoji_id=emoji_id("phone"))]]
            ),
        )


@router.callback_query(F.data == "host_account")
async def cb_host_account(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    user = await sync_tg_user(db, callback.from_user)
    if await is_banned_blocked(db, callback.from_user.id):
        await callback.answer("Your account is banned.", show_alert=True)
        return
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    accounts = await db.list_accounts(callback.from_user.id)
    if len(accounts) >= plan.max_accounts:
        await callback.answer(
            f"Account limit reached ({len(accounts)}/{plan.max_accounts}). Upgrade plan for more slots!",
            show_alert=True,
        )
        return

    await state.set_state(BotStates.waiting_phone)
    await callback.answer()
    text = (
        f"<blockquote><b>HOST NEW ACCOUNT</b> {tg_emoji('phone')}</blockquote>\n"
        f"{tg_emoji('lock')} Secure Account Hosting\n\n"
        "Enter your phone number with country code:\n"
        "Example: <code>+1234567890</code>\n\n"
        f"<blockquote>{tg_emoji('shield')} Your session is <code>Fernet encrypted</code> &amp; protected with Warmup Shield</blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[icon_button("Back", callback_data="menu_main", custom_emoji_id=emoji_id("gear"))]]
    )
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.message(BotStates.waiting_phone)
async def msg_receive_phone(
    message: Message, bot: Bot, worker: UserbotEngine, state: FSMContext
) -> None:
    phone = (message.text or "").strip()
    if not phone.startswith("+") or len(phone) < 8:
        await message.answer(
            f"{tg_emoji('warn')} Invalid format. Send phone with country code, e.g. <code>+919193558616</code>."
        )
        return

    async with premium_loader(
        bot,
        message.chat.id,
        "Requesting Telegram OTP...",
        [
            "Connecting to Telegram MTProto servers...",
            f"Securing encrypted handshake for <code>{html.escape(phone)}</code>...",
            "Dispatching verification code to Telegram app...",
        ],
    ) as loader:
        try:
            await worker.start_account_login(message.from_user.id, phone)
            await state.set_state(BotStates.waiting_otp)
            await loader.finish(
                f"{tg_emoji('chat')} <b>OTP Sent!</b>\n\n"
                f"Enter the verification code sent to <code>{html.escape(phone)}</code> (e.g. <code>1 2 3 4 5</code>):",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Cancel", callback_data="menu_main", custom_emoji_id=emoji_id("warn"))]]
                ),
            )
        except Exception as exc:
            await state.clear()
            await loader.finish(
                f"{tg_emoji('warn')} Failed to request OTP: <code>{html.escape(str(exc))}</code>",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"))]]
                ),
            )


@router.message(BotStates.waiting_otp)
async def msg_receive_otp(
    message: Message, bot: Bot, worker: UserbotEngine, state: FSMContext
) -> None:
    code = (message.text or "").strip().replace(" ", "")
    async with premium_loader(
        bot,
        message.chat.id,
        "Verifying OTP Code...",
        [
            "Validating Telegram login code...",
            "Generating encrypted StringSession...",
            "Syncing profile &amp; safety shield...",
        ],
    ) as loader:
        ok, info = await worker.complete_account_login(message.from_user.id, code=code)
        if info == "NEED_2FA":
            await state.set_state(BotStates.waiting_2fa)
            await loader.finish(
                f"{tg_emoji('lock')} <b>Two-Step Verification Enabled</b>\n\n"
                "Send your 2FA Cloud Password to complete account hosting:",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Cancel", callback_data="menu_main", custom_emoji_id=emoji_id("warn"))]]
                ),
            )
            return

        await state.clear()
        icon = tg_emoji("sparkle") if ok else tg_emoji("warn")
        await loader.finish(
            f"{icon} {html.escape(info)}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"), style="primary")]]
            ),
        )


@router.message(BotStates.waiting_2fa)
async def msg_receive_2fa(
    message: Message, bot: Bot, worker: UserbotEngine, state: FSMContext
) -> None:
    pwd = (message.text or "").strip()
    async with premium_loader(
        bot,
        message.chat.id,
        "Unlocking 2FA Session...",
        [
            "Verifying Telegram Cloud Password...",
            "Encrypting StringSession with Fernet...",
            "Preparing hosted account...",
        ],
    ) as loader:
        ok, info = await worker.complete_account_login(message.from_user.id, password=pwd)
        await state.clear()
        icon = tg_emoji("sparkle") if ok else tg_emoji("warn")
        await loader.finish(
            f"{icon} {html.escape(info)}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"), style="primary")]]
            ),
        )


# ===== RICH AD CAMPAIGN MANAGER =====
def _plain_snippet(raw_html: str, max_len: int = 75) -> str:
    stripped = HTML_TAG_RE.sub("", raw_html or "").strip().replace("\n", " ")
    if not stripped:
        return "Not configured"
    return (stripped[: max_len - 1] + "...") if len(stripped) > max_len else stripped


async def render_ad_slots_overview(db: Database, user_id: int):
    user = await db.ensure_user(user_id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    existing = {s["slot_index"]: s for s in await db.list_ad_slots(user_id)}

    lines = [
        f"{tg_emoji('chat')} <b>Ad Campaign Manager ({plan.name})</b>\n",
        f"<i>Slots available: {plan.max_ads} | Tap any slot to preview, pause, rename, clone, or test-send:</i>\n",
    ]
    rows: List[List] = []
    cur_row: List = []

    for idx in range(1, plan.max_ads + 1):
        s = existing.get(idx, {"mode": "send", "is_set": 0, "is_enabled": 1, "topic": "General", "title": "", "sent_count": 0})
        is_set = bool(s.get("is_set"))
        is_enabled = bool(s.get("is_enabled", 1))
        state_lbl = "Live" if (is_set and is_enabled) else ("Paused" if is_set else "Empty")
        status_em = tg_emoji("active") if (is_set and is_enabled) else (tg_emoji("gear") if is_set else tg_emoji("stopped"))
        label = (s.get("title") or "").strip() or f"Slot {idx}"
        mode_word = "Fwd" if s.get("mode") == "forward" else "Send"
        sent_n = int(s.get("sent_count", 0) or 0)

        lines.append(
            f"{status_em} <b>{idx}. {html.escape(label)}:</b> <i>{state_lbl} | {mode_word} | {html.escape(s.get('topic', 'General'))} | {sent_n} sent</i>"
        )
        cur_row.append(
            icon_button(
                f"{idx}. {label[:12]} ({state_lbl})",
                callback_data=f"ad_open_{idx}",
                custom_emoji_id=emoji_id("active" if (is_set and is_enabled) else "chat"),
                style="success" if (is_set and is_enabled) else None,
            )
        )
        if len(cur_row) == 2:
            rows.append(cur_row)
            cur_row = []

    if cur_row:
        rows.append(cur_row)

    rows.append(
        [
            icon_button("Enable All", callback_data="ad_enable_all", custom_emoji_id=emoji_id("sparkle")),
            icon_button("Pause All", callback_data="ad_pause_all", custom_emoji_id=emoji_id("warn")),
        ]
    )
    rows.append([icon_button("Back to Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("gear"))])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def render_ad_slot(db: Database, user_id: int, slot_idx: int):
    slot = await db.get_ad_slot(user_id, slot_idx)
    title = (slot.get("title") or "").strip() or f"Ad Slot #{slot_idx}"
    mode_icon = tg_emoji("announce") if slot["mode"] == "forward" else tg_emoji("chat")
    mode_label = "Forward" if slot["mode"] == "forward" else "Send"
    is_set = bool(slot.get("is_set"))
    is_enabled = bool(slot.get("is_enabled", 1))
    status_icon = tg_emoji("active") if (is_set and is_enabled) else tg_emoji("stopped")
    status_label = "Live" if (is_set and is_enabled) else ("Paused" if is_set else "Empty")
    hb_label = "Active" if slot.get("human_behaviour", 1) else "Inactive"
    delay_val = int(slot.get("slot_delay", 0) or 0)
    delay_lbl = f"{delay_val}s override" if delay_val > 0 else "Global default"
    snippet = _plain_snippet(slot.get("message_text", ""))

    text = (
        f"<b>{html.escape(title)} (Slot #{slot_idx})</b> {tg_emoji('chat')}\n\n"
        f"{status_icon} <b>Status:</b> <i>{status_label} (Sent: {slot.get('sent_count', 0)})</i>\n"
        f"{mode_icon} <b>Delivery Mode:</b> <i>{mode_label}</i>\n"
        f"{tg_emoji('topic')} <b>Forum Topic:</b> <i>{html.escape(slot.get('topic', 'General'))}</i>\n"
        f"{tg_emoji('clock')} <b>Slot Delay:</b> <i>{delay_lbl}</i>\n"
        f"{tg_emoji('shield')} <b>Human Behaviour:</b> <i>{hb_label}</i>\n\n"
        f"<blockquote><b>Copy Preview:</b>\n<i>{html.escape(snippet)}</i></blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Edit Ad Copy", callback_data=f"ad_setmsg_{slot_idx}", custom_emoji_id=emoji_id("chat"), style="primary"),
                icon_button("Rename Ad", callback_data=f"ad_rename_{slot_idx}", custom_emoji_id=emoji_id("sparkle")),
            ],
            [
                icon_button(
                    "Pause Ad" if is_enabled else "Enable Ad",
                    callback_data=f"ad_pause_{slot_idx}",
                    custom_emoji_id=emoji_id("warn" if is_enabled else "active"),
                ),
                icon_button("Update Topic", callback_data=f"ad_topic_{slot_idx}", custom_emoji_id=emoji_id("topic")),
            ],
            [
                icon_button("Preview Here", callback_data=f"ad_preview_{slot_idx}", custom_emoji_id=emoji_id("rocket")),
                icon_button("Test Saved Msg", callback_data=f"ad_testsaved_{slot_idx}", custom_emoji_id=emoji_id("phone")),
            ],
            [
                icon_button(f"Mode: {mode_label}", callback_data=f"ad_mode_{slot_idx}", custom_emoji_id=emoji_id("announce")),
                icon_button(f"Delay: {delay_val}s" if delay_val else "Delay: Global", callback_data=f"ad_delay_{slot_idx}", custom_emoji_id=emoji_id("clock")),
            ],
            [
                icon_button("Duplicate Slot", callback_data=f"ad_dup_{slot_idx}", custom_emoji_id=emoji_id("briefcase")),
                icon_button("Clear Slot", callback_data=f"ad_clear_{slot_idx}", custom_emoji_id=emoji_id("warn"), style="danger"),
            ],
            [
                icon_button("All Ads", callback_data="set_msg", custom_emoji_id=emoji_id("stats")),
                icon_button("Dashboard", callback_data="ad_back", custom_emoji_id=emoji_id("gear")),
            ],
        ]
    )
    return text, kb


@router.callback_query(F.data == "set_msg")
async def cb_set_msg_list(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    await state.clear()
    text, kb = await render_ad_slots_overview(db, callback.from_user.id)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.in_({"ad_enable_all", "ad_pause_all"}))
async def cb_ad_bulk_toggle(callback: CallbackQuery, db: Database) -> None:
    target_val = 1 if callback.data == "ad_enable_all" else 0
    slots = await db.list_ad_slots(callback.from_user.id)
    for s in slots:
        if s.get("is_set"):
            await db.update_ad_slot(callback.from_user.id, s["slot_index"], is_enabled=target_val)
    await callback.answer(
        "All configured ads enabled!" if target_val else "All configured ads paused.",
        show_alert=True,
    )
    text, kb = await render_ad_slots_overview(db, callback.from_user.id)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("ad_open_"))
async def cb_ad_open_slot(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    await state.clear()
    slot_idx = int(callback.data.split("_")[-1])
    user = await db.ensure_user(callback.from_user.id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    if slot_idx < 1 or slot_idx > plan.max_ads:
        await callback.answer(f"Upgrade plan to unlock Slot #{slot_idx} (limit: {plan.max_ads}).", show_alert=True)
        return
    text, kb = await render_ad_slot(db, callback.from_user.id, slot_idx)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("ad_pause_"))
async def cb_ad_pause_toggle(callback: CallbackQuery, db: Database) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    new_val = 0 if slot.get("is_enabled", 1) else 1
    await db.update_ad_slot(callback.from_user.id, slot_idx, is_enabled=new_val)
    await callback.answer(f"Slot #{slot_idx} {'enabled' if new_val else 'paused'}!", show_alert=True)
    text, kb = await render_ad_slot(db, callback.from_user.id, slot_idx)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("ad_rename_"))
async def cb_ad_rename(callback: CallbackQuery, state: FSMContext) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    await state.set_state(BotStates.waiting_ad_title)
    await state.update_data(slot_idx=slot_idx)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{tg_emoji('sparkle')} Send a short campaign label for <b>Slot #{slot_idx}</b> (e.g. <code>Crypto VIP Promo</code>):",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Cancel", callback_data=f"ad_open_{slot_idx}")]]
            ),
        )


@router.message(BotStates.waiting_ad_title)
async def msg_save_ad_title(message: Message, db: Database, state: FSMContext) -> None:
    data = await state.get_data()
    slot_idx = int(data.get("slot_idx", 1))
    title = (message.text or "").strip()[:40]
    await db.update_ad_slot(message.from_user.id, slot_idx, title=title)
    await state.clear()
    await message.answer(
        f"{tg_emoji('sparkle')} Slot #{slot_idx} renamed to <b>{html.escape(title)}</b>.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[icon_button(f"Open Slot #{slot_idx}", callback_data=f"ad_open_{slot_idx}", custom_emoji_id=emoji_id("chat"))]]
        ),
    )


@router.callback_query(F.data.startswith("ad_preview_"))
async def cb_ad_preview(callback: CallbackQuery, db: Database) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    if not slot.get("is_set"):
        await callback.answer("Set an ad copy first before previewing.", show_alert=True)
        return
    await callback.answer("Rendering live sample below...")
    rendered = slot.get("message_text", "")
    if slot.get("human_behaviour"):
        rendered = apply_human_variation(rendered)
    if callback.message:
        await callback.message.answer(
            f"{tg_emoji('rocket')} <b>Live Preview — Slot #{slot_idx}:</b>\n\n{rendered}",
            disable_web_page_preview=True,
        )


@router.callback_query(F.data.startswith("ad_testsaved_"))
async def cb_ad_test_saved(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    if not slot.get("is_set"):
        await callback.answer("Set an ad copy first before test-sending.", show_alert=True)
        return
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        f"Sending Test Ad #{slot_idx}...",
        ["Connecting hosted account...", "Sending copy to Saved Messages..."],
    ) as loader:
        ok, msg = await worker.test_send_ad_to_saved(callback.from_user.id, slot)
        em = tg_emoji("sparkle") if ok else tg_emoji("warn")
        await loader.finish(
            f"{em} {html.escape(msg)}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button(f"Back to Slot #{slot_idx}", callback_data=f"ad_open_{slot_idx}", custom_emoji_id=emoji_id("chat"))]]
            ),
        )


@router.callback_query(F.data.startswith("ad_delay_"))
async def cb_ad_delay_cycle(callback: CallbackQuery, db: Database) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    presets = [0, 10, 20, 45, 90]
    cur = int(slot.get("slot_delay", 0) or 0)
    nxt = presets[(presets.index(cur) + 1) % len(presets)] if cur in presets else 10
    await db.update_ad_slot(callback.from_user.id, slot_idx, slot_delay=nxt)
    await callback.answer(f"Slot #{slot_idx} delay: {nxt}s" if nxt else "Slot delay set to Global default", show_alert=True)
    text, kb = await render_ad_slot(db, callback.from_user.id, slot_idx)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("ad_dup_"))
async def cb_ad_duplicate(callback: CallbackQuery, db: Database) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    user = await db.ensure_user(callback.from_user.id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    existing = {s["slot_index"]: s for s in await db.list_ad_slots(callback.from_user.id)}

    free_slot = None
    for idx in range(1, plan.max_ads + 1):
        if idx != slot_idx and not existing.get(idx, {}).get("is_set"):
            free_slot = idx
            break
    if not free_slot:
        await callback.answer(f"No empty ad slots left (max {plan.max_ads} on current plan).", show_alert=True)
        return
    ok = await db.duplicate_ad_slot(callback.from_user.id, slot_idx, free_slot)
    if not ok:
        await callback.answer("Set an ad message in this slot before duplicating.", show_alert=True)
        return
    await callback.answer(f"Duplicated Slot #{slot_idx} into Slot #{free_slot}!", show_alert=True)
    text, kb = await render_ad_slot(db, callback.from_user.id, free_slot)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("ad_mode_"))
async def cb_ad_toggle_mode(callback: CallbackQuery, db: Database) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    new_mode = "send" if slot.get("mode") == "forward" else "forward"
    await db.update_ad_slot(callback.from_user.id, slot_idx, mode=new_mode)
    await callback.answer(f"Slot #{slot_idx} mode switched to {new_mode.upper()}.", show_alert=True)
    text, kb = await render_ad_slot(db, callback.from_user.id, slot_idx)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("ad_clear_"))
async def cb_ad_clear_slot(callback: CallbackQuery, db: Database) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    await db.clear_ad_slot(callback.from_user.id, slot_idx)
    await callback.answer(f"Ad Slot #{slot_idx} cleared.", show_alert=True)
    text, kb = await render_ad_slot(db, callback.from_user.id, slot_idx)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "ad_back")
async def cb_ad_back(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine, state: FSMContext) -> None:
    await cb_menu_main(callback, bot, db, worker, state)


@router.callback_query(F.data.startswith("ad_setmsg_"))
async def cb_ad_setmsg(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    hb_active = bool(slot.get("human_behaviour", 1))
    await state.set_state(BotStates.waiting_ad_message)
    await state.update_data(slot_idx=slot_idx)

    hb_status = f"Active {tg_emoji('shield')}" if hb_active else f"Inactive {tg_emoji('warn')}"
    hb_btn_label = "Deactivate Human behaviour" if hb_active else "Activate Human behaviour"

    text = (
        f"<b>Edit Advertisement — Slot #{slot_idx}</b> {tg_emoji('chat')}\n\n"
        f"<b>Human behaviour:</b> <i>{hb_status}</i>\n\n"
        "<blockquote><b><u>Human behaviour &amp; Formatting:</u></b>\n"
        "<i>Supports spintax like {Hello|Hi|Hey} and unique invisible variance per group.\n"
        "• Supports Telegram Premium custom emojis (&lt;tg-emoji&gt;)\n"
        "• Bold, italic, underline, mono, quotes, spoilers &amp; links are preserved\n"
        "• Forward any post to save automatically in Forward mode</i></blockquote>\n\n"
        "<b><i>Send your advertisement message now:</i></b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button(
                    hb_btn_label,
                    callback_data=f"hb_toggle_{slot_idx}",
                    custom_emoji_id=emoji_id("shield"),
                    style="danger" if hb_active else "success",
                )
            ],
            [icon_button("Back", callback_data=f"ad_open_{slot_idx}", custom_emoji_id=emoji_id("gear"))],
        ]
    )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("hb_toggle_"))
async def cb_hb_toggle(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    new_val = 0 if slot.get("human_behaviour", 1) else 1
    await db.update_ad_slot(callback.from_user.id, slot_idx, human_behaviour=new_val)
    await callback.answer("Human behaviour activated!" if new_val else "Human behaviour deactivated!", show_alert=True)
    callback.data = f"ad_setmsg_{slot_idx}"
    await cb_ad_setmsg(callback, db, state)


@router.message(BotStates.waiting_ad_message)
async def msg_save_ad(message: Message, bot: Bot, db: Database, state: FSMContext) -> None:
    data = await state.get_data()
    slot_idx = int(data.get("slot_idx", 1))
    body = message.html_text or message.text or message.caption or ""
    media_path = ""
    mode = "send"

    # Download photo/video so hosted accounts can send without broken Forward
    try:
        from pathlib import Path as _P
        media_dir = _P("ad_media")
        media_dir.mkdir(exist_ok=True)
        if message.photo:
            ph = message.photo[-1]
            dest = media_dir / f"u{message.from_user.id}_s{slot_idx}_{ph.file_unique_id}.jpg"
            await bot.download(ph, destination=dest)
            media_path = str(dest)
            mode = "media"
        elif message.video:
            vid = message.video
            dest = media_dir / f"u{message.from_user.id}_s{slot_idx}_{vid.file_unique_id}.mp4"
            await bot.download(vid, destination=dest)
            media_path = str(dest)
            mode = "media"
        elif message.forward_origin is not None and not media_path:
            # text-only forward still marked forward (may fail on other accounts)
            mode = "forward"
    except Exception as exc:
        await message.answer(f"⚠️ Media download failed: <code>{exc}</code> — saving text only.")
        mode = "send"

    await db.update_ad_slot(
        message.from_user.id,
        slot_idx,
        mode=mode,
        message_text=body,
        source_chat_id=message.chat.id,
        source_message_id=message.message_id,
        media_path=media_path,
        is_set=1,
        is_enabled=1,
    )
    await state.clear()
    await set_message_reaction(bot.token, message.chat.id, message.message_id, emoji_id("sparkle"), "✨")
    tag = "MEDIA (photo/video)" if media_path else mode.upper()
    await message.answer(
        f"{tg_emoji('sparkle')} Ad slot #{slot_idx} saved in <b>{tag}</b> mode!",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    icon_button(f"Open Slot #{slot_idx}", callback_data=f"ad_open_{slot_idx}", custom_emoji_id=emoji_id("chat")),
                    icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"), style="primary"),
                ]
            ]
        ),
    )


@router.callback_query(F.data.startswith("ad_topic_"))
async def cb_ad_topic(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    slot_idx = int(callback.data.split("_")[-1])
    slot = await db.get_ad_slot(callback.from_user.id, slot_idx)
    if not slot.get("is_set"):
        await callback.answer("Set Ad message before setting up topic!", show_alert=True)
        return
    await state.set_state(BotStates.waiting_ad_topic)
    await state.update_data(slot_idx=slot_idx)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{tg_emoji('topic')} Send the forum topic name you want to target (e.g. <code>Market</code>, <code>Crypto</code>, <code>General</code>):",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Back", callback_data=f"ad_open_{slot_idx}")]]
            ),
        )


@router.message(BotStates.waiting_ad_topic)
async def msg_save_topic(message: Message, db: Database, state: FSMContext) -> None:
    data = await state.get_data()
    slot_idx = int(data.get("slot_idx", 1))
    topic = (message.text or "General").strip()[:60]
    await db.update_ad_slot(message.from_user.id, slot_idx, topic=topic)
    await state.clear()
    await message.answer(
        f"{tg_emoji('sparkle')} Topic updated to <b>{html.escape(topic)}</b>.",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[icon_button("Back to Ad Settings", callback_data=f"ad_open_{slot_idx}", custom_emoji_id=emoji_id("chat"))]]
        ),
    )


# ===== INTERVAL & DELAYS =====
@router.callback_query(F.data == "set_delay")
async def cb_set_delay(callback: CallbackQuery, db: Database) -> None:
    user = await db.ensure_user(callback.from_user.id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    cyc_min = max(1, int(user.get("cycle_interval", 300)) // 60)
    send_sec = int(user.get("send_delay", 8))
    fwd_min = max(1, int(user.get("forward_delay", 240)) // 60)

    text = (
        f"<b>Interval &amp; Delays</b> {tg_emoji('gear')}\n\n"
        f"{tg_emoji('clock')} <b>Cycle Interval:</b> <i>{cyc_min} minutes</i>\n\n"
        f"<b>Group delay:</b>\n"
        f"{tg_emoji('chat')} <b>Send mode:</b> <i>{send_sec} seconds (min safe: {plan.min_send_delay}s)</i>\n"
        f"{tg_emoji('announce')} <b>Forward mode:</b> <i>{fwd_min} minutes</i>\n\n"
        "<blockquote><i>Interval: break between broadcast cycles.\n"
        "Delay: jittered safety break between groups during broadcast.</i></blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Cycle Interval", callback_data="cycle_interval", custom_emoji_id=emoji_id("clock")),
                icon_button("Group Delays", callback_data="group_delays", custom_emoji_id=emoji_id("gear")),
            ],
            [icon_button("Back", callback_data="menu_main")],
        ]
    )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "cycle_interval")
async def cb_cycle_interval(callback: CallbackQuery, db: Database) -> None:
    user = await db.ensure_user(callback.from_user.id)
    cyc_min = max(1, int(user.get("cycle_interval", 300)) // 60)
    text = (
        f"{tg_emoji('clock')} <b>Set Cycle Interval</b>\n\n"
        f"Current Interval: <b>{cyc_min} minutes</b>\n\n"
        "Choose duration out of the below options:"
    )
    presets = [(60, "1min"), (120, "2 min"), (180, "3min"), (300, "5min"), (600, "10min"), (900, "15min"), (1800, "30min"), (2700, "45min"), (3600, "60min")]
    rows: List[List] = [
        [icon_button(lbl, callback_data=f"set_interval_{sec}") for sec, lbl in presets[i : i + 3]]
        for i in range(0, len(presets), 3)
    ]
    rows.append([icon_button("Back", callback_data="set_delay")])
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("set_interval_"))
async def cb_apply_interval(callback: CallbackQuery, db: Database) -> None:
    sec = int(callback.data.split("_")[-1])
    await db.update_user(callback.from_user.id, cycle_interval=sec)
    await callback.answer(f"Cycle interval updated to {sec // 60} min!", show_alert=True)
    await cb_cycle_interval(callback, db)


@router.callback_query(F.data == "group_delays")
async def cb_group_delays(callback: CallbackQuery) -> None:
    text = (
        f"{tg_emoji('gear')} <b>Set Group Delay</b>\n\n"
        "Select Delay mode:\n\n"
        "<blockquote><b>Send vs Forward mode:</b>\n"
        "Send mode: Delay between groups for sent messages.\n"
        "Forward mode: Delay between groups for forwarded posts.</blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Send delay", callback_data="send_delay", custom_emoji_id=emoji_id("chat")),
                icon_button("Forward delay", callback_data="forward_delay", custom_emoji_id=emoji_id("announce")),
            ],
            [icon_button("Back", callback_data="set_delay")],
        ]
    )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "send_delay")
async def cb_send_delay(callback: CallbackQuery, db: Database) -> None:
    user = await db.ensure_user(callback.from_user.id)
    text = (
        f"{tg_emoji('chat')} <b>Send message delay</b>\n\n"
        f"Current send delay: <b>{user.get('send_delay', 8)} seconds</b>\n\n"
        "Choose delay:"
    )
    presets = [5, 8, 12, 15, 20, 25, 30, 45, 60]
    rows = [
        [icon_button(f"{s}sec", callback_data=f"set_senddelay_{s}") for s in presets[i : i + 3]]
        for i in range(0, len(presets), 3)
    ]
    rows.append([icon_button("Back", callback_data="group_delays")])
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("set_senddelay_"))
async def cb_apply_send_delay(callback: CallbackQuery, db: Database) -> None:
    sec = int(callback.data.split("_")[-1])
    user = await db.ensure_user(callback.from_user.id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    enforced = max(sec, plan.min_send_delay)
    await db.update_user(callback.from_user.id, send_delay=enforced)
    note = f" (enforced safe floor {enforced}s)" if enforced > sec else ""
    await callback.answer(f"Send delay updated to {enforced}s{note}!", show_alert=True)
    await cb_send_delay(callback, db)


@router.callback_query(F.data == "forward_delay")
async def cb_forward_delay(callback: CallbackQuery, db: Database) -> None:
    user = await db.ensure_user(callback.from_user.id)
    fwd_min = max(1, int(user.get("forward_delay", 240)) // 60)
    text = (
        f"{tg_emoji('announce')} <b>Forward message Delay</b>\n\n"
        f"Current forward delay: <b>{fwd_min} minutes</b>\n\n"
        "Choose delay:"
    )
    presets = [180, 240, 300, 360, 420, 480]
    rows = [
        [icon_button(f"{s // 60}min", callback_data=f"set_fwddelay_{s}") for s in presets[i : i + 3]]
        for i in range(0, len(presets), 3)
    ]
    rows.append([icon_button("Back", callback_data="group_delays")])
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("set_fwddelay_"))
async def cb_apply_fwd_delay(callback: CallbackQuery, db: Database) -> None:
    sec = int(callback.data.split("_")[-1])
    await db.update_user(callback.from_user.id, forward_delay=sec)
    await callback.answer(f"Forward delay updated to {sec // 60} min!", show_alert=True)
    await cb_forward_delay(callback, db)


# ===== SAFETY & RATE LIMIT CONTROL CENTER =====
async def _render_safety_menu(db: Database, user_id: int):
    user = await db.ensure_user(user_id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
    accounts = await db.list_accounts(user_id)
    logs = await db.list_recent_logs(user_id, limit=5)

    jitter = "Enabled (recommended)" if user.get("jitter_enabled", 1) else "Disabled"
    ov = int(user.get("hourly_cap_override", 0) or 0)
    cap_txt = f"{min(ov, plan.hourly_cap)}/hr (custom)" if ov > 0 else f"{plan.hourly_cap}/hr (tier default)"
    warmup_count = sum(1 for a in accounts if a.get("warmup_mode"))

    log_lines = [f"• [{html.escape(lg['status'])}] {html.escape(lg.get('detail') or '')}" for lg in logs]
    logs_block = "\n".join(log_lines) if log_lines else "• No safety alerts recorded."

    text = (
        f"{tg_emoji('shield')} <b>Account Safety &amp; Rate Limits</b>\n\n"
        f"{tg_emoji('clock')} <b>Delay Jitter:</b> <i>{jitter}</i>\n"
        f"{tg_emoji('gear')} <b>Hourly Cap:</b> <i>{cap_txt} | Daily: {plan.daily_cap}/day</i>\n"
        f"{tg_emoji('phone')} <b>Warmup Active:</b> <i>{warmup_count}/{len(accounts)} accounts</i>\n"
        f"{tg_emoji('stats')} <b>Lifetime Stats:</b> <i>{user.get('total_sent', 0)} sent | {user.get('total_errors', 0)} skipped</i>\n\n"
        f"<blockquote><b>Recent Safety Events:</b>\n{logs_block}</blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Toggle Jitter", callback_data="safety_toggle_jitter", custom_emoji_id=emoji_id("shield"), style="primary"),
                icon_button("Cycle Hourly Cap", callback_data="safety_hourly_cycle", custom_emoji_id=emoji_id("gear")),
            ],
            [
                icon_button("Health Check All", callback_data="safety_health_all", custom_emoji_id=emoji_id("sparkle")),
                icon_button("Sync Branding", callback_data="sync_all_branding", custom_emoji_id=emoji_id("crown")),
            ],
            [icon_button("Back", callback_data="menu_main")],
        ]
    )
    return text, kb


@router.callback_query(F.data == "safety_menu")
async def cb_safety_menu(callback: CallbackQuery, db: Database) -> None:
    text, kb = await _render_safety_menu(db, callback.from_user.id)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "safety_toggle_jitter")
async def cb_safety_toggle_jitter(callback: CallbackQuery, db: Database) -> None:
    user = await db.ensure_user(callback.from_user.id)
    new_val = 0 if user.get("jitter_enabled", 1) else 1
    await db.update_user(callback.from_user.id, jitter_enabled=new_val)
    await callback.answer("Anti-spam jitter enabled!" if new_val else "Jitter disabled.", show_alert=True)
    await cb_safety_menu(callback, db)


@router.callback_query(F.data == "safety_hourly_cycle")
async def cb_safety_hourly_cycle(callback: CallbackQuery, db: Database) -> None:
    user = await db.ensure_user(callback.from_user.id)
    cycle = [0, 25, 45, 75]
    cur = int(user.get("hourly_cap_override", 0) or 0)
    nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else 25
    await db.update_user(callback.from_user.id, hourly_cap_override=nxt)
    await callback.answer(f"Hourly limit set to {nxt}/hr" if nxt else "Hourly limit reset to tier default", show_alert=True)
    await cb_safety_menu(callback, db)


@router.callback_query(F.data == "safety_health_all")
async def cb_safety_health_all(callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine) -> None:
    accounts = await db.list_accounts(callback.from_user.id)
    if not accounts:
        await callback.answer("No hosted accounts to check.", show_alert=True)
        return
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Running Full Health Audit...",
        [f"Checking {len(accounts)} hosted session(s)...", "Verifying FloodWait &amp; authorization state..."],
    ):
        healthy = 0
        for acc in accounts:
            ok, _ = await worker.sync_account_health(callback.from_user.id, acc["id"])
            if ok:
                healthy += 1
    await cb_safety_menu(callback, db)


# ===== RUN / STOP BROADCAST =====
@router.callback_query(F.data == "start_broadcast")
async def cb_start_broadcast(
    callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine, state: FSMContext
) -> None:
    if await is_banned_blocked(db, callback.from_user.id):
        await callback.answer("Your account is banned.", show_alert=True)
        return
    if await is_maintenance_blocked(db, callback.from_user.id):
        await callback.answer("Maintenance mode is active. Broadcasts are temporarily paused.", show_alert=True)
        return
    slots = [s for s in await db.list_ad_slots(callback.from_user.id) if s.get("is_set") and s.get("is_enabled", 1)]
    if not slots:
        await callback.answer("Set & enable at least one ad slot first!", show_alert=True)
        return
    accounts = [a for a in await db.list_accounts(callback.from_user.id) if a.get("is_active")]
    if not accounts:
        await callback.answer("Enable or add at least one hosted account first!", show_alert=True)
        return

    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Launching Ad Engine...",
        ["Initializing rate-limited userbot workers...", "Loading active slots &amp; forum topic map..."],
    ):
        await worker.start_broadcast(callback.from_user.id)
    await cb_menu_main(callback, bot, db, worker, state)


@router.callback_query(F.data == "stop_broadcast")
async def cb_stop_broadcast(
    callback: CallbackQuery, bot: Bot, db: Database, worker: UserbotEngine, state: FSMContext
) -> None:
    await worker.stop_broadcast(callback.from_user.id)
    await callback.answer("Ads broadcast stopped.", show_alert=True)
    await cb_menu_main(callback, bot, db, worker, state)


# ===== AUTO REPLY + TELEGRAM BUSINESS =====
@router.callback_query(F.data == "auto_reply")
async def cb_auto_reply(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    user = await db.ensure_user(callback.from_user.id)
    await state.set_state(BotStates.waiting_auto_reply)
    has_msg = bool(user.get("auto_reply_text"))
    active = bool(user.get("auto_reply_active"))
    msg_status = f"Set {tg_emoji('active')}" if has_msg else f"Not set {tg_emoji('stopped')}"
    act_status = f"Active {tg_emoji('rocket')}" if active else f"Inactive {tg_emoji('stopped')}"
    toggle_label = "Deactivate Auto reply" if active else "Activate Auto reply"

    text = (
        f"<b>Auto Reply</b> {tg_emoji('bot')}\n\n"
        f"{tg_emoji('chat')} <b>Auto reply message:</b> <i>{msg_status}</i>\n"
        f"{tg_emoji('rocket')} <b>Auto reply status:</b> <i>{act_status}</i>\n\n"
        f"<blockquote>{tg_emoji('info')} Synced across hosted alt accounts during Broadcast and Telegram Business DMs.</blockquote>\n\n"
        "<b>Send your new message to set as your Auto reply:</b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button(
                    toggle_label,
                    callback_data="auto_reply_toggle",
                    custom_emoji_id=emoji_id("bot"),
                    style="danger" if active else "success",
                )
            ],
            [icon_button("Back", callback_data="menu_main")],
        ]
    )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "auto_reply_toggle")
async def cb_auto_reply_toggle(callback: CallbackQuery, db: Database, state: FSMContext) -> None:
    user = await db.ensure_user(callback.from_user.id)
    new_val = 0 if user.get("auto_reply_active") else 1
    await db.update_user(callback.from_user.id, auto_reply_active=new_val)
    await callback.answer("Auto reply activated!" if new_val else "Auto reply deactivated.", show_alert=True)
    await cb_auto_reply(callback, db, state)


@router.message(BotStates.waiting_auto_reply)
async def msg_save_auto_reply(message: Message, db: Database, state: FSMContext) -> None:
    reply_txt = (message.html_text or message.text or "").strip()
    if not reply_txt:
        return
    await db.update_user(message.from_user.id, auto_reply_text=reply_txt)
    await state.clear()
    await message.answer(
        f"{tg_emoji('sparkle')} Auto-reply message saved!",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[icon_button("Back to Auto Reply", callback_data="auto_reply", custom_emoji_id=emoji_id("bot"))]]
        ),
    )


@router.business_message()
async def handle_business_dm(message: Message, db: Database) -> None:
    if not message.business_connection_id or not message.from_user or message.from_user.is_bot:
        return
    user = await db.get_user(message.from_user.id)
    if user and user.get("auto_reply_active") and user.get("auto_reply_text"):
        await message.answer(user["auto_reply_text"])


# ===== AUTO JOIN (GROUPS + ADDLISTS) =====
@router.callback_query(F.data == "auto_join")
async def cb_auto_join(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    text = (
        f"<b>Auto Join</b> {tg_emoji('sparkle')}\n\n"
        "<b>Instructions for Auto join:</b>\n\n"
        "<blockquote><b>Join groups:</b> Send group links or usernames and hosted accounts join safely with human jitter (limit 500).\n\n"
        "<b>Join Add list:</b> Send <code>t.me/addlist/...</code> links and bot joins all chats in the folder (limit 6).</blockquote>\n\n"
        f"{tg_emoji('warn')} Note: Telegram allows up to 500 joined groups per account."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Join groups", callback_data="aj_groups", custom_emoji_id=emoji_id("chat"), style="primary"),
                icon_button("Join Add list", callback_data="aj_addlist", custom_emoji_id=emoji_id("folder")),
            ],
            [icon_button("Back", callback_data="menu_main")],
        ]
    )
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "aj_groups")
async def cb_aj_groups(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BotStates.waiting_aj_groups)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{tg_emoji('chat')} Send links of all the Groups you want your adbots to join at once (message or .txt file).\n\n"
            f"{tg_emoji('warn')} <b>Maximum link limit: 500</b>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Back", callback_data="auto_join")]]
            ),
        )


@router.callback_query(F.data == "aj_addlist")
async def cb_aj_addlist(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BotStates.waiting_aj_addlist)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{tg_emoji('folder')} Send the <code>t.me/addlist/…</code> folder links you want your adbots to join.\n\n"
            f"{tg_emoji('warn')} <b>Maximum add-list limit: 6</b>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[icon_button("Back", callback_data="auto_join")]]
            ),
        )


@router.message(BotStates.waiting_aj_groups)
async def msg_process_aj_groups(
    message: Message, bot: Bot, worker: UserbotEngine, state: FSMContext
) -> None:
    raw = message.text or ""
    if message.document and message.document.file_name and message.document.file_name.endswith(".txt"):
        file = await bot.get_file(message.document.file_id)
        if file.file_path:
            buf = await bot.download_file(file.file_path)
            raw = buf.read().decode("utf-8", errors="ignore")
    await state.clear()
    async with premium_loader(
        bot,
        message.chat.id,
        "Auto-Joining Groups...",
        [
            "Connecting hosted accounts cleanly...",
            "Joining target groups with safe jitter...",
            "Tracking FloodWait &amp; skip counters...",
        ],
    ) as loader:
        try:
            res = await worker.auto_join_groups(message.from_user.id, raw)
            await loader.finish(
                f"{tg_emoji('sparkle')} Auto-Join completed: <b>{res['joined']}</b> joined, <b>{res['failed']}</b> skipped out of {res['targets']} targets.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"))]]
                ),
            )
        except Exception as exc:
            await loader.finish(f"{tg_emoji('warn')} {html.escape(str(exc))}")


@router.message(BotStates.waiting_aj_addlist)
async def msg_process_aj_addlist(
    message: Message, bot: Bot, worker: UserbotEngine, state: FSMContext
) -> None:
    raw = message.text or ""
    await state.clear()
    async with premium_loader(
        bot,
        message.chat.id,
        "Syncing Chat Folders...",
        [
            "Checking addlist invite links...",
            "Joining chats across hosted accounts...",
        ],
    ) as loader:
        try:
            res = await worker.auto_join_addlists(message.from_user.id, raw)
            await loader.finish(
                f"{tg_emoji('sparkle')} Addlist sync complete: <b>{res['joined']}</b> folder joins processed across {res['folders']} links.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button("Dashboard", callback_data="menu_main", custom_emoji_id=emoji_id("stats"))]]
                ),
            )
        except Exception as exc:
            await loader.finish(f"{tg_emoji('warn')} {html.escape(str(exc))}")


# ===== PREMIUM & TELEGRAM STARS (XTR) =====
async def _render_premium_menu(db: Database, user_id: int):
    user = await db.ensure_user(user_id)
    plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])

    text = (
        f"{tg_emoji('rocket')} <b>{html.escape(settings.bot_name)} Premium</b>\n\n"
        f"{tg_emoji('crown')} <b>Current Plan:</b> <i>{plan.name}</i>\n\n"
        "<blockquote><b>Premium Plans (Automated):</b>\n\n"
        "<b><u>Plan 1: Free tier (Starter)</u></b>\n• 5 Accounts | 3 Ad slots | 80 groups/acc\nPrice: $0\n\n"
        "<b><u>Plan 2: Ultra (King)</u></b>\n• 10 Accounts | 5 Ad slots | 500 groups/acc\nPrice: $2/30d (150 Stars) or $4/90d (300 Stars)\n\n"
        "<b><u>Plan 3: Pro (God)</u></b>\n• 15 Accounts | 7 Ad slots | 500 groups/acc\n• Auto-removes bot label from account bio\nPrice: $4/30d (300 Stars) or $8/90d (600 Stars)\n\n"
        "<b><u>Plan 4: Max (Non-believer)</u></b>\n• 20 Accounts | 10 Ad slots | 500 groups/acc\n• Auto-removes bot label from bio &amp; name\nPrice: $8/30d (600 Stars) or $15/90d (1150 Stars)</blockquote>\n\n"
        f"<b>Your userID:</b> <code>{user_id}</code>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                icon_button("Ultra 30d (150)", callback_data="buy_stars_king_30", custom_emoji_id=emoji_id("star")),
                icon_button("Ultra 90d (300)", callback_data="buy_stars_king_90", custom_emoji_id=emoji_id("star")),
            ],
            [
                icon_button("Pro 30d (300)", callback_data="buy_stars_god_30", custom_emoji_id=emoji_id("crown")),
                icon_button("Pro 90d (600)", callback_data="buy_stars_god_90", custom_emoji_id=emoji_id("crown")),
            ],
            [
                icon_button("Max 30d (600)", callback_data="buy_stars_max_30", custom_emoji_id=emoji_id("rocket"), style="primary"),
                icon_button("Max 90d (1150)", callback_data="buy_stars_max_90", custom_emoji_id=emoji_id("rocket"), style="primary"),
            ],
            [
                icon_button("Auto-Renew Pro (300/mo)", callback_data="sub_stars_god", custom_emoji_id=emoji_id("sparkle")),
                icon_button("Auto-Renew Max (600/mo)", callback_data="sub_stars_max", custom_emoji_id=emoji_id("crown")),
            ],
            [icon_button("Purchase via Support", url=f"https://t.me/{settings.support_contact.lstrip('@')}", custom_emoji_id=emoji_id("briefcase"))],
            [icon_button("Back", callback_data="menu_main")],
        ]
    )
    return text, kb


@router.callback_query(F.data == "go_premium")
async def cb_go_premium(callback: CallbackQuery, db: Database) -> None:
    text, kb = await _render_premium_menu(db, callback.from_user.id)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("buy_stars_"))
async def cb_buy_stars(callback: CallbackQuery) -> None:
    parts = callback.data.split("_")
    plan_key = parts[2]
    days = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 30
    plan = PLANS.get(plan_key)
    if not plan:
        await callback.answer("Invalid plan selected.", show_alert=True)
        return
    amount = plan.stars_90d if days == 90 else plan.stars_30d
    if amount <= 0:
        await callback.answer("Invalid plan amount.", show_alert=True)
        return

    await callback.answer()
    if callback.message:
        await callback.message.answer_invoice(
            title=f"{settings.bot_name} — {plan.name} ({days} Days)",
            description=f"{days}-day plan: {plan.max_accounts} accounts, {plan.max_ads} ads, {plan.max_groups_per_account} groups/acc.",
            payload=f"upgrade_{plan.key}_{days}",
            currency="XTR",
            prices=[LabeledPrice(label=f"{plan.name} ({days} Days)", amount=amount)],
        )


@router.callback_query(F.data.startswith("sub_stars_"))
async def cb_sub_stars_recurring(callback: CallbackQuery, bot: Bot) -> None:
    plan_key = callback.data.split("_")[-1]
    plan = PLANS.get(plan_key)
    if not plan or plan.stars_30d <= 0:
        await callback.answer("Invalid subscription tier.", show_alert=True)
        return
    await callback.answer()
    async with premium_loader(
        bot,
        callback.from_user.id,
        "Preparing Stars Checkout...",
        ["Generating recurring 30-day Telegram Stars link...", "Applying instant tier automation..."],
    ) as loader:
        link = await create_stars_subscription_link(
            bot.token,
            title=f"{settings.bot_name} {plan.name} Monthly",
            description=f"Auto-renewing 30-day access: {plan.max_accounts} accounts & {plan.max_ads} ad slots.",
            payload=f"upgrade_{plan.key}_30",
            stars_amount=plan.stars_30d,
            subscription_period=2592000,
        )
        if link:
            await loader.finish(
                f"{tg_emoji('crown')} <b>Recurring 30-Day Subscription Link</b>\n\n"
                "Tap below to subscribe with Telegram Stars auto-renewal:",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[icon_button(f"Subscribe {plan.name} ({plan.stars_30d} Stars/mo)", url=link, custom_emoji_id=emoji_id("crown"), style="primary")]]
                ),
            )
            return
    if callback.message:
        await callback.message.answer_invoice(
            title=f"{settings.bot_name} {plan.name}",
            description=f"30-day access: {plan.max_accounts} accounts, {plan.max_ads} ad slots.",
            payload=f"upgrade_{plan.key}_30",
            currency="XTR",
            prices=[LabeledPrice(label=f"{plan.name} (30 Days)", amount=plan.stars_30d)],
        )


@router.pre_checkout_query()
async def process_pre_checkout(pre_checkout_query: PreCheckoutQuery) -> None:
    await pre_checkout_query.answer(ok=True)


@router.message(F.successful_payment)
async def process_successful_payment(message: Message, db: Database, worker: UserbotEngine) -> None:
    payment = message.successful_payment
    if not payment or not message.from_user:
        return
    if payment.invoice_payload.startswith("upgrade_"):
        parts = payment.invoice_payload.split("_")
        plan_key = parts[1] if len(parts) > 1 else ""
        days = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 30
        if plan_key in PLANS:
            await db.ensure_user(message.from_user.id)
            await db.set_user_plan(message.from_user.id, plan_key, duration_days=days)
            asyncio.create_task(worker.sync_user_branding(message.from_user.id))
            await message.answer(
                f"{tg_emoji('crown')} Upgraded to <b>{PLANS[plan_key].name}</b> for {days} days ({payment.total_amount} Stars)!\n"
                f"{tg_emoji('sparkle')} All plan limits &amp; profile branding rules have been automated."
            )
