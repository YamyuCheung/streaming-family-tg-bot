# 🎬 Streaming Family TG Bot

> **Self-hosted Netflix & Disney+ Family/Group Subscription Manager, IMAP OTP Router & Account Security Bot for Telegram**
> Pure Python 3 Standard Library (**Zero pip dependencies** · Single-file SQLite · ~20 MB RAM · Docker & systemd Ready)

**🇺🇸 English** | [🇨🇳 简体中文](README.zh-CN.md)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/Dependencies-Zero%20pip%20(Stdlib)-2EA44F)
![Storage](https://img.shields.io/badge/Database-SQLite3-003B57?logo=sqlite&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-Ready-2496ED?logo=docker&logoColor=white)
![License](https://img.shields.io/badge/License-MIT-yellow)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20Me-FF5E5B?logo=ko-fi&logoColor=white)](https://ko-fi.com/yamyucheung)

> **🐣 New to Linux or self-hosting?**
> Follow our zero-jargon walkthrough: 👉 **[Step-by-Step Beginner Deployment Guide (English)](docs/BEGINNER_GUIDE.md)** (or **[新手小白零基础保姆级部署教程](docs/小白保姆级部署教程.md)** in Chinese).

> **⚠️ Disclaimer**
>
> This project is an open-source self-hosted automation tool designed for **private family/household subscription management, email one-time verification code delivery, renewal reminders, and account-security alerts**. It is provided strictly for educational and personal compliant use. Users are responsible for complying with the Terms of Use of Netflix, Disney+, and any related platforms, as well as all applicable local laws.
>
> *(Note: Full documentation, setup guides, Docker/systemd templates, and `env.example` are available in both English and Chinese. In-chat Telegram bot replies are currently in Chinese.)*

---

## Architecture Overview

```mermaid
flowchart LR
    subgraph IMAP["Independent IMAP Channels (Enable Only What You Need)"]
        M1["Netflix Group 1 Mailbox<br/>GMX / Gmail / Outlook / etc."]
        M2["Netflix Group 2 Mailbox<br/>iCloud / Gmail / etc."]
        M3["Disney+ Mailbox<br/>Gmail / etc."]
    end

    subgraph CORE["Bot Core (bot.py + carpool.py · Zero Dependencies)"]
        CLF["Email Classifier & Anti-Takeover Guard"]
        SCH["Daily Scheduler<br/>T-20 Pin / T-7~0 Reminders / Grace Period"]
        PAY["Payment Proof Approval<br/>1-Click Admin Buttons / Optional OCR+API"]
        DB[("SQLite<br/>carpool.db")]
    end

    subgraph TG["Telegram Groups & Owner DM"]
        G1["Netflix Group 1"]
        G2["Netflix Group 2"]
        GD["Disney+ Group<br/>Real-Name /code & Region Audit"]
        OWN["Owner Private DM<br/>Security Alerts / Household Requests / Approvals"]
    end

    M1 & M2 --> CLF
    M3 --> CLF
    CLF -- "Sign-in & Temporary Access Codes" --> G1 & G2
    CLF -- "Household Updates / Security Alerts / Blocked MyDisney OTPs" --> OWN
    CLF -- "Real-Name /code Claim & Region Check" --> GD
    SCH --> G1 & G2 & OWN
    PAY <--> OWN
    CLF & SCH & PAY <--> DB
```

---

## Key Features

### 1. Netflix Verification Code Routing & Anti-Kick Protection (Multi-Group IMAP)
- **Temporary Access / Sign-in Codes**: Automatically parses 4-digit codes, requesting device details, and direct action links, forwarding them cleanly to the matching group.
- **Household Update Isolation**: Netflix "Update Household" emails are routed **exclusively to the owner's DM** (with an inline button) so group members cannot accidentally kick each other.
- **Account Security Alerts**: Password/email/plan/payment-change emails are intercepted and sent privately to the owner only.
- **True Multi-Group Isolation**: Run 1, 2, or more Netflix groups independently — each with its own Telegram group, quarterly price (including promotional-to-regular tiered transition pricing), grace period (1–30 days), payment instructions, and credential vault.

### 2. Automated Seat Management, Live-Updating Pinned Notices & Renewals
- **Smart Non-Spammy Reminders** (daily at 10:00 local time):
  - `T-20`: Posts your payment QR code (plus an optional example screenshot) and **auto-pins** it; every time a member renews, the pinned caption **updates live in-place**, and automatically unpins once everyone is settled.
  - `T-7 / T-3 / T-1 / T-0`: Reminds only unpaid members; prefers private DM for members who started the bot and only mentions un-DMable members in the group.
  - **Configurable Grace Periods**: Supports 1–30 day grace periods with gentle grace reminders and optional auto-removal at `T+grace_days 12:00` (toggle anytime with `/autokick <group_id> on|off`; owner seats are permanently protected).
- **Username-less Member Recognition**: Automatically matches members without a Telegram `@username` via display-name hints or owner reply `/bindid`, enabling clickable `tg://user` mentions.
- **Payment Screenshot Workflow**:
  - **Built-in 1-Click Manual Approval**: Members send payment screenshots in group or DM -> forwarded to owner DM with `[✅ Approve 1 Quarter]`, `[✅ Approve 2 Quarters]`, and `[❌ Ignore]` buttons.
  - **Optional Alipay OCR Auto-Verification**: Plug in your own read-only Alipay order verification API + local Tesseract OCR for 6-gate anti-fraud automatic renewal (paid check, anti-replay, active seat, freshness window, exact tiered amount match).

### 3. Disney+ Real-Name OTP Claiming, Account-Takeover Hard-Block & Region Audit (Optional)
- **No Blind Public OTP Broadcasts**: Incoming Disney+ login passcodes are buffered securely until a member explicitly claims them via the pinned button or `/code` (with a 90-second anti-collision lock and 2-minute real-time wait queue).
- **Hard-Block High-Risk MyDisney OTPs**: Account-management OTPs (`my.disney.com` email/password change or account deletion codes) are **never buffered and never sent to the group** — immediately dropped with an owner alert and suspect clue.
- **3-Tier Claim Risk Gate (`smart` / `manual` / `auto`)**: Defaults to `smart` (auto-approves clean first-time claims within 24h; escalates rapid repeat claims, post-login re-claims within 15 min, or repeat region offenders to owner 1-click approval).
- **Login Region Compliance Audit**: Matches `New login` emails to recent `/code` claimers within 10 minutes; flags non-compliant login regions (defaults to `SG` Singapore; configurable via `DISNEY_ALLOWED_COUNTRY` to any ISO country code or `ANY` to disable) with public group warning + owner CC.

---

## 3-Minute Quick Start

> First time deploying a Telegram bot? Check the full walkthrough in **[docs/BEGINNER_GUIDE.md](docs/BEGINNER_GUIDE.md)**.

### Step 1: Prepare Your Telegram Bot
1. Message [@BotFather](https://t.me/BotFather) -> send `/newbot` -> copy your **`TG_BOT_TOKEN`**.
2. **Important (Disable Group Privacy)**: In `@BotFather`, send `/mybots` -> select your bot -> `Bot Settings` -> **`Group Privacy` -> `Turn off`**.
3. Message [@userinfobot](https://t.me/userinfobot) -> copy your numeric `Id` as **`TG_OWNER_CHAT_ID`**.
4. Add your bot to your Telegram group(s) and promote it to **Admin** with **Pin Messages** permission (and **Ban Users** only if you want auto-removal on expiry).

### Step 2: Deploy (Pick One Method)

#### Option A: Docker Compose (Recommended)

```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot

# Create config file and fill in TG_BOT_TOKEN, TG_OWNER_CHAT_ID, and your IMAP mailbox(es)
cp env.example env
chmod 600 env
nano env

# (Optional) Place your payment QR image at data/pay_qr.jpg
mkdir -p data

# Build & start in background
docker compose up -d --build
docker compose logs -f
```

> Need optional Alipay OCR inside Docker? Set `INSTALL_OCR: "1"` in `docker-compose.yml` and rebuild.

#### Option B: Linux `systemd` One-Line Install (Debian / Ubuntu, ~20 MB RAM)

```bash
apt-get update -qq && apt-get install -y -qq git python3 && \
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git /opt/streaming-family-tg-bot-src && \
cd /opt/streaming-family-tg-bot-src && \
bash install.sh
```

Then edit `/etc/netflix-tg-bot/env` (or follow the built-in interactive setup prompt), optionally place your QR image at `/var/lib/netflix-tg-bot/pay_qr.jpg`, and start:

```bash
sudo systemctl restart netflix-tg-bot
sudo journalctl -u netflix-tg-bot -f
```

#### Option C: Direct Local Python Run (Zero Dependencies)

```bash
git clone https://github.com/YamyuCheung/streaming-family-tg-bot.git
cd streaming-family-tg-bot
cp env.example .env
# Edit .env with your TG_BOT_TOKEN, TG_OWNER_CHAT_ID & IMAP settings
BOT_ENV_PATH=./.env BOT_DATA_DIR=./data python3 -u bot.py
```

---

## IMAP Provider Cheat Sheet

| Provider | IMAP Host | Port | Password Notes |
| --- | --- | --- | --- |
| **GMX** | `imap.gmx.com` | `993` | Enable POP3/IMAP in Web Settings -> use account password |
| **Gmail** | `imap.gmail.com` | `993` | Enable 2-Step Verification -> generate a 16-char **App Password** |
| **iCloud** | `imap.mail.me.com` | `993` | Generate an **App-Specific Password** (`xxxx-xxxx-xxxx-xxxx`) at account.apple.com |
| **Outlook / Hotmail** | `outlook.office365.com` | `993` | Enable IMAP and use your account / App Password |
| **QQ Mail** | `imap.qq.com` | `993` | Enable IMAP/SMTP in Settings -> Account -> use 16-char authorization code |

> **Tip:** All 3 IMAP channels (`CAR1_IMAP_*`, `CAR2_IMAP_*`, `DISNEY_IMAP_*`) are completely independent — leave any unused channel blank to disable it cleanly.

---

## Post-Install Binding Checklist

1. In your Netflix Group 1, send: `/bindgroup 1` (for Group 2, send `/bindgroup 2`).
2. DM your bot `/status` and verify active IMAP channels show `connected`.
3. Add seats: have members send `/bind` in the group to self-claim (owner approves in 1 click), or DM `/setseat 1:2 @alice Alice 2027-03-31` (or seed via `cars_init.json` before first launch).
4. DM your bot `/setpass 1 <password>` to store the login password (visible only to active members via private `/my`).
5. *(Optional)* In your Disney+ group, send `/binddisney` followed by `/disneycard` to post and pin the one-click OTP claim card.

---

## Command Reference

### Member Commands
| Command | Description |
| --- | --- |
| `/my` | View seat status, expiry date & pricing (DM `/my` also shows login email, password & profile PIN) |
| `/bind` | Self-claim a seat, or `/bind <ProfileName>` to request a profile name update |
| `/code` | *(Disney+ group only)* Claim the latest Disney+ one-time login passcode |

### Owner Commands (`TG_OWNER_CHAT_ID` only)
| Category | Command | Description |
| --- | --- | --- |
| **Groups & IDs** | `/bindgroup [1\|2]` | Bind current Telegram group as Netflix Group 1 or 2 |
| | `/addcar <id> <name> [price] [grace_days]` | Create a new Netflix group with 5 vacant seats |
| | `/bindid <car:seat> @PickUser` | Bind numeric TG ID for username-less members (or reply `/bindid <seat>`) |
| **Seats & Billing** | `/seats [car_id]` | Overview of all seats and expiry countdowns |
| | `/setseat <car:seat> <@user\|owner\|none> [name] [PIN] [YYYY-MM-DD]` | Assign member, mark owner-reserved, or vacate a seat |
| | `/setprofile <car:seat> <name> [4-digit PIN]` | Update profile name and PIN |
| | `/setexpire <car:seat> YYYY-MM-DD` | Manually update expiry date |
| | `/renew <car:seat\|@user> [quarters=1] [amount]` | Renew seat, send receipt & live-refresh pinned notice |
| | `/setprice <car_id> <regular> [promo cutoff_date]` | Set regular or tiered transition quarterly price |
| | `/setgrace <car_id> <days>` | Set expiry grace period (1–30 days) |
| | `/setpay [car_id] <text>` | Customize payment instructions text |
| | `/setpass [car_id] <password> [notify]` | *(DM only)* Update Netflix password (`notify` DMs active members) |
| | `/sendqr [car_id] [group]` | Preview QR notice in DM or post & pin in group |
| | `/remind [car_id]` / `/ledger [car_id]` | Preview reminder schedule / view recent renewal ledger |
| | `/autokick [car_id] on\|off` / `/kick <car:seat>` | Toggle auto-kick / manually remove expired member |
| **Disney+** | `/binddisney` / `/disneycard` | Bind Disney+ group / post & pin one-click claim card |
| | `/disneyauto smart\|manual\|auto` | Switch OTP risk approval mode |
| | `/disneylog [warn]` | View login audit log and non-compliant region leaderboard |
| **Ops** | `/status` / `/recheck` / `/chatid` | Inspect health / reconnect all IMAP channels / print Chat ID |

---

## Optional: Alipay Auto-Verify API Contract

Leave `ALIPAY_VERIFY_URL` and `ALIPAY_VERIFY_TOKEN` blank to use built-in 1-click manual approval. If you run your own read-only Alipay order query endpoint, configure:

- **Request**: `POST <ALIPAY_VERIFY_URL>` with header `Authorization: Bearer <ALIPAY_VERIFY_TOKEN>` and JSON body `{"trade_no": "..."}` or `{"out_trade_no": "..."}`
- **Response JSON**:
  ```json
  {
    "ok": true,
    "found": true,
    "paid": true,
    "trade_no": "20261221220014...",
    "out_trade_no": "ORDER_...",
    "trade_status": "TRADE_SUCCESS",
    "total_amount": "55.00",
    "send_pay_date": "2026-12-21 09:30:00"
  }
  ```

---

## Testing & CI

```bash
# Run the isolated offline test suite (uses a temp dir, zero network calls)
python3 tests/test_bot.py
```

To enable GitHub Actions CI on your fork, copy [docs/github-actions-ci.yml](docs/github-actions-ci.yml) to `.github/workflows/ci.yml`.

---

## Support This Project

If this bot saved you time managing your family subscription, consider buying me a coffee!

[![Support me on Ko-fi](https://img.shields.io/badge/Support%20me%20on-Ko--fi-FF5E5B?style=for-the-badge&logo=ko-fi&logoColor=white)](https://ko-fi.com/yamyucheung)

---

## License

Released under the [MIT License](LICENSE).
