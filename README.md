# proxy-ads-bot
========================================
  Flarevo Campaigns (@flarevo) AdBot
========================================

Quick Start:
1. Review `.env` (already pre-filled with your BOT_TOKEN, TG_API_ID, TG_API_HASH, and ADMIN_IDS; customize BOT_NAME, BRAND_HANDLE, SUPPORT_CONTACT, FORCE_JOIN_CHATS, and URLs as needed).
2. Install Python dependencies (Python 3.10+ / 3.11+ recommended):
     pip install -r requirements.txt
3. Run tests (optional):
     python -m unittest discover -p "test_*.py" -v
4. Start the bot:
     python bot.py

Owner Commands:
  /admin   - Open Admin Control Panel (Subscriptions, Users, Announcements, Safety Logs, Maintenance)
  /grant   - Quick subscription command: /grant <user_id> <mob|king|god|max> [days]
  /ads     - Open Ad Campaign Manager
  /safety  - Account Safety, Rate Limits & Warmup Shield
