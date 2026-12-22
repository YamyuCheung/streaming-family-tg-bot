# 🐣 Step-by-Step Beginner Deployment & Usage Guide

[🇨🇳 中文保姆级教程](小白保姆级部署教程.md) | **🇺🇸 English Beginner Guide**

> Even if you have **never used Linux, Docker, or a command line before**, you can follow this guide click-by-click and have your bot running 24/7 in **under 10 minutes**.

---

## 0. What You Need Before Starting

1. **A small Linux VPS** that can reach Telegram
   - Minimum specs: **1 vCPU, 512 MB RAM** (the bot uses only ~20 MB RAM).
   - Recommended OS: **Debian 12/13** or **Ubuntu 22.04/24.04**.
2. **Your Telegram account** (to act as the bot owner/admin).
3. **The email inbox registered to your Netflix and/or Disney+ account** (GMX, Gmail, iCloud, Outlook, QQ Mail, or any standard IMAP provider).

---

## 1. Create Your Telegram Bot (~2 Minutes)

### 1.1 Get Your Bot Token
1. Open Telegram, search for **`@BotFather`** (look for the official blue checkmark), and tap **`Start`**.
2. Send `/newbot`.
3. Enter a display name (anything you like, e.g., `My Family Stream Bot`).
4. Enter a unique username ending in `bot` (e.g., `my_stream_helper_2026_bot`).
5. Copy the token BotFather gives you (looks like `1234567890:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`).
   - Save this as **`TG_BOT_TOKEN`** — keep it private!

### 1.2 Disable "Group Privacy" (⚠️ Crucial — Most Common Mistake!)
If Group Privacy stays enabled, the bot cannot see payment screenshots sent in your group or auto-recognize members.

1. In `@BotFather`, send `/mybots`.
2. Select your new bot -> **`Bot Settings`** -> **`Group Privacy`** -> **`Turn off`**.
3. Confirm you see: **`Success! The new status is: DISABLED`**.

### 1.3 Find Your Numeric Telegram User ID
1. Search for **`@userinfobot`** in Telegram and tap **`Start`**.
2. Copy the pure digits next to **`Id:`** (e.g., `123456789`).
3. Save this as **`TG_OWNER_CHAT_ID`** — only this ID can run owner/admin commands.

### 1.4 Add the Bot to Your Group(s) as Admin
1. Open your Netflix group (and Disney+ group if you have one) and add your `@xxx_bot`.
2. Open **Group Info -> Edit -> Administrators -> Add Admin -> select your bot**.
3. Enable:
   - ✅ **Pin Messages** (required for auto-pinning QR payment notices and the Disney+ claim card)
   - ✅ **Ban Users** (optional — only needed if you want automatic removal after expiry)
4. Tap **Save**.
5. Finally, open a private chat with your own bot and tap **`Start`** so it can send you private alerts and approval cards.

---

## 2. Get Your Email IMAP Password

> The bot connects to your inbox in **read-only mode** via IMAP — it never deletes or modifies emails.

### Option A: GMX Mail
1. Sign in at [gmx.com](https://www.gmx.com) on desktop.
2. Click the gear icon **`Settings`** (bottom-left) -> **`POP3 / IMAP`**.
3. Check **`Send and receive emails via external program`** -> click **`Save`**.
4. Use `imap.gmx.com` (port `993`) and your GMX password.

### Option B: Gmail (Most common for Disney+ / Netflix)
> ⚠️ Do **NOT** use your normal Gmail password — Google requires a 16-character **App Password**.

1. Go to [Google Account Security](https://myaccount.google.com/security) and make sure **2-Step Verification** is turned on.
2. Open [App Passwords](https://myaccount.google.com/apppasswords) (or search "App passwords" in the top search bar).
3. Enter a name like `tgbot` and click **Create**.
4. Copy the 16-letter password (remove spaces or paste directly), and use `imap.gmail.com` (port `993`).

### Option C: iCloud Mail (`@icloud.com`)
> ⚠️ Do **NOT** use your Apple ID password — Apple requires an **App-Specific Password**.

1. Sign in at [account.apple.com](https://account.apple.com).
2. Open **Sign-In and Security -> App-Specific Passwords -> Generate an app-specific password**.
3. Copy the `xxxx-xxxx-xxxx-xxxx` password and use `imap.mail.me.com` (port `993`).

### Option D: Outlook / Hotmail
- Host: `outlook.office365.com`, Port: `993`. Enable IMAP in account settings and use your App Password if 2FA is enabled.

---

## 3. Connect to Your Server & Install (~3 Minutes)

### 3.1 SSH into Your VPS
- **macOS / Linux**: Open Terminal and run `ssh root@YOUR_SERVER_IP`.
- **Windows**: Open PowerShell (or Termius) and run `ssh root@YOUR_SERVER_IP`.

### 3.2 Choose Docker Compose or Linux `systemd`

#### Path 1: Linux `systemd` (Lightest, ~20 MB RAM)
```bash
apt-get update -qq && apt-get install -y -qq git python3 && \
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git /opt/streaming-family-tg-bot-src && \
cd /opt/streaming-family-tg-bot-src && \
NONINTERACTIVE=1 bash install.sh
```
Now edit `/etc/netflix-tg-bot/env`:
```bash
nano /etc/netflix-tg-bot/env
```
Fill in:
- `TG_BOT_TOKEN=...`
- `TG_OWNER_CHAT_ID=...`
- `CAR1_IMAP_HOST`, `CAR1_IMAP_EMAIL`, `CAR1_IMAP_PASSWORD` *(for Netflix Group 1)*
- *(Optional)* `CAR2_IMAP_*` *(for Netflix Group 2)* and `DISNEY_IMAP_*` + `DISNEY_ALLOWED_COUNTRY` *(for Disney+)*

Save in `nano`: press **`Ctrl + O`**, press **`Enter`**, then press **`Ctrl + X`**.

Start the service and verify it's running:
```bash
systemctl restart netflix-tg-bot
systemctl status netflix-tg-bot
```
When you see **`Active: active (running)`**, your bot is live!

#### Path 2: Docker Compose
```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot
cp env.example env
chmod 600 env
nano env   # Fill in TG_BOT_TOKEN, TG_OWNER_CHAT_ID & IMAP credentials
mkdir -p data
docker compose up -d --build
docker compose logs -f
```

> *(If you downloaded the `.zip` archive from GitHub Releases instead of `git clone`, run `unzip streaming-family-tg-bot-v3.2.0.zip && cd streaming-family-tg-bot` first.)*

---

## 4. Finish Setup Inside Telegram (~3 Minutes)

1. **Bind your Netflix group**:
   - In your Netflix Group 1, send: `/bindgroup 1`
   - *(If you have Group 2, send `/bindgroup 2` in Group 2.)*
2. **Check mailbox connectivity**:
   - DM your bot: `/status`
   - Confirm active IMAP channels say **`connected`**.
3. **Register group seats** (pick whichever is easier):
   - **Self-claim (easiest)**:
     - DM your bot `/setseat 1:1 owner Host` (if you keep Seat 1 yourself) and `/setexpire 1:2 2027-03-31` (for Seats 2–5).
     - Ask members to type `/bind` in the group and tap their seat; you tap **`✅ Confirm`** in DM.
   - **Direct owner entry**:
     - DM your bot: `/setseat 1:2 @alice Alice 2027-03-31`
     - For a member **without an `@username`**, simply **reply to any message they sent in the group** with `/bindid 2` (their seat number).
4. **Store Netflix password (DM only, optional)**:
   - DM your bot: `/setpass 1 YourPasswordHere`
   - Active members can DM `/my` to view the email, password, and PIN privately (never shown in groups).
5. **Upload your payment QR image (optional)**:
   - Upload your QR image to `/var/lib/netflix-tg-bot/pay_qr.jpg` (or `./data/pay_qr.jpg` for Docker).
   - Preview it with `/sendqr 1`, or send and pin it to the group with `/sendqr 1 group`.
6. **Bind Disney+ group (if enabled)**:
   - In your Disney+ group, send `/binddisney`, then send `/disneycard` to post and pin the one-click OTP claim card.

---

## 5. Everyday Maintenance Commands (Copy & Paste)

| Task | Command (`systemd`) |
| --- | --- |
| View live logs (`Ctrl+C` to exit) | `sudo journalctl -u netflix-tg-bot -f` |
| Edit configuration | `sudo nano /etc/netflix-tg-bot/env && sudo systemctl restart netflix-tg-bot` |
| Restart bot | `sudo systemctl restart netflix-tg-bot` |
| Update to latest version (keeps data) | `cd /opt/streaming-family-tg-bot-src && git pull && NONINTERACTIVE=1 bash install.sh && systemctl restart netflix-tg-bot` |
| Backup config & SQLite database | `tar -czf /root/bot-backup.tar.gz /etc/netflix-tg-bot /var/lib/netflix-tg-bot` |
| Uninstall completely | `sudo systemctl disable --now netflix-tg-bot && sudo rm -rf /etc/systemd/system/netflix-tg-bot.service /opt/netflix-tg-bot /etc/netflix-tg-bot /var/lib/netflix-tg-bot && sudo systemctl daemon-reload` |

---

## 6. Top 5 Beginner Troubleshooting Tips

1. **Bot ignores `/bindgroup 1` in group**: Make sure you sent it from the exact numeric ID set in `TG_OWNER_CHAT_ID`, and check `journalctl -u netflix-tg-bot -n 30` for token typos.
2. **Bot doesn't detect payment screenshots in group**: Make sure **`Group Privacy` is `Turn off`** in `@BotFather` (then remove and re-add the bot to the group). Also note group screenshots trigger within 20 days of expiry or when the caption includes payment keywords/prices; DMs always trigger.
3. **`/status` shows `auth_error`**: Gmail and iCloud require an **App Password**, not your normal account password. GMX requires enabling POP3/IMAP in web settings first.
4. **Want reminders only (no automatic kicking)**: DM `/autokick 1 off` to disable auto-removal for Group 1.
5. **Want to change prices or grace days without SSH**: DM `/setprice 1 48` or `/setgrace 1 5` — takes effect immediately!
