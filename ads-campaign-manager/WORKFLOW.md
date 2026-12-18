# Flarevo Campaigns (`@flarevo`) — Full Workflow & Admin Architecture

White-label high-speed Python AdBot (`aiogram 3` + `Telethon` + `uvloop` + Bot API 9.4–10.5) with configurable `.env` branding, rich Ad Campaign Manager, interactive Admin Subscription Panel, Telegram Custom Emojis, and account safety automation.

## 1. `.env` White-Label Branding & Placeholders
- All brand labels (`BOT_NAME`, `BRAND_HANDLE`, `SUPPORT_CONTACT`, `ABOUT_URL`, `POWERED_BY_URL`, `TOS_URL`, `BIO_BRAND_LABEL`, `NAME_BRAND_SUFFIX`) and optional `FORCE_JOIN_CHATS` load dynamically from `.env`.
- Default branding is set cleanly to `@flarevo` (`Flarevo Campaigns`) with zero hardcoded third-party brand links.

## 2. Rich Ad Campaign Management (`/ads` / `Manage Ads`)
- Supports up to 10 campaign slots (`3` Free, `5` Ultra, `7` Pro, `10` Max) with:
  - **Pause / Enable Individual Ads** (`ad_pause_{slot}`) and **Bulk Enable All / Pause All** without deleting ad copy.
  - **Rename Ad** (`ad_rename_{slot}`) for readable campaign tracking.
  - **Live Chat Preview** (`ad_preview_{slot}`) and **Test to Saved Messages** (`ad_testsaved_{slot}`) via active hosted account.
  - **Duplicate Slot** (`ad_dup_{slot}`) to clone copy, topic, mode, and Human Behaviour into the next free slot.
  - **Per-Slot Delay Override** (`ad_delay_{slot}`), **Send vs Forward Mode** (`ad_mode_{slot}`), **Forum Topic Routing** (`ad_topic_{slot}` via `GetForumTopicsRequest`), and **Sent Counter** telemetry.

## 3. Admin Control Panel (`/admin` — Owners Only)
- Accessible strictly to `ADMIN_IDS` from the Dashboard button or `/admin`.
- Displays live system counts: users (Paid & Banned), tier breakdown, healthy vs flood-wait accounts, active broadcasts, and lifetime traffic.
- **Users Directory (`admin_users_{page}`) & User Inspector (`admin_user_{uid}`)**:
  - Lists users by their **Telegram Name** (`@username` + tier / banned tag) instead of bare numeric IDs.
  - Tapping a user opens their profile with **Full Name**, **Username**, **User ID**, **Account Status (Active / BANNED)**, plan, expiry, and action buttons:
    - **Add Plan** (`admin_addplan_{uid}` -> Ultra/Pro/Max 30d/90d & +30d extend)
    - **Remove Plan** (`admin_rmplan_{uid}` -> resets to Free tier & syncs branding)
    - **Ban / Unban User** (`admin_ban_{uid}` -> stops running broadcasts & blocks bot/campaign usage)
    - **Force Stop Ads** & **Sync Branding**
- **Global Controls**: Broadcast HTML announcements to all bot users (`admin_announce`), toggle **Maintenance Mode**, toggle **Force-Join**, inspect **Global Safety Logs**, and **Emergency Stop All Broadcasts**.

## 4. Universal Premium Loader, Account Safety & Automation
- **Animated Premium Loader (`premium_loader`)**: Eliminates blank waiting gaps across OTP request, OTP/2FA login, Auto-Join, Test Saved Message, Health Audit, Branding Sync, Admin Plan/Announcement actions, and Broadcast Launch using animated Telegram custom emojis and progress bars that morph cleanly into final results.
- Fernet session encryption (`SESSION_ENCRYPTION_KEY` or persisted `0600` `.key` file).
- Warmup Mode (`25/hr`, `120/day` + 1.45x delays), jittered send/forward intervals, `FloodWaitError` / `PeerFloodError` pauses, `SlowModeWaitError` & restricted group cooldowns, and automated bio/name label stripping on Pro (`God`) & Max (`Non-believer`).
