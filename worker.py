"""High-speed async Telethon userbot engine with safety rate limits, dynamic branding, forum topics, and ad slot controls."""

import asyncio
import logging
import random
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from telethon import TelegramClient, events
from telethon.errors import (
    AuthKeyUnregisteredError,
    ChannelPrivateError,
    ChatAdminRequiredError,
    ChatWriteForbiddenError,
    FloodWaitError,
    PeerFloodError,
    SessionPasswordNeededError,
    SlowModeWaitError,
    UserDeactivatedBanError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.account import UpdateProfileRequest
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.chatlists import (
    CheckChatlistInviteRequest,
    JoinChatlistInviteRequest,
)
from telethon.tl.functions.messages import ImportChatInviteRequest
from telethon.tl.functions.users import GetFullUserRequest

try:
    from telethon.tl.functions.messages import GetForumTopicsRequest

    _FORUM_TOPICS_USES_PEER = True
except ImportError:  # pragma: no cover - legacy Telethon < 1.42
    from telethon.tl.functions.channels import GetForumTopicsRequest  # type: ignore

    _FORUM_TOPICS_USES_PEER = False

from config import PLANS, PlanTier, settings
from database import Database

INVITE_RE = re.compile(r"(?:https?://)?t\.me/(?:\+|joinchat/)([A-Za-z0-9_-]+)")
ADDLIST_RE = re.compile(r"(?:https?://)?t\.me/addlist/([A-Za-z0-9_-]+)")
USERNAME_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]{3,})|@([A-Za-z0-9_]{3,})")
SPINTAX_RE = re.compile(r"\{([^{}]+\|[^{}]+)\}")


def _build_brand_strip_regex() -> re.Pattern[str]:
    markers = [r"\|\s*@[A-Za-z0-9_]+", r"\[AdBot\]"]
    if settings.bio_brand_label.strip():
        markers.append(re.escape(settings.bio_brand_label.strip()))
    if settings.name_brand_suffix.strip():
        markers.append(re.escape(settings.name_brand_suffix.strip()))
    if settings.brand_handle.strip():
        markers.append(rf"AdBot\s+by\s+{re.escape(settings.brand_handle.strip())}")
    return re.compile(r"\s*(?:" + "|".join(markers) + r")\s*", re.IGNORECASE)


def apply_human_variation(text: str) -> str:
    """
    Non-destructive anti-spam message variation:
    - Expands {opt1|opt2|opt3} spintax blocks cleanly
    - Preserves HTML / <tg-emoji emoji-id="..."> tags
    - Appends invisible zero-width uniqueness tokens
    """
    rendered = SPINTAX_RE.sub(lambda m: random.choice(m.group(1).split("|")), text)
    zwsp_variants = ["\u200b", "\u200c", "\u200b\u200c", ""]
    suffix = random.choice(zwsp_variants)
    return f"{rendered}{suffix}"


def strip_brand_markers(text: str) -> str:
    if not text:
        return ""
    pattern = _build_brand_strip_regex()
    cleaned = pattern.sub(" ", text).strip()
    return re.sub(r"\s{2,}", " ", cleaned).strip(" |")


def compute_desired_profile(
    plan: PlanTier,
    current_first: str,
    current_last: str,
    current_bio: str,
    original_first: str,
    original_last: str,
    original_bio: str,
) -> Tuple[str, str, str]:
    """
    Free/King/God: add name suffix + bio label
    Max: remove bot labels from name + bio
    """
    base_first = original_first or current_first or "User"
    base_last = original_last or current_last or ""
    base_bio = original_bio or current_bio or ""

    suffix = (settings.name_brand_suffix or "").strip()

    if plan.remove_name_label:
        new_first = strip_brand_markers(base_first) or base_first
        new_last = strip_brand_markers(base_last)
    else:
        clean_first = strip_brand_markers(base_first) or base_first
        if suffix and suffix not in clean_first:
            new_first = f"{clean_first} {suffix}".strip()
        else:
            new_first = clean_first
        new_last = strip_brand_markers(base_last) if base_last else ""

    if plan.remove_bio_label:
        new_bio = strip_brand_markers(base_bio)
    else:
        tag = (settings.bio_brand_label or "").strip()
        clean_bio = strip_brand_markers(current_bio or base_bio)
        if tag and tag.lower() not in (current_bio or "").lower():
            candidate = f"{clean_bio} | {tag}".strip(" |") if clean_bio else tag
            new_bio = candidate[:70] if len(candidate) <= 70 else (clean_bio or tag)[:70]
        else:
            new_bio = (current_bio or clean_bio or tag)[:70]

    return new_first[:64], new_last[:64], new_bio[:70]


def compute_safe_delay(
    base_delay: int,
    jitter_enabled: bool = True,
    warmup_mode: bool = False,
    min_delay: int = 5,
) -> float:
    """Compute human-jittered per-group sleep duration enforcing safety floors."""
    effective = max(int(base_delay), int(min_delay))
    multiplier = random.uniform(0.90, 1.35) if jitter_enabled else 1.0
    if warmup_mode:
        multiplier *= 1.45
    return round(effective * multiplier, 2)


def check_account_quota(
    acc: Dict[str, Any],
    plan: PlanTier,
    hourly_override: int = 0,
    now_ts: Optional[int] = None,
) -> Tuple[bool, str]:
    """Verify account health, FloodWait window, and rolling hourly/daily safety caps."""
    now = now_ts if now_ts is not None else int(time.time())
    if not acc.get("is_active", 1):
        return False, "Account disabled"
    health = acc.get("health_status", "active")
    if health in ("banned", "auth_expired"):
        return False, f"Account {health}"
    flood_until = int(acc.get("flood_until", 0) or 0)
    if flood_until > now:
        remaining = flood_until - now
        return False, f"Cooldown active ({remaining}s remaining)"

    h_start = int(acc.get("hour_window_start", 0) or 0)
    d_start = int(acc.get("day_window_start", 0) or 0)
    sent_hour = 0 if (now - h_start >= 3600) else int(acc.get("sent_this_hour", 0) or 0)
    sent_day = 0 if (now - d_start >= 86400) else int(acc.get("sent_today", 0) or 0)

    eff_hour_cap = (
        min(hourly_override, plan.hourly_cap)
        if hourly_override and hourly_override > 0
        else plan.hourly_cap
    )
    eff_day_cap = plan.daily_cap

    if acc.get("warmup_mode"):
        eff_hour_cap = min(eff_hour_cap, 25)
        eff_day_cap = min(eff_day_cap, 120)

    if sent_hour >= eff_hour_cap:
        return False, f"Hourly safety limit reached ({sent_hour}/{eff_hour_cap})"
    if sent_day >= eff_day_cap:
        return False, f"Daily safety limit reached ({sent_day}/{eff_day_cap})"
    return True, "ok"


class UserbotEngine:
    def __init__(self, db: Database):
        self.db = db
        self.pending_logins: Dict[int, Dict[str, Any]] = {}
        self.broadcast_tasks: Dict[int, asyncio.Task] = {}

    async def start_account_login(self, user_id: int, phone: str) -> str:
        if not settings.api_id or not settings.api_hash:
            raise RuntimeError("TG_API_ID and TG_API_HASH must be configured in .env")

        client = TelegramClient(StringSession(), settings.api_id, settings.api_hash)
        await client.connect()
        sent = await client.send_code_request(phone.strip())
        self.pending_logins[user_id] = {
            "client": client,
            "phone": phone.strip(),
            "phone_code_hash": sent.phone_code_hash,
        }
        return sent.phone_code_hash

    async def complete_account_login(
        self, user_id: int, code: str = "", password: str = ""
    ) -> Tuple[bool, str]:
        pending = self.pending_logins.get(user_id)
        if not pending:
            return False, "No active login session found. Please restart Add Account."

        client: TelegramClient = pending["client"]
        phone: str = pending["phone"]

        try:
            if code:
                await client.sign_in(
                    phone=phone,
                    code=code.strip(),
                    phone_code_hash=pending["phone_code_hash"],
                )
            elif password:
                await client.sign_in(password=password)
            else:
                return False, "Missing OTP code."
        except SessionPasswordNeededError:
            return False, "NEED_2FA"
        except Exception as exc:
            await client.disconnect()
            self.pending_logins.pop(user_id, None)
            return False, f"Login failed: {exc}"

        me = await client.get_me()
        orig_bio = ""
        try:
            full = await client(GetFullUserRequest("me"))
            orig_bio = getattr(full.full_user, "about", "") or ""
        except Exception:
            pass

        orig_first = getattr(me, "first_name", "") or ""
        orig_last = getattr(me, "last_name", "") or ""
        session_str = client.session.save()
        username = f"@{me.username}" if getattr(me, "username", None) else ""

        await self.db.add_account(
            user_id,
            phone,
            session_str,
            username,
            original_bio=strip_brand_markers(orig_bio),
            original_first_name=strip_brand_markers(orig_first),
            original_last_name=strip_brand_markers(orig_last),
        )
        await client.disconnect()
        self.pending_logins.pop(user_id, None)

        await self.sync_user_branding(user_id)
        return True, f"Hosted account {phone} ({username or orig_first}) added successfully!"

    async def cancel_pending_login(self, user_id: int) -> None:
        pending = self.pending_logins.pop(user_id, None)
        if pending:
            try:
                await pending["client"].disconnect()
            except Exception:
                pass

    async def sync_user_branding(self, user_id: int) -> int:
        if not settings.api_id or not settings.api_hash:
            return 0
        user = await self.db.ensure_user(user_id)
        plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
        accounts = await self.db.list_accounts(user_id)
        updated_count = 0

        for acc in accounts:
            if not acc.get("is_active") or acc.get("health_status") in ("banned", "auth_expired"):
                continue
            try:
                sess = self.db.decrypt_session(acc["encrypted_session"])
                client = TelegramClient(StringSession(sess), settings.api_id, settings.api_hash)
                await client.connect()
                try:
                    if not await client.is_user_authorized():
                        await self.db.update_account(acc["id"], health_status="auth_expired", is_active=0)
                        continue
                    me = await client.get_me()
                    cur_first = getattr(me, "first_name", "") or ""
                    cur_last = getattr(me, "last_name", "") or ""
                    cur_bio = ""
                    try:
                        full = await client(GetFullUserRequest("me"))
                        cur_bio = getattr(full.full_user, "about", "") or ""
                    except Exception:
                        pass

                    new_first, new_last, new_bio = compute_desired_profile(
                        plan,
                        cur_first,
                        cur_last,
                        cur_bio,
                        acc.get("original_first_name", ""),
                        acc.get("original_last_name", ""),
                        acc.get("original_bio", ""),
                    )
                    if new_first != cur_first or new_last != cur_last or new_bio != cur_bio:
                        await client(
                            UpdateProfileRequest(
                                first_name=new_first,
                                last_name=new_last,
                                about=new_bio,
                            )
                        )
                        updated_count += 1
                    cleaned_flag = 1 if (plan.remove_bio_label or plan.remove_name_label) else 0
                    await self.db.update_account(acc["id"], branding_cleaned=cleaned_flag)
                finally:
                    await client.disconnect()
            except Exception as exc:
                logging.debug("Branding sync skipped for acc %s: %s", acc.get("id"), exc)

        return updated_count

    async def sync_account_health(self, user_id: int, account_id: int) -> Tuple[bool, str]:
        acc = await self.db.get_account(user_id, account_id)
        if not acc:
            return False, "Account not found"
        sess = self.db.decrypt_session(acc["encrypted_session"])
        client = TelegramClient(StringSession(sess), settings.api_id, settings.api_hash)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                await self.db.update_account(account_id, health_status="auth_expired", is_active=0, last_error="Session expired")
                return False, "Session expired — please re-add account"
            me = await client.get_me()
            await self.db.update_account(account_id, health_status="active", flood_until=0, last_error="", is_active=1)
            return True, f"Healthy ({me.first_name})"
        except Exception as exc:
            await self.db.update_account(account_id, last_error=str(exc)[:180])
            return False, f"Health check failed: {exc}"
        finally:
            await client.disconnect()

    async def test_send_ad_to_saved(self, user_id: int, slot: Dict[str, Any]) -> Tuple[bool, str]:
        """Send a live test copy of an Ad Slot to the user's Saved Messages via their first active account."""
        accounts = [a for a in await self.db.list_accounts(user_id) if a.get("is_active")]
        if not accounts:
            return False, "Add & enable at least one hosted account first."
        acc = accounts[0]
        sess = self.db.decrypt_session(acc["encrypted_session"])
        client = TelegramClient(StringSession(sess), settings.api_id, settings.api_hash)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                return False, f"Account {acc['phone']} session expired."
            text = slot.get("message_text", "") or ""
            if slot.get("human_behaviour") and text:
                text = apply_human_variation(text)
            media_path = (slot.get("media_path") or "").strip()
            if media_path:
                from pathlib import Path as _P
                if _P(media_path).exists():
                    await client.send_file("me", media_path, caption=text or None, parse_mode="html")
                else:
                    await client.send_message("me", text or "(media missing)", parse_mode="html", link_preview=False)
            elif slot.get("mode") == "forward" and slot.get("source_chat_id") and slot.get("source_message_id"):
                await client.forward_messages("me", slot["source_message_id"], from_peer=slot["source_chat_id"])
            else:
                await client.send_message("me", text or "-", parse_mode="html", link_preview=False)
            return True, f"Test ad sent to Saved Messages of {acc.get('username') or acc['phone']}!"
        except Exception as exc:
            return False, f"Test send failed: {exc}"
        finally:
            await client.disconnect()

    async def auto_join_groups(self, user_id: int, raw_links: str) -> Dict[str, int]:
        user = await self.db.ensure_user(user_id)
        plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
        accounts = [a for a in await self.db.list_accounts(user_id) if a.get("is_active")]
        if not accounts:
            raise RuntimeError("No active hosted accounts available. Add an account first.")

        lines = [ln.strip() for ln in raw_links.splitlines() if ln.strip()][:500]
        joined = 0
        failed = 0

        for acc in accounts[: plan.max_accounts]:
            if acc.get("health_status") in ("banned", "auth_expired"):
                continue
            sess = self.db.decrypt_session(acc["encrypted_session"])
            client = TelegramClient(StringSession(sess), settings.api_id, settings.api_hash)
            await client.connect()
            try:
                for item in lines:
                    try:
                        inv_m = INVITE_RE.search(item)
                        usr_m = USERNAME_RE.search(item)
                        if inv_m:
                            await client(ImportChatInviteRequest(inv_m.group(1)))
                            joined += 1
                        elif usr_m:
                            handle = usr_m.group(1) or usr_m.group(2)
                            await client(JoinChannelRequest(handle))
                            joined += 1
                        else:
                            failed += 1
                        await asyncio.sleep(random.uniform(2.5, 4.5))
                    except FloodWaitError as fw:
                        if fw.seconds > 60:
                            await self.db.update_account(
                                acc["id"],
                                health_status="flood_wait",
                                flood_until=int(time.time()) + fw.seconds + 5,
                            )
                            break
                        await asyncio.sleep(fw.seconds + 2)
                    except (PeerFloodError, UserDeactivatedBanError):
                        await self.db.update_account(acc["id"], health_status="cooldown", flood_until=int(time.time()) + 21600)
                        break
                    except Exception:
                        failed += 1
            finally:
                await client.disconnect()

        return {"targets": len(lines), "joined": joined, "failed": failed}

    async def auto_join_addlists(self, user_id: int, raw_links: str) -> Dict[str, int]:
        accounts = [a for a in await self.db.list_accounts(user_id) if a.get("is_active")]
        if not accounts:
            raise RuntimeError("No active hosted accounts available. Add an account first.")

        slugs: List[str] = []
        for ln in raw_links.splitlines():
            m = ADDLIST_RE.search(ln.strip())
            if m:
                slugs.append(m.group(1))
        slugs = slugs[:6]

        joined_folders = 0
        for acc in accounts:
            sess = self.db.decrypt_session(acc["encrypted_session"])
            client = TelegramClient(StringSession(sess), settings.api_id, settings.api_hash)
            await client.connect()
            try:
                for slug in slugs:
                    try:
                        invite = await client(CheckChatlistInviteRequest(slug=slug))
                        peers = getattr(invite, "peers", [])
                        if peers:
                            await client(JoinChatlistInviteRequest(slug=slug, peers=peers))
                            joined_folders += 1
                        await asyncio.sleep(random.uniform(1.8, 3.5))
                    except FloodWaitError as fw:
                        await asyncio.sleep(min(fw.seconds + 2, 30))
                    except Exception as exc:
                        logging.warning("Addlist %s failed: %s", slug, exc)
            finally:
                await client.disconnect()

        return {"folders": len(slugs), "joined": joined_folders}

    def is_broadcast_running(self, user_id: int) -> bool:
        task = self.broadcast_tasks.get(user_id)
        return task is not None and not task.done()

    async def start_broadcast(self, user_id: int) -> None:
        if self.is_broadcast_running(user_id):
            return
        await self.db.update_user(user_id, broadcast_running=1)
        task = asyncio.create_task(self._broadcast_loop(user_id))
        self.broadcast_tasks[user_id] = task

    async def stop_broadcast(self, user_id: int) -> None:
        await self.db.update_user(user_id, broadcast_running=0)
        task = self.broadcast_tasks.pop(user_id, None)
        if task and not task.done():
            task.cancel()

    async def stop_all_broadcasts(self) -> int:
        count = len(self.broadcast_tasks)
        for uid in list(self.broadcast_tasks.keys()):
            await self.stop_broadcast(uid)
        return count

    async def _resolve_topic_id(
        self,
        client: TelegramClient,
        entity: Any,
        topic_name: str,
        topic_cache: Dict[Tuple[int, str], Optional[int]],
    ) -> Optional[int]:
        if not topic_name or topic_name.lower() == "general":
            return None
        if not getattr(entity, "forum", False):
            return None

        cache_key = (int(entity.id), topic_name.lower())
        if cache_key in topic_cache:
            return topic_cache[cache_key]

        resolved: Optional[int] = None
        try:
            req = (
                GetForumTopicsRequest(
                    peer=entity,
                    offset_date=None,
                    offset_id=0,
                    offset_topic=0,
                    limit=100,
                )
                if _FORUM_TOPICS_USES_PEER
                else GetForumTopicsRequest(  # type: ignore[call-arg]
                    channel=entity,
                    offset_date=0,
                    offset_id=0,
                    offset_topic=0,
                    limit=100,
                )
            )
            res = await client(req)
            needle = topic_name.lower()
            for t in getattr(res, "topics", []):
                title = (getattr(t, "title", "") or "").lower()
                if title == needle:
                    resolved = t.id
                    break
                if needle in title and resolved is None:
                    resolved = t.id
        except Exception:
            resolved = None

        topic_cache[cache_key] = resolved
        return resolved

    async def _broadcast_loop(self, user_id: int) -> None:
        active_clients: Dict[int, TelegramClient] = {}
        dm_replied_cache: Dict[Tuple[int, int], float] = {}
        topic_cache: Dict[Tuple[int, str], Optional[int]] = {}

        async def disconnect_all() -> None:
            for c in list(active_clients.values()):
                try:
                    await c.disconnect()
                except Exception:
                    pass
            active_clients.clear()

        try:
            while True:
                user = await self.db.get_user(user_id)
                if not user or not user.get("broadcast_running") or user.get("is_banned"):
                    await self.db.update_user(user_id, broadcast_running=0)
                    break

                if (await self.db.get_setting("maintenance_mode", "0")) == "1" and user_id not in settings.admin_ids:
                    await self.db.update_user(user_id, broadcast_running=0)
                    break

                plan = PLANS.get(user.get("plan", "mob"), PLANS["mob"])
                accounts = [a for a in await self.db.list_accounts(user_id) if a.get("is_active")]
                slots = [
                    s
                    for s in await self.db.list_ad_slots(user_id)
                    if s.get("is_set") and s.get("is_enabled", 1)
                ][: plan.max_ads]

                if not accounts or not slots:
                    await self.db.update_user(user_id, broadcast_running=0)
                    break

                target_acc_ids = {a["id"] for a in accounts[: plan.max_accounts]}
                for stale_id in list(active_clients.keys()):
                    if stale_id not in target_acc_ids:
                        try:
                            await active_clients.pop(stale_id).disconnect()
                        except Exception:
                            pass

                for acc in accounts[: plan.max_accounts]:
                    acc_id = acc["id"]
                    if acc_id in active_clients:
                        continue
                    try:
                        sess = self.db.decrypt_session(acc["encrypted_session"])
                        c = TelegramClient(StringSession(sess), settings.api_id, settings.api_hash)
                        await c.connect()
                        if not await c.is_user_authorized():
                            await self.db.update_account(acc_id, health_status="auth_expired", is_active=0)
                            await c.disconnect()
                            continue

                        @c.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
                        async def _auto_reply_handler(event, aid=acc_id):
                            try:
                                u_now = await self.db.get_user(user_id)
                                if not (u_now.get("broadcast_running") and u_now.get("auto_reply_active")):
                                    return
                                reply_body = u_now.get("auto_reply_text", "")
                                if not reply_body:
                                    return
                                sender_id = int(event.sender_id or 0)
                                now_f = time.time()
                                if now_f - dm_replied_cache.get((aid, sender_id), 0.0) < 3600:
                                    return
                                dm_replied_cache[(aid, sender_id)] = now_f
                                await asyncio.sleep(random.uniform(1.2, 2.8))
                                await event.reply(reply_body, parse_mode="html")
                            except Exception:
                                pass

                        active_clients[acc_id] = c
                    except Exception as exc:
                        await self.db.update_account(acc_id, last_error=str(exc)[:180])

                if not active_clients:
                    await self.db.update_user(user_id, broadcast_running=0)
                    break

                jitter_on = bool(user.get("jitter_enabled", 1))
                hourly_override = int(user.get("hourly_cap_override", 0) or 0)

                async def run_account(acc_row: Dict[str, Any], client: TelegramClient) -> None:
                    acc_id = acc_row["id"]
                    fresh_acc = await self.db.get_account(user_id, acc_id)
                    ok, reason = check_account_quota(fresh_acc, plan, hourly_override)
                    if not ok:
                        await self.db.add_broadcast_log(user_id, acc_id, 0, "skipped", reason)
                        return

                    try:
                        dialogs = await client.get_dialogs(limit=plan.max_groups_per_account)
                    except (AuthKeyUnregisteredError, UserDeactivatedBanError):
                        await self.db.update_account(acc_id, health_status="banned", is_active=0)
                        return
                    except Exception as exc:
                        await self.db.add_broadcast_log(user_id, acc_id, 0, "error", str(exc)[:150])
                        return

                    groups = [d for d in dialogs if d.is_group or getattr(d.entity, "megagroup", False)]
                    for dlg in groups[: plan.max_groups_per_account]:
                        u_state = await self.db.get_user(user_id)
                        if not u_state.get("broadcast_running"):
                            return

                        fresh_acc = await self.db.get_account(user_id, acc_id)
                        ok, reason = check_account_quota(fresh_acc, plan, hourly_override)
                        if not ok:
                            await self.db.add_broadcast_log(user_id, acc_id, 0, "rate_limit", reason)
                            return

                        chat_id = int(dlg.id)
                        if await self.db.is_group_cooled_down(acc_id, chat_id):
                            continue

                        for slot in slots:
                            try:
                                reply_to = await self._resolve_topic_id(
                                    client, dlg.entity, slot.get("topic", "General"), topic_cache
                                )
                                custom_delay = int(slot.get("slot_delay", 0) or 0)
                                text = slot.get("message_text") or ""
                                if slot.get("human_behaviour") and text:
                                    text = apply_human_variation(text)
                                media_path = (slot.get("media_path") or "").strip()
                                from pathlib import Path as _P
                                if media_path and _P(media_path).exists():
                                    await client.send_file(
                                        dlg.entity,
                                        media_path,
                                        caption=text or None,
                                        parse_mode="html",
                                        reply_to=reply_to,
                                    )
                                    base_d = custom_delay if custom_delay > 0 else u_state.get("send_delay", 8)
                                    wait_sec = compute_safe_delay(
                                        base_d,
                                        jitter_enabled=jitter_on,
                                        warmup_mode=bool(fresh_acc.get("warmup_mode")),
                                        min_delay=plan.min_send_delay,
                                    )
                                elif slot.get("mode") == "forward" and slot.get("source_chat_id") and slot.get("source_message_id"):
                                    await client.forward_messages(
                                        dlg.entity,
                                        slot["source_message_id"],
                                        from_peer=slot["source_chat_id"],
                                    )
                                    base_d = custom_delay if custom_delay > 0 else u_state.get("forward_delay", 240)
                                    wait_sec = compute_safe_delay(
                                        base_d,
                                        jitter_enabled=jitter_on,
                                        warmup_mode=bool(fresh_acc.get("warmup_mode")),
                                        min_delay=60,
                                    )
                                else:
                                    await client.send_message(
                                        dlg.entity,
                                        text or "-",
                                        parse_mode="html",
                                        reply_to=reply_to,
                                        link_preview=False,
                                    )
                                    base_d = custom_delay if custom_delay > 0 else u_state.get("send_delay", 8)
                                    wait_sec = compute_safe_delay(
                                        base_d,
                                        jitter_enabled=jitter_on,
                                        warmup_mode=bool(fresh_acc.get("warmup_mode")),
                                        min_delay=plan.min_send_delay,
                                    )

                                await self.db.increment_account_send(acc_id)
                                await self.db.increment_ad_send_count(user_id, slot["slot_index"])
                                await self.db.increment_user_counters(user_id, sent_delta=1)
                                await asyncio.sleep(wait_sec)

                            except FloodWaitError as fw:
                                pause = fw.seconds + 5
                                await self.db.update_account(
                                    acc_id,
                                    health_status="flood_wait",
                                    flood_until=int(time.time()) + pause,
                                    last_error=f"FloodWait {fw.seconds}s",
                                )
                                await self.db.increment_user_counters(user_id, error_delta=1)
                                await self.db.add_broadcast_log(
                                    user_id, acc_id, chat_id, "flood_wait", f"Paused {pause}s"
                                )
                                if fw.seconds > 90:
                                    return
                                await asyncio.sleep(pause)
                            except PeerFloodError:
                                await self.db.update_account(
                                    acc_id,
                                    health_status="cooldown",
                                    flood_until=int(time.time()) + 21600,
                                    last_error="PeerFlood detected (6h safety pause)",
                                )
                                await self.db.increment_user_counters(user_id, error_delta=1)
                                await self.db.add_broadcast_log(
                                    user_id, acc_id, chat_id, "peer_flood", "Paused 6h for safety"
                                )
                                return
                            except (AuthKeyUnregisteredError, UserDeactivatedBanError):
                                await self.db.update_account(
                                    acc_id, health_status="banned", is_active=0, last_error="Auth/Ban error"
                                )
                                return
                            except SlowModeWaitError as sm:
                                await self.db.set_group_cooldown(
                                    acc_id, chat_id, sm.seconds + 10, f"SlowMode {sm.seconds}s"
                                )
                                break
                            except (ChatWriteForbiddenError, ChatAdminRequiredError, ChannelPrivateError) as exc:
                                await self.db.set_group_cooldown(
                                    acc_id, chat_id, 86400, type(exc).__name__
                                )
                                break
                            except Exception as exc:
                                await self.db.increment_user_counters(user_id, error_delta=1)
                                await self.db.set_group_cooldown(acc_id, chat_id, 1800, str(exc)[:80])
                                logging.debug("Send skipped in %s: %s", dlg.name, exc)
                                break

                acc_map = {a["id"]: a for a in accounts if a["id"] in active_clients}
                await asyncio.gather(
                    *(run_account(acc_map[aid], client) for aid, client in active_clients.items() if aid in acc_map),
                    return_exceptions=True,
                )

                cycle_sec = max(60, int(user.get("cycle_interval", 300)))
                elapsed = 0
                while elapsed < cycle_sec:
                    u_chk = await self.db.get_user(user_id)
                    if not u_chk or not u_chk.get("broadcast_running"):
                        break
                    step = min(5, cycle_sec - elapsed)
                    await asyncio.sleep(step)
                    elapsed += step
        except asyncio.CancelledError:
            pass
        finally:
            await disconnect_all()
            await self.db.update_user(user_id, broadcast_running=0)
