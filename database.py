"""Async SQLite persistence layer for accounts, rich ad management, safety counters, admin settings, and subscriptions."""

import os
import time
from typing import Any, Dict, List, Optional

import aiosqlite
from cryptography.fernet import Fernet

from config import PLANS, settings


def _build_cipher(raw_key: str, db_path: str) -> Fernet:
    if raw_key:
        return Fernet(raw_key.encode("utf-8"))

    key_path = f"{db_path}.key"
    if os.path.exists(key_path):
        with open(key_path, "rb") as fh:
            stored = fh.read().strip()
        if stored:
            return Fernet(stored)

    generated = Fernet.generate_key()
    try:
        with open(key_path, "wb") as fh:
            fh.write(generated)
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return Fernet(generated)


class Database:
    def __init__(self, db_path: str, encryption_key: str = ""):
        self.db_path = db_path
        self._cipher = _build_cipher(encryption_key, db_path)
        self._conn: Optional[aiosqlite.Connection] = None

    async def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        assert self._conn is not None
        async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
            cols = {row[1] for row in await cur.fetchall()}
        if column not in cols:
            await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    async def init(self) -> None:
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")

        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                full_name TEXT DEFAULT '',
                username TEXT DEFAULT '',
                is_banned INTEGER NOT NULL DEFAULT 0,
                plan TEXT NOT NULL DEFAULT 'mob',
                plan_expires_at INTEGER NOT NULL DEFAULT 0,
                subscription_active INTEGER NOT NULL DEFAULT 0,
                cycle_interval INTEGER NOT NULL DEFAULT 300,
                send_delay INTEGER NOT NULL DEFAULT 8,
                forward_delay INTEGER NOT NULL DEFAULT 240,
                broadcast_running INTEGER NOT NULL DEFAULT 0,
                auto_reply_active INTEGER NOT NULL DEFAULT 0,
                auto_reply_text TEXT DEFAULT '',
                jitter_enabled INTEGER NOT NULL DEFAULT 1,
                hourly_cap_override INTEGER NOT NULL DEFAULT 0,
                total_sent INTEGER NOT NULL DEFAULT 0,
                total_errors INTEGER NOT NULL DEFAULT 0,
                emoji_status_id TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS hosted_accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                phone TEXT NOT NULL,
                encrypted_session TEXT NOT NULL,
                username TEXT DEFAULT '',
                is_active INTEGER NOT NULL DEFAULT 1,
                health_status TEXT NOT NULL DEFAULT 'active',
                flood_until INTEGER NOT NULL DEFAULT 0,
                sent_this_hour INTEGER NOT NULL DEFAULT 0,
                hour_window_start INTEGER NOT NULL DEFAULT 0,
                sent_today INTEGER NOT NULL DEFAULT 0,
                day_window_start INTEGER NOT NULL DEFAULT 0,
                last_sent_at INTEGER NOT NULL DEFAULT 0,
                last_error TEXT DEFAULT '',
                warmup_mode INTEGER NOT NULL DEFAULT 1,
                original_bio TEXT DEFAULT '',
                original_first_name TEXT DEFAULT '',
                original_last_name TEXT DEFAULT '',
                branding_cleaned INTEGER NOT NULL DEFAULT 0,
                UNIQUE(user_id, phone)
            );

            CREATE TABLE IF NOT EXISTS ad_slots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                slot_index INTEGER NOT NULL,
                title TEXT DEFAULT '',
                mode TEXT NOT NULL DEFAULT 'send',
                message_text TEXT DEFAULT '',
                source_chat_id INTEGER,
                source_message_id INTEGER,
                topic TEXT DEFAULT 'General',
                human_behaviour INTEGER NOT NULL DEFAULT 1,
                is_set INTEGER NOT NULL DEFAULT 0,
                is_enabled INTEGER NOT NULL DEFAULT 1,
                sent_count INTEGER NOT NULL DEFAULT 0,
                slot_delay INTEGER NOT NULL DEFAULT 0,
                UNIQUE(user_id, slot_index)
            );

            CREATE TABLE IF NOT EXISTS group_cooldowns (
                account_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                cooldown_until INTEGER NOT NULL,
                reason TEXT DEFAULT '',
                PRIMARY KEY (account_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS broadcast_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                account_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                detail TEXT DEFAULT '',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bot_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )

        # Safe forward migrations for existing sqlite files
        await self._ensure_column("users", "full_name", "TEXT DEFAULT ''")
        await self._ensure_column("users", "username", "TEXT DEFAULT ''")
        await self._ensure_column("users", "is_banned", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "plan_expires_at", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "subscription_active", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "jitter_enabled", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("users", "hourly_cap_override", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "total_sent", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "total_errors", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "emoji_status_id", "TEXT DEFAULT ''")

        await self._ensure_column("hosted_accounts", "health_status", "TEXT NOT NULL DEFAULT 'active'")
        await self._ensure_column("hosted_accounts", "flood_until", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("hosted_accounts", "sent_this_hour", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("hosted_accounts", "hour_window_start", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("hosted_accounts", "sent_today", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("hosted_accounts", "day_window_start", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("hosted_accounts", "last_sent_at", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("hosted_accounts", "last_error", "TEXT DEFAULT ''")
        await self._ensure_column("hosted_accounts", "warmup_mode", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("hosted_accounts", "original_bio", "TEXT DEFAULT ''")
        await self._ensure_column("hosted_accounts", "original_first_name", "TEXT DEFAULT ''")
        await self._ensure_column("hosted_accounts", "original_last_name", "TEXT DEFAULT ''")
        await self._ensure_column("hosted_accounts", "branding_cleaned", "INTEGER NOT NULL DEFAULT 0")

        await self._ensure_column("ad_slots", "title", "TEXT DEFAULT ''")
        await self._ensure_column("ad_slots", "is_enabled", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("ad_slots", "sent_count", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("ad_slots", "slot_delay", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("ad_slots", "media_path", "TEXT DEFAULT ''")

        await self._conn.commit()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()

    def encrypt_session(self, session_str: str) -> str:
        return self._cipher.encrypt(session_str.encode("utf-8")).decode("utf-8")

    def decrypt_session(self, token: str) -> str:
        return self._cipher.decrypt(token.encode("utf-8")).decode("utf-8")

    async def get_setting(self, key: str, default: str = "") -> str:
        assert self._conn is not None
        async with self._conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return str(row["value"]) if row else default

    async def set_setting(self, key: str, value: str) -> None:
        assert self._conn is not None
        await self._conn.execute(
            "INSERT INTO bot_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self._conn.commit()

    async def ensure_user(
        self, user_id: int, full_name: str = "", username: str = ""
    ) -> Dict[str, Any]:
        assert self._conn is not None
        default_plan = "max" if user_id in settings.admin_ids else "mob"
        clean_name = (full_name or "").strip()[:120]
        clean_uname = (username or "").strip().lstrip("@")[:64]
        await self._conn.execute(
            "INSERT OR IGNORE INTO users (user_id, full_name, username, plan) VALUES (?, ?, ?, ?)",
            (user_id, clean_name, clean_uname, default_plan),
        )
        if clean_name or clean_uname:
            await self._conn.execute(
                """
                UPDATE users
                SET full_name = CASE WHEN ? != '' THEN ? ELSE full_name END,
                    username = CASE WHEN ? != '' THEN ? ELSE username END
                WHERE user_id = ?
                """,
                (clean_name, clean_name, clean_uname, clean_uname, user_id),
            )
        await self._conn.execute(
            "INSERT OR IGNORE INTO ad_slots (user_id, slot_index) VALUES (?, 1)",
            (user_id,),
        )
        await self._conn.commit()
        return await self.get_user(user_id)

    async def get_user(self, user_id: int) -> Dict[str, Any]:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
            if not row:
                return {}
            user = dict(row)

        now = int(time.time())
        exp = int(user.get("plan_expires_at", 0) or 0)
        if user.get("plan") != "mob" and exp > 0 and now > exp:
            await self.update_user(user_id, plan="mob", plan_expires_at=0, subscription_active=0)
            user["plan"] = "mob"
            user["plan_expires_at"] = 0
            user["subscription_active"] = 0
        return user

    async def update_user(self, user_id: int, **fields: Any) -> None:
        assert self._conn is not None
        allowed = {
            "full_name",
            "username",
            "is_banned",
            "plan",
            "plan_expires_at",
            "subscription_active",
            "cycle_interval",
            "send_delay",
            "forward_delay",
            "broadcast_running",
            "auto_reply_active",
            "auto_reply_text",
            "jitter_enabled",
            "hourly_cap_override",
            "total_sent",
            "total_errors",
            "emoji_status_id",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if not filtered:
            return
        cols = ", ".join(f"{k} = ?" for k in filtered.keys())
        vals = list(filtered.values()) + [user_id]
        await self._conn.execute(f"UPDATE users SET {cols} WHERE user_id = ?", vals)
        await self._conn.commit()

    async def set_user_banned(self, user_id: int, banned: bool) -> None:
        fields: Dict[str, Any] = {"is_banned": 1 if banned else 0}
        if banned:
            fields["broadcast_running"] = 0
        await self.update_user(user_id, **fields)

    async def set_user_plan(self, user_id: int, plan_key: str, duration_days: int = 30) -> None:
        if plan_key not in PLANS:
            raise ValueError(f"Unknown plan tier: {plan_key}")
        if plan_key == "mob":
            await self.update_user(user_id, plan="mob", plan_expires_at=0, subscription_active=0)
            return
        expires_at = int(time.time()) + (duration_days * 86400)
        await self.update_user(
            user_id,
            plan=plan_key,
            plan_expires_at=expires_at,
            subscription_active=1,
        )

    async def extend_user_plan(self, user_id: int, extra_days: int = 30) -> int:
        user = await self.ensure_user(user_id)
        now = int(time.time())
        cur_exp = int(user.get("plan_expires_at", 0) or 0)
        base = cur_exp if cur_exp > now else now
        new_exp = base + (extra_days * 86400)
        plan_key = user.get("plan", "mob")
        if plan_key == "mob":
            plan_key = "king"
        await self.update_user(user_id, plan=plan_key, plan_expires_at=new_exp, subscription_active=1)
        return new_exp

    async def increment_user_counters(self, user_id: int, sent_delta: int = 0, error_delta: int = 0) -> None:
        assert self._conn is not None
        await self._conn.execute(
            "UPDATE users SET total_sent = total_sent + ?, total_errors = total_errors + ? WHERE user_id = ?",
            (sent_delta, error_delta, user_id),
        )
        await self._conn.commit()

    async def list_accounts(self, user_id: int) -> List[Dict[str, Any]]:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM hosted_accounts WHERE user_id = ? ORDER BY id",
            (user_id,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_account(self, user_id: int, account_id: int) -> Dict[str, Any]:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM hosted_accounts WHERE user_id = ? AND id = ?",
            (user_id, account_id),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}

    async def add_account(
        self,
        user_id: int,
        phone: str,
        string_session: str,
        username: str = "",
        original_bio: str = "",
        original_first_name: str = "",
        original_last_name: str = "",
    ) -> None:
        assert self._conn is not None
        enc = self.encrypt_session(string_session)
        now = int(time.time())
        await self._conn.execute(
            """
            INSERT INTO hosted_accounts (
                user_id, phone, encrypted_session, username, is_active,
                health_status, flood_until, hour_window_start, day_window_start,
                warmup_mode, original_bio, original_first_name, original_last_name, branding_cleaned
            )
            VALUES (?, ?, ?, ?, 1, 'active', 0, ?, ?, 1, ?, ?, ?, 0)
            ON CONFLICT(user_id, phone) DO UPDATE SET
              encrypted_session = excluded.encrypted_session,
              username = excluded.username,
              is_active = 1,
              health_status = 'active',
              flood_until = 0,
              last_error = '',
              original_bio = CASE WHEN excluded.original_bio != '' THEN excluded.original_bio ELSE hosted_accounts.original_bio END,
              original_first_name = CASE WHEN excluded.original_first_name != '' THEN excluded.original_first_name ELSE hosted_accounts.original_first_name END,
              original_last_name = CASE WHEN excluded.original_last_name != '' THEN excluded.original_last_name ELSE hosted_accounts.original_last_name END
            """,
            (user_id, phone, enc, username, now, now, original_bio, original_first_name, original_last_name),
        )
        await self._conn.commit()

    async def update_account(self, account_id: int, **fields: Any) -> None:
        assert self._conn is not None
        allowed = {
            "is_active",
            "health_status",
            "flood_until",
            "sent_this_hour",
            "hour_window_start",
            "sent_today",
            "day_window_start",
            "last_sent_at",
            "last_error",
            "warmup_mode",
            "original_bio",
            "original_first_name",
            "original_last_name",
            "branding_cleaned",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if not filtered:
            return
        cols = ", ".join(f"{k} = ?" for k in filtered.keys())
        vals = list(filtered.values()) + [account_id]
        await self._conn.execute(f"UPDATE hosted_accounts SET {cols} WHERE id = ?", vals)
        await self._conn.commit()

    async def increment_account_send(self, account_id: int) -> None:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT sent_this_hour, hour_window_start, sent_today, day_window_start FROM hosted_accounts WHERE id = ?",
            (account_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return
        now = int(time.time())
        h_start = int(row["hour_window_start"] or 0)
        d_start = int(row["day_window_start"] or 0)
        sent_hour = int(row["sent_this_hour"] or 0)
        sent_day = int(row["sent_today"] or 0)

        if now - h_start >= 3600:
            h_start = now
            sent_hour = 0
        if now - d_start >= 86400:
            d_start = now
            sent_day = 0

        await self._conn.execute(
            """
            UPDATE hosted_accounts
            SET sent_this_hour = ?, hour_window_start = ?,
                sent_today = ?, day_window_start = ?,
                last_sent_at = ?, health_status = 'active'
            WHERE id = ?
            """,
            (sent_hour + 1, h_start, sent_day + 1, d_start, now, account_id),
        )
        await self._conn.commit()

    async def remove_account(self, user_id: int, account_id: int) -> None:
        assert self._conn is not None
        await self._conn.execute("DELETE FROM group_cooldowns WHERE account_id = ?", (account_id,))
        await self._conn.execute("DELETE FROM hosted_accounts WHERE user_id = ? AND id = ?", (user_id, account_id))
        await self._conn.commit()

    async def set_group_cooldown(
        self, account_id: int, chat_id: int, duration_sec: int, reason: str = ""
    ) -> None:
        assert self._conn is not None
        until = int(time.time()) + max(1, duration_sec)
        await self._conn.execute(
            """
            INSERT INTO group_cooldowns (account_id, chat_id, cooldown_until, reason)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(account_id, chat_id) DO UPDATE SET
              cooldown_until = excluded.cooldown_until,
              reason = excluded.reason
            """,
            (account_id, chat_id, until, reason[:120]),
        )
        await self._conn.commit()

    async def is_group_cooled_down(self, account_id: int, chat_id: int) -> bool:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT cooldown_until FROM group_cooldowns WHERE account_id = ? AND chat_id = ?",
            (account_id, chat_id),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return False
        return int(row["cooldown_until"]) > int(time.time())

    async def add_broadcast_log(
        self, user_id: int, account_id: int, chat_id: int, status: str, detail: str = ""
    ) -> None:
        assert self._conn is not None
        await self._conn.execute(
            "INSERT INTO broadcast_logs (user_id, account_id, chat_id, status, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, account_id, chat_id, status[:32], detail[:200], int(time.time())),
        )
        await self._conn.execute(
            """
            DELETE FROM broadcast_logs
            WHERE user_id = ? AND id NOT IN (
                SELECT id FROM broadcast_logs WHERE user_id = ? ORDER BY id DESC LIMIT 150
            )
            """,
            (user_id, user_id),
        )
        await self._conn.commit()

    async def list_recent_logs(self, user_id: int, limit: int = 8) -> List[Dict[str, Any]]:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM broadcast_logs WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def list_global_logs(self, limit: int = 10) -> List[Dict[str, Any]]:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM broadcast_logs ORDER BY id DESC LIMIT ?",
            (limit,),
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    # ===== RICH AD SLOT MANAGEMENT =====
    async def list_ad_slots(self, user_id: int) -> List[Dict[str, Any]]:
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT * FROM ad_slots WHERE user_id = ? ORDER BY slot_index", (user_id,)
        ) as cur:
            rows = await cur.fetchall()
            return [dict(r) for r in rows]

    async def get_ad_slot(self, user_id: int, slot_index: int) -> Dict[str, Any]:
        assert self._conn is not None
        await self._conn.execute(
            "INSERT OR IGNORE INTO ad_slots (user_id, slot_index) VALUES (?, ?)",
            (user_id, slot_index),
        )
        await self._conn.commit()
        async with self._conn.execute(
            "SELECT * FROM ad_slots WHERE user_id = ? AND slot_index = ?",
            (user_id, slot_index),
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else {}

    async def update_ad_slot(self, user_id: int, slot_index: int, **fields: Any) -> None:
        assert self._conn is not None
        await self._conn.execute(
            "INSERT OR IGNORE INTO ad_slots (user_id, slot_index) VALUES (?, ?)",
            (user_id, slot_index),
        )
        allowed = {
            "title",
            "mode",
            "message_text",
            "source_chat_id",
            "source_message_id",
            "topic",
            "human_behaviour",
            "is_set",
            "is_enabled",
            "sent_count",
            "slot_delay",
            "media_path",
        }
        filtered = {k: v for k, v in fields.items() if k in allowed}
        if not filtered:
            return
        cols = ", ".join(f"{k} = ?" for k in filtered.keys())
        vals = list(filtered.values()) + [user_id, slot_index]
        await self._conn.execute(
            f"UPDATE ad_slots SET {cols} WHERE user_id = ? AND slot_index = ?", vals
        )
        await self._conn.commit()

    async def increment_ad_send_count(self, user_id: int, slot_index: int) -> None:
        assert self._conn is not None
        await self._conn.execute(
            "UPDATE ad_slots SET sent_count = sent_count + 1 WHERE user_id = ? AND slot_index = ?",
            (user_id, slot_index),
        )
        await self._conn.commit()

    async def duplicate_ad_slot(self, user_id: int, src_slot: int, dst_slot: int) -> bool:
        src = await self.get_ad_slot(user_id, src_slot)
        if not src.get("is_set"):
            return False
        base_title = src.get("title") or f"Ad #{src_slot}"
        await self.update_ad_slot(
            user_id,
            dst_slot,
            title=f"{base_title} (Copy)"[:40],
            mode=src.get("mode", "send"),
            message_text=src.get("message_text", ""),
            source_chat_id=src.get("source_chat_id"),
            source_message_id=src.get("source_message_id"),
            topic=src.get("topic", "General"),
            human_behaviour=src.get("human_behaviour", 1),
            is_set=1,
            is_enabled=1,
            slot_delay=src.get("slot_delay", 0),
        )
        return True

    async def clear_ad_slot(self, user_id: int, slot_index: int) -> None:
        await self.update_ad_slot(
            user_id,
            slot_index,
            title="",
            mode="send",
            message_text="",
            source_chat_id=None,
            source_message_id=None,
            topic="General",
            is_set=0,
            is_enabled=1,
            slot_delay=0,
        )

    # ===== ADMIN TELEMETRY & USER DIRECTORY =====
    async def get_admin_summary(self) -> Dict[str, Any]:
        assert self._conn is not None
        async with self._conn.execute(
            """
            SELECT
                COUNT(*) AS total_users,
                SUM(CASE WHEN plan != 'mob' THEN 1 ELSE 0 END) AS paid_users,
                SUM(CASE WHEN is_banned = 1 THEN 1 ELSE 0 END) AS banned_users,
                SUM(CASE WHEN broadcast_running = 1 THEN 1 ELSE 0 END) AS running_users,
                COALESCE(SUM(total_sent), 0) AS total_sent,
                COALESCE(SUM(total_errors), 0) AS total_errors
            FROM users
            """
        ) as cur:
            u_row = dict(await cur.fetchone())

        async with self._conn.execute(
            """
            SELECT
                COUNT(*) AS total_accounts,
                SUM(CASE WHEN is_active = 1 AND health_status = 'active' THEN 1 ELSE 0 END) AS healthy_accounts,
                SUM(CASE WHEN health_status IN ('flood_wait', 'cooldown') THEN 1 ELSE 0 END) AS flood_accounts
            FROM hosted_accounts
            """
        ) as cur:
            a_row = dict(await cur.fetchone())

        plan_counts: Dict[str, int] = {k: 0 for k in PLANS.keys()}
        async with self._conn.execute("SELECT plan, COUNT(*) AS cnt FROM users GROUP BY plan") as cur:
            for row in await cur.fetchall():
                plan_counts[row["plan"]] = int(row["cnt"])

        return {**u_row, **a_row, "plan_counts": plan_counts}

    async def list_users_paginated(self, offset: int = 0, limit: int = 8) -> List[Dict[str, Any]]:
        assert self._conn is not None
        async with self._conn.execute(
            """
            SELECT
                u.*,
                (SELECT COUNT(*) FROM hosted_accounts h WHERE h.user_id = u.user_id) AS account_count,
                (SELECT COUNT(*) FROM ad_slots a WHERE a.user_id = u.user_id AND a.is_set = 1) AS ad_count
            FROM users u
            ORDER BY CASE WHEN u.plan != 'mob' THEN 0 ELSE 1 END, u.total_sent DESC, u.user_id DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def list_all_user_ids(self) -> List[int]:
        assert self._conn is not None
        async with self._conn.execute("SELECT user_id FROM users ORDER BY user_id") as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]
