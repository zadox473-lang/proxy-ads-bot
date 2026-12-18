"""Comprehensive automated workflow, Admin User Inspector, Ban/Plan controls, premium_loader, and safety tests."""

import asyncio
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock

from bot_api_extensions import icon_button, premium_loader
from config import PLANS, emoji_id, settings, tg_emoji
from database import Database
from handlers import (
    _render_accounts_menu,
    _render_admin_panel,
    _render_admin_user_detail,
    _render_admin_users,
    _render_premium_menu,
    _render_safety_menu,
    build_dashboard_payload,
    cb_ad_bulk_toggle,
    cb_ad_delay_cycle,
    cb_ad_duplicate,
    cb_ad_open_slot,
    cb_ad_pause_toggle,
    cb_admin_add_plan_menu,
    cb_admin_ban_toggle,
    cb_admin_extend_plan,
    cb_admin_panel,
    cb_admin_rm_plan,
    cb_admin_set_plan,
    cb_admin_toggle_maint,
    cb_apply_send_delay,
    cb_safety_toggle_jitter,
    cb_start_broadcast,
    is_banned_blocked,
    msg_receive_phone,
    render_ad_slot,
    render_ad_slots_overview,
    sync_tg_user,
)
from worker import (
    ADDLIST_RE,
    INVITE_RE,
    USERNAME_RE,
    UserbotEngine,
    apply_human_variation,
    check_account_quota,
    compute_desired_profile,
    compute_safe_delay,
)


def _mock_cb(uid: int, data: str):
    cb = MagicMock()
    cb.from_user.id = uid
    cb.from_user.full_name = f"User {uid}"
    cb.from_user.username = f"user_{uid}"
    cb.data = data
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.answer = AsyncMock()
    return cb


def _mock_bot():
    bot = MagicMock()
    loader_msg = MagicMock()
    loader_msg.edit_text = AsyncMock()
    loader_msg.delete = AsyncMock()
    bot.send_message = AsyncMock(return_value=loader_msg)
    bot.send_chat_action = AsyncMock()
    bot.token = "12345:TEST_TOKEN"
    return bot, loader_msg


class TestFlarevoBotWorkflow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db = Database(self.tmp.name)
        await self.db.init()
        self.worker = UserbotEngine(self.db)

    async def asyncTearDown(self):
        await self.db.close()
        for path in (
            self.tmp.name,
            f"{self.tmp.name}.key",
            f"{self.tmp.name}-wal",
            f"{self.tmp.name}-shm",
        ):
            if os.path.exists(path):
                os.unlink(path)

    async def test_branding_defaults_and_key_persistence(self):
        self.assertEqual(settings.brand_handle, "@flarevo")
        self.assertNotIn("tecxo", settings.bio_brand_label.lower())

        await self.db.ensure_user(8740135346, full_name="Owner One", username="ownerone")
        sample_sess = "1BQAN_PERSISTENT_KEY_ROUNDTRIP"
        await self.db.add_account(
            8740135346,
            "+919193558616",
            sample_sess,
            "@testuser",
            original_bio="Founder",
            original_first_name="Alex",
            original_last_name="K",
        )
        await self.db.close()

        self.db = Database(self.tmp.name)
        await self.db.init()
        accounts = await self.db.list_accounts(8740135346)
        self.assertEqual(len(accounts), 1)
        self.assertEqual(self.db.decrypt_session(accounts[0]["encrypted_session"]), sample_sess)

    async def test_rich_ad_management_pause_duplicate_delay(self):
        uid = 5001
        await self.db.ensure_user(uid)
        await self.db.set_user_plan(uid, "king", duration_days=30)
        await self.db.update_ad_slot(
            uid,
            1,
            title="Main OTC",
            mode="send",
            message_text="<b>Hello</b> {World|All}",
            topic="OTC",
            is_set=1,
        )

        # Pause & Enable toggle
        await cb_ad_pause_toggle(_mock_cb(uid, "ad_pause_1"), self.db)
        slot1 = await self.db.get_ad_slot(uid, 1)
        self.assertEqual(slot1["is_enabled"], 0)

        await cb_ad_bulk_toggle(_mock_cb(uid, "ad_enable_all"), self.db)
        slot1 = await self.db.get_ad_slot(uid, 1)
        self.assertEqual(slot1["is_enabled"], 1)

        # Cycle per-slot delay override
        await cb_ad_delay_cycle(_mock_cb(uid, "ad_delay_1"), self.db)
        slot1 = await self.db.get_ad_slot(uid, 1)
        self.assertEqual(slot1["slot_delay"], 10)

        # Duplicate Slot 1 -> next free slot (Slot 2)
        await cb_ad_duplicate(_mock_cb(uid, "ad_dup_1"), self.db)
        slot2 = await self.db.get_ad_slot(uid, 2)
        self.assertEqual(slot2["is_set"], 1)
        self.assertEqual(slot2["topic"], "OTC")
        self.assertIn("Copy", slot2["title"])

        slot_txt, slot_kb = await render_ad_slot(self.db, uid, 1)
        self.assertIn("Main OTC", slot_txt)
        cbs = [b.callback_data for row in slot_kb.inline_keyboard for b in row]
        self.assertIn("ad_preview_1", cbs)
        self.assertIn("ad_testsaved_1", cbs)
        self.assertIn("ad_dup_1", cbs)

        overview_txt, _ = await render_ad_slots_overview(self.db, uid)
        self.assertIn("Slots available: 5", overview_txt)

    async def test_admin_panel_user_names_plans_and_ban_unban(self):
        admin_uid = settings.admin_ids[0] if settings.admin_ids else 8740135346
        non_admin_uid = 999999111
        await self.db.ensure_user(admin_uid, full_name="Admin Boss", username="adminboss")

        tg_user = MagicMock()
        tg_user.id = non_admin_uid
        tg_user.full_name = "Alice Carter"
        tg_user.username = "alicecarter"
        await sync_tg_user(self.db, tg_user)

        bot, _ = _mock_bot()

        # Non-admin blocked from Admin Panel
        cb_deny = _mock_cb(non_admin_uid, "admin_panel")
        state = MagicMock()
        state.clear = AsyncMock()
        await cb_admin_panel(cb_deny, self.db, self.worker, state)
        self.assertIn("Admin access required", cb_deny.answer.call_args.args[0])

        # Users list shows Names on inline buttons instead of bare IDs
        au_txt, au_kb = await _render_admin_users(self.db, 0)
        btn_texts = [b.text for row in au_kb.inline_keyboard for b in row]
        self.assertIn("Alice Carter", au_txt)
        self.assertTrue(any("Alice Carter" in t for t in btn_texts))

        # Tap Add Plan menu -> Set Plan -> Extend Plan -> Remove Plan
        cb_add_menu = _mock_cb(admin_uid, f"admin_addplan_{non_admin_uid}")
        await cb_admin_add_plan_menu(cb_add_menu, self.db)
        add_cbs = [
            b.callback_data
            for row in cb_add_menu.message.edit_text.call_args.kwargs["reply_markup"].inline_keyboard
            for b in row
        ]
        self.assertIn(f"admin_setplan_{non_admin_uid}_god_30", add_cbs)

        await cb_admin_set_plan(
            _mock_cb(admin_uid, f"admin_setplan_{non_admin_uid}_god_30"),
            bot,
            self.db,
            self.worker,
        )
        u = await self.db.get_user(non_admin_uid)
        self.assertEqual(u["plan"], "god")
        self.assertGreater(u["plan_expires_at"], int(time.time()) + 28 * 86400)

        prev_exp = u["plan_expires_at"]
        await cb_admin_extend_plan(_mock_cb(admin_uid, f"admin_extend_{non_admin_uid}_30"), self.db)
        u2 = await self.db.get_user(non_admin_uid)
        self.assertGreaterEqual(u2["plan_expires_at"], prev_exp + 29 * 86400)

        # User Inspector displays Full Name, Username, Status, Add Plan, Remove Plan, Ban User
        aud_txt, aud_kb = await _render_admin_user_detail(self.db, non_admin_uid)
        aud_cbs = [b.callback_data for row in aud_kb.inline_keyboard for b in row]
        self.assertIn("Alice Carter", aud_txt)
        self.assertIn("@alicecarter", aud_txt)
        self.assertIn("Active", aud_txt)
        self.assertIn("Pro (God)", aud_txt)
        self.assertIn(f"admin_addplan_{non_admin_uid}", aud_cbs)
        self.assertIn(f"admin_rmplan_{non_admin_uid}", aud_cbs)
        self.assertIn(f"admin_ban_{non_admin_uid}", aud_cbs)

        # Remove Plan resets to Free tier
        cb_rm = _mock_cb(admin_uid, f"admin_rmplan_{non_admin_uid}")
        await cb_admin_rm_plan(cb_rm, bot, self.db, self.worker)
        u3 = await self.db.get_user(non_admin_uid)
        self.assertEqual(u3["plan"], "mob")
        self.assertEqual(u3["plan_expires_at"], 0)

        # Ban & Unban toggle + enforcement
        await cb_admin_ban_toggle(_mock_cb(admin_uid, f"admin_ban_{non_admin_uid}"), self.db, self.worker)
        self.assertTrue(await is_banned_blocked(self.db, non_admin_uid))
        cb_start_denied = _mock_cb(non_admin_uid, "start_broadcast")
        await cb_start_broadcast(cb_start_denied, bot, self.db, self.worker, state)
        self.assertIn("banned", cb_start_denied.answer.call_args.args[0].lower())

        aud_banned_txt, aud_banned_kb = await _render_admin_user_detail(self.db, non_admin_uid)
        self.assertIn("BANNED", aud_banned_txt)
        banned_labels = [b.text for row in aud_banned_kb.inline_keyboard for b in row]
        self.assertIn("Unban User", banned_labels)

        await cb_admin_ban_toggle(_mock_cb(admin_uid, f"admin_ban_{non_admin_uid}"), self.db, self.worker)
        self.assertFalse(await is_banned_blocked(self.db, non_admin_uid))

        # Toggle maintenance mode on/off
        await cb_admin_toggle_maint(_mock_cb(admin_uid, "admin_toggle_maint"), self.db, self.worker)
        self.assertEqual(await self.db.get_setting("maintenance_mode"), "1")
        await cb_admin_toggle_maint(_mock_cb(admin_uid, "admin_toggle_maint"), self.db, self.worker)
        self.assertEqual(await self.db.get_setting("maintenance_mode"), "0")

        ap_txt, _ = await _render_admin_panel(self.db, self.worker)
        self.assertIn(settings.brand_handle, ap_txt)

    async def test_universal_premium_loader_and_otp_morph(self):
        bot, loader_msg = _mock_bot()

        # Verify direct premium_loader animation & morphing
        async with premium_loader(
            bot,
            12345,
            "Syncing Resources...",
            ["Step 1", "Step 2"],
        ) as loader:
            await asyncio.sleep(0.05)
            await loader.finish("<b>Done!</b>")

        bot.send_chat_action.assert_awaited()
        first_html = bot.send_message.call_args.args[1]
        self.assertIn("<tg-emoji emoji-id=", first_html)
        self.assertIn("Syncing Resources...", first_html)
        self.assertIn("▰▰▱▱▱▱", first_html)
        loader_msg.edit_text.assert_awaited()
        self.assertEqual(loader_msg.edit_text.call_args.args[0], "<b>Done!</b>")

        # Verify OTP flow uses animated premium_loader and morphs into OTP Sent card
        bot2, loader_msg2 = _mock_bot()
        self.worker.start_account_login = AsyncMock(return_value=None)
        msg = MagicMock()
        msg.chat.id = 777
        msg.from_user.id = 777
        msg.text = "+919193558616"
        state = MagicMock()
        state.set_state = AsyncMock()
        state.clear = AsyncMock()

        await msg_receive_phone(msg, bot2, self.worker, state)
        self.worker.start_account_login.assert_awaited_once_with(777, "+919193558616")
        otp_sent_html = loader_msg2.edit_text.call_args.args[0]
        self.assertIn("OTP Sent!", otp_sent_html)

    async def test_plan_upgrade_expiry_and_branding_automation(self):
        uid = 42
        await self.db.ensure_user(uid)

        cb = _mock_cb(uid, "ad_open_4")
        state = MagicMock()
        state.clear = AsyncMock()
        await cb_ad_open_slot(cb, self.db, state)
        self.assertIn("Upgrade plan", cb.answer.call_args.args[0])

        await self.db.set_user_plan(uid, "max", duration_days=30)
        await self.db.update_user(uid, plan_expires_at=int(time.time()) - 10)
        user_after = await self.db.get_user(uid)
        self.assertEqual(user_after["plan"], "mob")

        # Automated bio/name branding rules using @flarevo
        _, l1, b1 = compute_desired_profile(
            PLANS["mob"], "Alex", "| @flarevo", "Founder", "Alex", "", "Founder"
        )
        self.assertIn("AdBot by @flarevo", b1)

        _, l2, b2 = compute_desired_profile(
            PLANS["god"],
            "Alex",
            "| @flarevo",
            "Founder | AdBot by @flarevo",
            "Alex",
            "| @flarevo",
            "Founder",
        )
        self.assertEqual(b2, "Founder")
        self.assertEqual(l2, "| @flarevo")

        f3, l3, b3 = compute_desired_profile(
            PLANS["max"],
            "Alex [AdBot]",
            "| @flarevo",
            "Founder | AdBot by @flarevo",
            "Alex",
            "",
            "Founder",
        )
        self.assertEqual(f3, "Alex")
        self.assertEqual(l3, "")
        self.assertEqual(b3, "Founder")

    async def test_safety_rate_limits_ui_and_parsers(self):
        now = int(time.time())
        ok, _ = check_account_quota(
            {
                "is_active": 1,
                "health_status": "active",
                "warmup_mode": 1,
                "sent_this_hour": 24,
                "hour_window_start": now,
                "sent_today": 24,
                "day_window_start": now,
            },
            PLANS["god"],
            now_ts=now,
        )
        self.assertTrue(ok)
        blocked, _ = check_account_quota(
            {
                "is_active": 1,
                "health_status": "active",
                "warmup_mode": 1,
                "sent_this_hour": 25,
                "hour_window_start": now,
                "sent_today": 25,
                "day_window_start": now,
            },
            PLANS["god"],
            now_ts=now,
        )
        self.assertFalse(blocked)

        self.assertEqual(compute_safe_delay(2, jitter_enabled=False, warmup_mode=True, min_delay=8), 11.6)

        uid = 999
        await self.db.ensure_user(uid)
        await self.db.add_account(uid, "+919193558616", "SESS_999", "@demo")
        dash_text, _ = await build_dashboard_payload(self.db, uid, self.worker)
        self.assertIn("<tg-emoji emoji-id=", dash_text)
        self.assertIn("@flarevo", dash_text)
        self.assertNotIn("tecxo", dash_text.lower())

        await cb_apply_send_delay(_mock_cb(uid, "set_senddelay_5"), self.db)
        self.assertEqual((await self.db.get_user(uid))["send_delay"], 8)
        await cb_safety_toggle_jitter(_mock_cb(uid, "safety_toggle_jitter"), self.db)
        self.assertEqual((await self.db.get_user(uid))["jitter_enabled"], 0)

        s_text, _ = await _render_safety_menu(self.db, uid)
        a_text, _ = await _render_accounts_menu(self.db, uid)
        p_text, _ = await _render_premium_menu(self.db, uid)
        self.assertIn("<tg-emoji", s_text)
        self.assertIn("<tg-emoji", a_text)
        self.assertIn("<tg-emoji", p_text)

        varied = apply_human_variation(f"{tg_emoji('rocket')} {{Hi|Hello}} @flarevo")
        self.assertIn('<tg-emoji emoji-id="6041705726206808304">🚀</tg-emoji>', varied)
        btn = icon_button(
            "Run Ads",
            callback_data="start_broadcast",
            custom_emoji_id=emoji_id("rocket"),
            style="success",
        )
        self.assertEqual(btn.text, "Run Ads")
        self.assertTrue(INVITE_RE.search("https://t.me/+abc123"))
        self.assertTrue(ADDLIST_RE.search("https://t.me/addlist/abc123XYZ"))
        self.assertTrue(USERNAME_RE.search("@flarevo"))


if __name__ == "__main__":
    unittest.main()
