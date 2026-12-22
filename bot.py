#!/usr/bin/env python3
import email
import html as html_lib
import imaplib
import json
import logging
import os
import re
import signal
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import io
import subprocess
import tempfile
import urllib.request
import uuid
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.utils import parseaddr

from carpool import (
    DATA_DIR,
    PAY_EXAMPLE_PATH,
    QR_PATH,
    CarpoolDB,
    calc_renewal_amount,
    car_has_promo_seats,
    effective_intent,
    format_price_num,
    format_price_summary,
    format_seat_identity_html,
    format_seat_identity_plain,
    norm_name,
    norm_username,
    now_hkt,
    parse_car_seat_query,
    today_hkt,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("netflix-tg-bot")

_DEFAULT_ENV_PATH = "/etc/netflix-tg-bot/env"
_LOCAL_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
ENV_PATH = os.environ.get("BOT_ENV_PATH") or (
    _DEFAULT_ENV_PATH if os.path.exists(_DEFAULT_ENV_PATH) else (_LOCAL_ENV_PATH if os.path.exists(_LOCAL_ENV_PATH) else _DEFAULT_ENV_PATH)
)
STATE_PATH = os.environ.get("BOT_STATE_PATH", os.path.join(DATA_DIR, "state.json"))
CARS_INIT_PATH = os.environ.get("BOT_CARS_INIT_PATH", "")

BOT_USERNAME = ""
OWNER_USERNAME = ""

STOP_EVENT = threading.Event()
RECHECK_EVENT = threading.Event()
ICLOUD_RECHECK_EVENT = threading.Event()
DISNEY_RECHECK_EVENT = threading.Event()
DISNEY_WAKE_EVENT = threading.Event()
REMIND_NOW_EVENT = threading.Event()
STATE_LOCK = threading.Lock()
DISNEY_CLAIM_LOCK = threading.Lock()
DISNEY_WAIT_CLAIM = None  # {"user_id", "username", "display_name", "chat_id", "reply_to", "created_at", "expires_at", "last_notice_at"}
DISNEY_CLAIM_LOCK_SEC = 90
DISNEY_WAIT_TTL_SEC = 120
DISNEY_ATTR_WINDOW_SEC = 600
LAST_SURVEY_PUSH_TS = {}  # {car_id: float}


def bot_mention():
    return f"@{BOT_USERNAME}" if BOT_USERNAME else "本机器人"


def bot_cmd(cmd):
    return f"{cmd}@{BOT_USERNAME}" if BOT_USERNAME else cmd


def owner_contact_text():
    return f"群主 @{OWNER_USERNAME}" if OWNER_USERNAME else "群主"


def get_car_imap_cfg(cfg, car_id=1):
    """Resolve IMAP config for Car 1 / Car 2 / Disney with both generic (CAR1_/CAR2_/DISNEY_) and legacy (GMX_/ICLOUD_/GMAIL_) env names."""
    if car_id == 1:
        host = (cfg.get("CAR1_IMAP_HOST") or cfg.get("GMX_IMAP_HOST") or "imap.gmx.com").strip()
        port = int(cfg.get("CAR1_IMAP_PORT") or cfg.get("GMX_IMAP_PORT") or "993")
        mail = (cfg.get("CAR1_IMAP_EMAIL") or cfg.get("GMX_EMAIL") or "").strip()
        pwd = (cfg.get("CAR1_IMAP_PASSWORD") or cfg.get("GMX_PASSWORD") or "").strip()
        poll = max(5, int(cfg.get("CAR1_POLL_INTERVAL_SEC") or cfg.get("POLL_INTERVAL_SEC") or "10"))
        return host, port, mail, pwd, poll
    if car_id == 2:
        host = (cfg.get("CAR2_IMAP_HOST") or cfg.get("ICLOUD_IMAP_HOST") or "imap.mail.me.com").strip()
        port = int(cfg.get("CAR2_IMAP_PORT") or cfg.get("ICLOUD_IMAP_PORT") or "993")
        mail = (cfg.get("CAR2_IMAP_EMAIL") or cfg.get("ICLOUD_EMAIL") or "").strip()
        pwd = (cfg.get("CAR2_IMAP_PASSWORD") or cfg.get("ICLOUD_PASSWORD") or "").strip()
        poll = max(5, int(cfg.get("CAR2_POLL_INTERVAL_SEC") or cfg.get("ICLOUD_POLL_INTERVAL_SEC") or cfg.get("POLL_INTERVAL_SEC") or "10"))
        return host, port, mail, pwd, poll
    host = (cfg.get("DISNEY_IMAP_HOST") or cfg.get("GMAIL_IMAP_HOST") or "imap.gmail.com").strip()
    port = int(cfg.get("DISNEY_IMAP_PORT") or cfg.get("GMAIL_IMAP_PORT") or "993")
    mail = (cfg.get("DISNEY_IMAP_EMAIL") or cfg.get("GMAIL_EMAIL") or "").strip()
    pwd = (cfg.get("DISNEY_IMAP_PASSWORD") or cfg.get("GMAIL_PASSWORD") or "").strip()
    poll = max(5, int(cfg.get("DISNEY_POLL_INTERVAL_SEC") or cfg.get("POLL_INTERVAL_SEC") or "10"))
    return host, port, mail, pwd, poll


def load_cars_init_json(env_path=None):
    candidates = []
    if CARS_INIT_PATH:
        candidates.append(CARS_INIT_PATH)
    if env_path:
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(env_path)), "cars_init.json"))
    candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "cars_init.json"))
    for p in candidates:
        if p and os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("cars"), list):
                    return data["cars"]
                if isinstance(data, list):
                    return data
            except Exception as e:
                log.warning("Failed to parse cars_init.json (%s): %s", p, e)
    return None


def load_env(path=None):
    target = path or ENV_PATH
    cfg = dict(os.environ)
    if target and os.path.exists(target):
        with open(target, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                val = v.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                    val = val[1:-1]
                cfg[k.strip()] = val
    return cfg


def load_state():
    defaults = {
        "group_chat_id": None,
        "group_title": "",
        "seen_uids": [],
        "initialized": False,
        "last_tg_update_id": 0,
        "stats": {"temp_code": 0, "login_code": 0, "household_update": 0, "security_alert": 0},
        "imap_status": "starting",
        "imap_last_ok": None,
        "imap_last_error": "",
        "car2_seen_uids": [],
        "car2_initialized": False,
        "car2_stats": {"temp_code": 0, "login_code": 0, "household_update": 0, "security_alert": 0},
        "car2_imap_status": "pending_app_password",
        "car2_imap_last_ok": None,
        "car2_imap_last_error": "",
        "disney_group_chat_id": None,
        "disney_group_title": "",
        "disney_last_uid": 0,
        "disney_seen_uids": [],
        "disney_initialized": False,
        "disney_imap_status": "disabled",
        "disney_imap_last_ok": None,
        "disney_imap_last_error": "",
        "disney_stats": {"passcode": 0, "household": 0, "new_login": 0, "security_alert": 0},
    }
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                for k, v in defaults.items():
                    if k not in loaded:
                        loaded[k] = v
                return loaded
        except Exception as e:
            log.warning("Failed to load state: %s", e)
    return defaults


def save_state(state):
    parent = os.path.dirname(os.path.abspath(STATE_PATH))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def tg_api(token, method, payload=None, timeout=20):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = None
    headers = {"User-Agent": "netflix-tg-bot/2.2"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def answer_cb(token, cb_id, text="", show_alert=False):
    try:
        payload = {"callback_query_id": cb_id}
        if text:
            payload["text"] = text[:200]
        if show_alert:
            payload["show_alert"] = True
        tg_api(token, "answerCallbackQuery", payload, timeout=10)
    except Exception as e:
        log.debug("answerCallbackQuery error: %s", e)


def edit_tg_text(token, chat_id, msg_id, text, buttons=None):
    payload = {
        "chat_id": chat_id,
        "message_id": int(msg_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if buttons is not None:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    try:
        return tg_api(token, "editMessageText", payload, timeout=15)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if "message is not modified" in body.lower():
            return {"ok": True, "not_modified": True}
        log.warning("editMessageText failed (chat=%s msg=%s): HTTP %s %s", chat_id, msg_id, e.code, body[:180])
        return None
    except Exception as e:
        log.warning("editMessageText failed (chat=%s msg=%s): %s", chat_id, msg_id, e)
        return None


def send_tg(token, chat_id, text, buttons=None, reply_to=None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    for attempt in range(3):
        try:
            res = tg_api(token, "sendMessage", payload, timeout=15)
            if not res.get("ok"):
                log.error("Telegram sendMessage not ok: %s", res)
            return res
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code in (429, 500, 502, 503, 504) and attempt < 2:
                log.warning("Telegram sendMessage transient HTTP %s (chat=%s), retrying (%s/3)...", e.code, chat_id, attempt + 1)
                time.sleep(0.7 * (attempt + 1))
                continue
            if e.code == 403:
                log.warning("Telegram sendMessage forbidden (chat=%s): %s", chat_id, body[:180])
            else:
                log.error("Telegram sendMessage failed (chat=%s): HTTP %s %s", chat_id, e.code, body[:180])
            return None
        except Exception as e:
            if attempt < 2:
                log.warning("Telegram sendMessage transient error (chat=%s): %s, retrying (%s/3)...", chat_id, e, attempt + 1)
                time.sleep(0.7 * (attempt + 1))
                continue
            log.error("Telegram sendMessage failed (chat=%s): %s", chat_id, e)
            return None
    return None


def send_tg_photo_file_id(token, chat_id, file_id, caption="", buttons=None):
    payload = {
        "chat_id": chat_id,
        "photo": file_id,
        "caption": caption[:1024],
        "parse_mode": "HTML",
    }
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    try:
        return tg_api(token, "sendPhoto", payload, timeout=20)
    except Exception as e:
        log.error("Telegram sendPhoto(file_id) failed (chat=%s): %s", chat_id, e)
        return None


def send_tg_photo_local(token, chat_id, file_path, caption="", buttons=None):
    """Upload a local image via multipart/form-data using pure stdlib."""
    if not os.path.exists(file_path):
        return send_tg(token, chat_id, caption, buttons=buttons)
    boundary = "----nfbot" + uuid.uuid4().hex
    parts = []

    def add_field(name, val):
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n".encode("utf-8"))

    add_field("chat_id", str(chat_id))
    add_field("parse_mode", "HTML")
    if caption:
        add_field("caption", caption[:1024])
    if buttons:
        add_field("reply_markup", json.dumps({"inline_keyboard": buttons}))

    fname = os.path.basename(file_path)
    with open(file_path, "rb") as f:
        img_bytes = f.read()
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"{fname}\"\r\nContent-Type: image/jpeg\r\n\r\n".encode("utf-8")
        + img_bytes
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "netflix-tg-bot/2.3",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 403:
            log.warning("Telegram sendPhoto(local) forbidden (chat=%s): %s", chat_id, body[:180])
        else:
            log.error("Telegram sendPhoto(local) failed (chat=%s): HTTP %s %s", chat_id, e.code, body[:180])
        return None
    except Exception as e:
        log.error("Telegram sendPhoto(local) failed (chat=%s): %s", chat_id, e)
        return None


def send_tg_media_group_local(token, chat_id, file_paths, caption=""):
    """Upload 2+ local images as a single Telegram album via sendMediaGroup (pure stdlib)."""
    valid = [p for p in file_paths if p and os.path.exists(p)]
    if not valid:
        return send_tg(token, chat_id, caption)
    if len(valid) == 1:
        return send_tg_photo_local(token, chat_id, valid[0], caption=caption)

    boundary = "----nfbotmg" + uuid.uuid4().hex
    parts = []

    def add_field(name, val):
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n".encode("utf-8")
        )

    media = []
    for idx, fpath in enumerate(valid):
        item = {"type": "photo", "media": f"attach://photo{idx}"}
        if idx == 0 and caption:
            item["caption"] = caption[:1024]
            item["parse_mode"] = "HTML"
        media.append(item)

    add_field("chat_id", str(chat_id))
    add_field("media", json.dumps(media, ensure_ascii=False))

    for idx, fpath in enumerate(valid):
        fname = os.path.basename(fpath)
        with open(fpath, "rb") as f:
            img_bytes = f.read()
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo{idx}\"; filename=\"{fname}\"\r\nContent-Type: image/jpeg\r\n\r\n".encode("utf-8")
            + img_bytes
            + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    url = f"https://api.telegram.org/bot{token}/sendMediaGroup"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "netflix-tg-bot/3.1",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=35) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", "replace")
        if e.code == 403:
            log.warning("Telegram sendMediaGroup forbidden (chat=%s): %s", chat_id, err_body[:180])
        else:
            log.error("Telegram sendMediaGroup failed (chat=%s): HTTP %s %s", chat_id, e.code, err_body[:180])
        return None
    except Exception as e:
        log.error("Telegram sendMediaGroup failed (chat=%s): %s", chat_id, e)
        return None


def send_qr_with_example(token, chat_id, caption=""):
    """Send QR code + sanitized Alipay bill-detail example as a 2-photo album (or fallback single photo/text)."""
    if os.path.exists(QR_PATH) and os.path.exists(PAY_EXAMPLE_PATH):
        res = send_tg_media_group_local(token, chat_id, [QR_PATH, PAY_EXAMPLE_PATH], caption=caption)
        if res and res.get("ok"):
            items = res.get("result") or []
            first_mid = items[0].get("message_id") if isinstance(items, list) and items else None
            return res, first_mid
        return res, None
    if os.path.exists(QR_PATH):
        res = send_tg_photo_local(token, chat_id, QR_PATH, caption=caption)
        mid = (res.get("result") or {}).get("message_id") if (res and res.get("ok")) else None
        return res, mid
    res = send_tg(token, chat_id, caption)
    mid = (res.get("result") or {}).get("message_id") if (res and res.get("ok")) else None
    return res, mid


def pin_tg_message(token, chat_id, msg_id, disable_notification=True):
    try:
        res = tg_api(
            token,
            "pinChatMessage",
            {
                "chat_id": chat_id,
                "message_id": int(msg_id),
                "disable_notification": bool(disable_notification),
            },
            timeout=15,
        )
        if res and res.get("ok"):
            return True, "ok"
        return False, str(res)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        log.warning("pinChatMessage failed (chat=%s msg=%s): HTTP %s %s", chat_id, msg_id, e.code, body[:180])
        return False, f"HTTP {e.code}: {body[:120]}"
    except Exception as e:
        log.warning("pinChatMessage failed (chat=%s msg=%s): %s", chat_id, msg_id, e)
        return False, str(e)


def unpin_tg_message(token, chat_id, msg_id):
    try:
        res = tg_api(
            token,
            "unpinChatMessage",
            {"chat_id": chat_id, "message_id": int(msg_id)},
            timeout=15,
        )
        if res and res.get("ok"):
            return True, "ok"
        return False, str(res)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        log.warning("unpinChatMessage failed (chat=%s msg=%s): HTTP %s %s", chat_id, msg_id, e.code, body[:180])
        return False, f"HTTP {e.code}: {body[:120]}"
    except Exception as e:
        log.warning("unpinChatMessage failed (chat=%s msg=%s): %s", chat_id, msg_id, e)
        return False, str(e)


def pin_group_payment_msg(token, db: CarpoolDB, group_id, msg_id, car_id=1):
    """Pin the latest payment/QR notice in a car's group and unpin its previous tracked notice."""
    if not group_id or not msg_id:
        return False, "missing_id"
    car = db.get_car(car_id) or {}
    old_chat = car.get("pinned_pay_chat_id") or ""
    old_msg = car.get("pinned_pay_msg_id") or ""
    if old_chat and old_msg and str(old_msg) != str(msg_id):
        try:
            unpin_tg_message(token, int(old_chat), int(old_msg))
        except Exception:
            pass
    ok, detail = pin_tg_message(token, group_id, msg_id, disable_notification=True)
    if ok:
        db.update_car(car_id, pinned_pay_chat_id=str(group_id), pinned_pay_msg_id=str(msg_id))
        log.info("Pinned group payment notice car=%s chat=%s msg=%s", car_id, group_id, msg_id)
    return ok, detail


def maybe_unpin_if_all_paid(token, db: CarpoolDB, car_id=1, today=None):
    """Refresh live pinned QR caption in real time as members pay; auto-unpin once all due seats are settled."""
    car = db.get_car(car_id) or {}
    pinned_chat = car.get("pinned_pay_chat_id") or ""
    pinned_msg = car.get("pinned_pay_msg_id") or ""
    if not pinned_chat or not pinned_msg:
        return False
    today = today or today_hkt()
    due_seats = []
    paid_seats = []
    for s in db.list_seats(car_id):
        if s["status"] != "active" or not s["expire_date"]:
            continue
        if effective_intent(s) == "leave":
            continue
        try:
            d_left = (date.fromisoformat(s["expire_date"]) - today).days
        except Exception:
            continue
        if d_left <= 45:
            due_seats.append(s)
        else:
            paid_seats.append(s)

    car_title = html_lib.escape(car.get("group_title") or car.get("name") or f"Netflix {car_id}号车")
    if due_seats:
        try:
            new_cap = build_qr_caption(
                db,
                car,
                due_seats,
                f"{car_title} · 本季续费通知（附收款码与截图示例）",
                paid_seats=paid_seats,
            )
            tg_api(
                token,
                "editMessageCaption",
                {
                    "chat_id": int(pinned_chat),
                    "message_id": int(pinned_msg),
                    "caption": new_cap[:1024],
                    "parse_mode": "HTML",
                },
            )
            log.info("Refreshed live pinned QR caption car=%s msg=%s remaining=%s", car_id, pinned_msg, [s["seat_no"] for s in due_seats])
        except Exception as e:
            if "message is not modified" not in str(e).lower():
                log.warning("Refresh pinned QR caption failed car=%s msg=%s: %s", car_id, pinned_msg, e)
        return False

    try:
        paid_str = "、".join(f"车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）" for s in paid_seats)
        done_cap = (
            f"✅ <b>{car_title} · 本季续费已全员结清</b>\n\n"
            + (f"已续费：{paid_str}\n\n" if paid_str else "")
            + "感谢各位车友配合，本条收款码已自动取消置顶，祝观影愉快 🍿"
        )
        tg_api(
            token,
            "editMessageCaption",
            {
                "chat_id": int(pinned_chat),
                "message_id": int(pinned_msg),
                "caption": done_cap[:1024],
                "parse_mode": "HTML",
            },
        )
    except Exception:
        pass
    try:
        unpin_tg_message(token, int(pinned_chat), int(pinned_msg))
    except Exception:
        pass
    db.update_car(car_id, pinned_pay_chat_id="", pinned_pay_msg_id="")
    log.info("Auto-unpinned payment notice car=%s chat=%s msg=%s (all due seats settled)", car_id, pinned_chat, pinned_msg)
    return True


def format_member_mention(seat):
    return format_seat_identity_html(seat, clickable=True)


def kick_from_group(token, group_id, user_id):
    try:
        r1 = tg_api(token, "banChatMember", {"chat_id": group_id, "user_id": int(user_id)}, timeout=15)
        if not r1.get("ok"):
            return False, str(r1)
        try:
            tg_api(token, "unbanChatMember", {"chat_id": group_id, "user_id": int(user_id), "only_if_banned": True}, timeout=15)
        except Exception:
            pass
        return True, "ok"
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        return False, f"HTTP {e.code}: {body[:180]}"
    except Exception as e:
        return False, str(e)


def register_bot_commands(token, owner_id, disney_gid=None):
    try:
        tg_api(
            token,
            "setMyCommands",
            {
                "commands": [
                    {"command": "my", "description": "查看我的车位、到期时间与续费信息"},
                    {"command": "bind", "description": "绑定/认领我的车位，或 /bind Profile名 核对名字"},
                ]
            },
        )
        if disney_gid:
            tg_api(
                token,
                "setMyCommands",
                {
                    "scope": {"type": "chat", "chat_id": int(disney_gid)},
                    "commands": [
                        {"command": "code", "description": "实名领取 Disney+ 一次性验证码（请先切换新加坡节点）"},
                    ],
                },
            )
        tg_api(
            token,
            "setMyCommands",
            {
                "scope": {"type": "chat", "chat_id": int(owner_id)},
                "commands": [
                    {"command": "seats", "description": "查看全部车队车位 (/seats 1|2)"},
                    {"command": "sendqr", "description": "收款码预览/发群 (/sendqr 2 group)"},
                    {"command": "renew", "description": "续费: /renew 2:3 或 @用户 [季数] [金额]"},
                    {"command": "setprofile", "description": "改车位名/PIN: /setprofile 2:3 名字 [PIN]"},
                    {"command": "setseat", "description": "换车友: /setseat 2:3 @用户 [名字] [PIN]"},
                    {"command": "setexpire", "description": "改到期日: /setexpire 2:3 YYYY-MM-DD"},
                    {"command": "setpay", "description": "设置续费文案: /setpay [车号] 新文案"},
                    {"command": "setpass", "description": "更新Netflix密码(私聊): /setpass [车号] 密码"},
                    {"command": "setprice", "description": "设季付价格: /setprice 车号 常规价 [优惠价 截止日]"},
                    {"command": "setgrace", "description": "设宽限天数: /setgrace 车号 天数"},
                    {"command": "addcar", "description": "新增车队: /addcar 车号 名称 [季价] [宽限天数]"},
                    {"command": "bindid", "description": "绑定无username车友ID: /bindid 2:2 @选择该人"},
                    {"command": "kick", "description": "手动移出逾期车位: /kick 2:3"},
                    {"command": "remind", "description": "预览提醒排期 (/remind 1|2)"},
                    {"command": "ledger", "description": "查看最近续费账本 (/ledger 1|2)"},
                    {"command": "autokick", "description": "开关自动移群: /autokick [车号] on|off"},
                    {"command": "status", "description": "查看 Netflix 与 Disney+ 运行状态"},
                    {"command": "recheck", "description": "立即重连全部 IMAP 邮箱通道"},
                    {"command": "bindgroup", "description": "绑定车友群: /bindgroup [1|2]"},
                    {"command": "binddisney", "description": "在Disney群中绑定验证码接收群"},
                    {"command": "disneycard", "description": "在Disney群发送并置顶一键领码引导卡"},
                    {"command": "testdisney", "description": "向Disney群发一条测试消息"},
                    {"command": "disneylog", "description": "查看Disney+登录与非新加坡违规记录(/disneylog warn)"},
                    {"command": "disneyauto", "description": "切换Disney+领码审批模式: smart|manual|auto"},
                ],
            },
        )
    except Exception as e:
        log.warning("Failed to setMyCommands: %s", e)


def refresh_live_survey(token, db: CarpoolDB, car_id=1):
    """Renewal intent survey feature is disabled."""
    return


def build_seat_picker_buttons(db: CarpoolDB, car_id, user_id, username, display_name=""):
    cid = int(car_id)
    u_norm = norm_username(username)
    dn = norm_name(display_name)
    rows = []
    for s in db.list_seats(cid):
        if s["status"] == "owner":
            continue
        sno = s["seat_no"]
        pname = s["profile_name"] or f"车位{sno}"
        name_hit = bool(
            dn and not s["tg_username"] and not s["tg_user_id"] and s.get("tg_name_hint")
            and norm_name(s["tg_name_hint"]) == dn
        )
        if s["tg_user_id"] and int(s["tg_user_id"]) == int(user_id):
            label = f"✅ 车位 {sno} · {pname}（我的当前车位）"
        elif s["tg_user_id"] and int(s["tg_user_id"]) != int(user_id):
            label = f"🔒 车位 {sno} · {pname}（已绑定）"
        elif s["status"] == "vacant" or (not s["tg_username"] and not s["tg_user_id"] and not s.get("tg_name_hint")):
            label = f"🟢 车位 {sno} · {pname}（空位 · 点击认领）"
        elif (u_norm and s["tg_username"] == u_norm) or name_hit:
            label = f"👉 车位 {sno} · {pname}（匹配你的账号 · 点击绑定）"
        else:
            label = f"🔓 车位 {sno} · {pname}（待认领 · 需群主确认）"
        rows.append([{"text": label, "callback_data": f"bind:pick:{cid}:{sno}"}])
    return rows


def decode_mime(val):
    if not val:
        return ""
    parts = []
    for chunk, enc in decode_header(val):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", "replace"))
        else:
            parts.append(chunk)
    return "".join(parts).strip()


def extract_bodies(msg):
    plain_parts = []
    html_parts = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ct = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, "replace")
            except LookupError:
                text = payload.decode("utf-8", "replace")
            if ct == "text/plain":
                plain_parts.append(text)
            elif ct == "text/html":
                html_parts.append(text)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, "replace")
            except LookupError:
                text = payload.decode("utf-8", "replace")
            if msg.get_content_type() == "text/html":
                html_parts.append(text)
            else:
                plain_parts.append(text)
    plain = "\n".join(plain_parts)
    html_raw = "\n".join(html_parts)
    if not plain and html_raw:
        stripped = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_raw, flags=re.I | re.S)
        stripped = re.sub(r"<br\s*/?>|</p>|</div>|</tr>", "\n", stripped, flags=re.I)
        stripped = re.sub(r"<[^>]+>", " ", stripped)
        plain = html_lib.unescape(stripped)
    return plain, html_raw


def extract_action_url(plain, html_raw):
    candidates = []
    for m in re.findall(r'href=["\'](https?://[^"\']+)["\']', html_raw, flags=re.I):
        candidates.append(html_lib.unescape(m))
    for m in re.findall(r'https?://[^\s"<>\'\)]+', plain, flags=re.I):
        candidates.append(html_lib.unescape(m))

    priority_patterns = [
        r'netflix\.com/account/travel/verify',
        r'netflix\.com/account/update-primary-location',
        r'netflix\.com/account/[^?\s]*verify',
        r'netflix\.com/account/[^?\s]*access',
        r'netflix\.com/account/[^?\s]*household',
        r'netflix\.com/[^?\s]*temporaryAccessCode',
        r'netflix\.com/[^?\s]*nftoken=',
    ]
    exclude_patterns = [
        r'help\.netflix\.com',
        r'unsubscribe',
        r'/privacy',
        r'/termsofuse',
        r'/youraccount$',
        r'/notificationsettings',
        r'\.(png|jpg|jpeg|gif|svg|webp)(\?|$)',
        r'assets\.nflxext\.com',
        r'cdn\.nflximg',
    ]

    def is_excluded(u):
        ul = u.lower()
        return any(re.search(p, ul) for p in exclude_patterns)

    for pat in priority_patterns:
        for u in candidates:
            if not is_excluded(u) and re.search(pat, u, re.I):
                return u
    for u in candidates:
        if not is_excluded(u) and "netflix.com" in u.lower() and re.search(r'(nftoken|token|code)=', u, re.I):
            return u
    return None


def extract_4digit_code(plain):
    for pat in [
        r'(?:驗證碼|验证码|登入碼|登录码|存取碼|存取码|sign-in code|access code|code)[^\d]{0,40}\b(\d{4})\b',
        r'^\s*(\d{4})\s*$',
    ]:
        m = re.search(pat, plain, flags=re.I | re.M)
        if m:
            return m.group(1)
    return None


def html_to_lines_text(html_raw):
    if not html_raw:
        return ""
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_raw, flags=re.I | re.S)
    s = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</td>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_lib.unescape(s)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def extract_request_meta(plain, html_raw=""):
    combined = (plain or "") + "\n" + html_to_lines_text(html_raw)
    device = ""
    req_time = ""
    requester = ""

    m_tc_full = re.search(r"^([^\n]{1,40}?)於\s*(.+?)\s*透過\s*(.+?)\s*(?:提出申請|發出要求|提出要求)", combined, flags=re.M)
    if m_tc_full:
        requester = m_tc_full.group(1).strip()
        req_time = m_tc_full.group(2).strip()
        device = m_tc_full.group(3).strip()

    if not requester:
        m_name = re.search(r"^([^\n]{1,40}?)[\s]*[，,]\s*(?:您好|你好)", combined, flags=re.M)
        if m_name:
            requester = m_name.group(1).strip()

    if not req_time or not device:
        m_tc = re.search(r"於\s*(.+?)\s*透過\s*(.+?)\s*(?:提出申請|發出要求|提出要求)", combined)
        if m_tc:
            req_time = req_time or m_tc.group(1).strip()
            device = device or m_tc.group(2).strip()

    if not device:
        m_dev = re.search(r"(?:申請裝置|裝置|设备|Device|Requested from)[：:]\s*([^\n]{2,80})", combined, flags=re.I)
        if m_dev:
            device = m_dev.group(1).strip()

    if not req_time:
        m_tm = re.search(r"(?:申請時間|時間|时间|Time|Date)[：:]\s*([^\n]{2,80})", combined, flags=re.I)
        if m_tm:
            req_time = m_tm.group(1).strip()

    return requester, device, req_time


def classify_netflix_email(sender_addr, subject, plain, html_raw):
    if not sender_addr.lower().endswith("netflix.com"):
        return None, None

    subj_l = subject.lower()
    url = extract_action_url(plain, html_raw)

    security_kw = [
        "重設密碼", "更改密碼", "修改密碼", "重置密码", "更改密码", "修改密码",
        "password", "變更電子郵件", "更改電子郵件", "变更电子邮件", "更改邮箱",
        "email address", "電話號碼", "电话号码", "phone number",
        "方案已變更", "付款方式", "payment", "會員資格已取消", "membership",
    ]
    if any(k in subj_l for k in security_kw):
        if not any(k in subj_l for k in ["登入碼", "登录码", "sign-in code", "暫時存取碼", "临时存取码", "temporary access"]):
            return "security_alert", {"url": None, "code": None}

    temp_kw = [
        "暫時存取碼", "临时存取码", "暫時驗證碼", "临时验证码",
        "temporary access code", "travel code", "我正在旅行",
    ]
    if any(k in subj_l for k in temp_kw) or (url and "travel/verify" in url.lower()):
        code = extract_4digit_code(plain)
        return "temp_code", {"url": url, "code": code}

    hh_kw = [
        "同戶裝置", "同户装置", "同戶", "同户",
        "netflix household", "update your netflix household",
        "primary location", "更新主要位置",
    ]
    if any(k in subj_l for k in hh_kw) or (url and "update-primary-location" in url.lower()):
        return "household_update", {"url": url, "code": None}

    login_kw = [
        "登入碼", "登录码", "登入驗證碼", "登录验证码",
        "sign-in code", "login code", "one-time code", "一次性驗證碼", "一次性验证码",
    ]
    if any(k in subj_l for k in login_kw):
        code = extract_4digit_code(plain)
        if code or url:
            return "login_code", {"url": url, "code": code}

    if url and "travel/verify" in url.lower():
        return "temp_code", {"url": url, "code": extract_4digit_code(plain)}
    if url and "update-primary-location" in url.lower():
        return "household_update", {"url": url, "code": None}

    return None, None


# =====================================================================
# Disney+ (Gmail IMAP) Independent Verification Code & Login Module (v2.5)
# =====================================================================

def clean_disney_body_text(plain, html_raw):
    """Extract clean readable lines from Disney+ email, truncating legal/address footer to avoid postal code false matches."""
    parts = []
    if plain and plain.strip():
        parts.append(plain)
    if html_raw and html_raw.strip():
        s = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_raw, flags=re.I | re.S)
        s = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</td>|</h[1-6]>", "\n", s, flags=re.I)
        s = re.sub(r"<[^>]+>", " ", s)
        s = html_lib.unescape(s)
        parts.append(s)
    raw = "\n".join(parts)
    raw = raw.replace("\u200c", " ").replace("\u200b", " ").replace("\u00a0", " ")
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw.splitlines()]
    lines = [ln for ln in lines if ln]

    # Stop before legal/address footer (prevents 6-digit Singapore postal codes etc. from matching)
    stop_markers = (
        "this service email has been sent by",
        "the walt disney company",
        "privacy policy",
        "subscriber agreement",
        "all rights reserved",
        "please do not respond to this communication",
        "此服务电子邮件由",
        "此服務電子郵件由",
        "保留所有权利",
        "保留所有權利",
    )
    kept = []
    for ln in lines:
        ln_l = ln.lower()
        if any(m in ln_l for m in stop_markers) or re.match(r"^©\s*20\d\d\b", ln_l):
            break
        kept.append(ln)
    return "\n".join(kept)


def extract_disney_passcode(clean_text):
    """Extract 6-digit (or explicit 4-8 digit) Disney+ / MyDisney passcode cleanly."""
    if not clean_text:
        return None
    # 1. Exact standalone 6-digit line (standard MyDisney / Disney+ layout)
    m_line = re.search(r"^\s*(\d{6})\s*$", clean_text, flags=re.M)
    if m_line:
        return m_line.group(1)
    # 2. Keyword-anchored 6-digit passcode
    m_kw6 = re.search(
        r"(?:one-time\s*passcode|passcode|verification\s*code|access\s*code|一次性密码|一次性密碼|验证码|驗證碼|存取码|存取碼)[^\d]{0,180}\b(\d{6})\b",
        clean_text,
        flags=re.I | re.S,
    )
    if m_kw6:
        return m_kw6.group(1)
    # 3. Keyword-anchored 4-8 digit fallback
    m_kw = re.search(
        r"(?:one-time\s*passcode|passcode|verification\s*code|一次性密码|一次性密碼|验证码|驗證碼)[^\d]{0,120}\b(\d{4,8})\b",
        clean_text,
        flags=re.I | re.S,
    )
    if m_kw:
        return m_kw.group(1)
    return None


def country_code_flag(cc):
    """Convert 2-letter ISO country code (e.g. SG, JP, US) to regional flag emoji."""
    if cc and len(cc) == 2 and cc.isascii() and cc.isalpha():
        return "".join(chr(0x1F1E6 + ord(ch) - ord("A")) for ch in cc.upper())
    return ""


def extract_disney_login_meta(clean_text):
    """Extract Device Type, Location, Country Code, and Time from Disney+ new-login emails."""
    device = ""
    location = ""
    country_code = ""
    login_time = ""
    if not clean_text:
        return {"device": device, "location": location, "country_code": country_code, "login_time": login_time}

    lines = [ln.strip() for ln in clean_text.splitlines() if ln.strip()]
    for idx, ln in enumerate(lines):
        m_dev = re.match(r"^(?:Device\s*Type|Device|设备类型|裝置類型|设备|裝置)\s*[:：]\s*(.+)$", ln, flags=re.I)
        if m_dev and not device:
            device = m_dev.group(1).strip()
            continue

        m_loc = re.match(r"^(?:Location|登录地|登入地|位置|地点|地點)\s*[:：]\s*(.+)$", ln, flags=re.I)
        if m_loc and not location:
            loc_raw = m_loc.group(1).strip()
            # Remove boilerplate disclaimer like "(this may not be the exact location)"
            loc_clean = re.sub(
                r"\s*[\(（]\s*(?:this\s+may\s+not\s+be\s+the\s+exact\s+location|这可能不是确切位置|這可能不是確切位置)[^\)）]*[\)）]\s*$",
                "",
                loc_raw,
                flags=re.I,
            ).strip()
            location = loc_clean or loc_raw
            m_cc = re.search(r",\s*([A-Z]{2})\s*$", location)
            if m_cc:
                country_code = m_cc.group(1).upper()
            continue

        m_time = re.match(r"^(?:Time|登录时间|登入時間|时间|時間)\s*[:：]\s*(.+)$", ln, flags=re.I)
        if m_time and not login_time:
            t_val = m_time.group(1).strip()
            # Disney+ HTML often places the clock time (e.g. "9:43PM") on the next line
            if idx + 1 < len(lines):
                nxt = lines[idx + 1]
                if re.match(r"^\d{1,2}:\d{2}(?::\d{2})?\s*(?:AM|PM)?(?:\s+[A-Z]{2,5})?$", nxt, flags=re.I):
                    t_val = f"{t_val} {nxt}"
            login_time = t_val
            continue

    return {
        "device": device,
        "location": location,
        "country_code": country_code,
        "login_time": login_time,
    }


def extract_disney_security_summary(clean_text):
    """Extract the most informative headline line from a Disney+/MyDisney security notification."""
    if not clean_text:
        return ""
    skip = {"96", "mydisney email", "disney+ email"}
    for ln in clean_text.splitlines():
        s = ln.strip()
        if not s or len(s) < 6:
            continue
        if s.lower() in skip:
            continue
        return s[:160]
    return ""


def classify_disney_email(sender_addr, subject, plain, html_raw):
    """Classify Disney+ / MyDisney emails into new_login, mydisney_otp_blocked, passcode, household, security_alert, or ignore."""
    addr_l = (sender_addr or "").strip().lower()
    if not any(addr_l.endswith(dom) for dom in ("disneyplus.com", "disney.com", "mydisney.com")):
        return None, None

    # Ignore marketing / promo senders and subjects
    if any(sub in addr_l for sub in ("@mkt.", "@messaging.", "@news.", "@promo.")):
        return None, None
    subj = (subject or "").strip()
    subj_l = subj.lower()
    if subj_l.startswith("<adv>") or subj_l.startswith("(adv)") or "[adv]" in subj_l:
        return None, None

    # Ignore routine non-OTP/non-login notices (content rating, parental controls, profile PIN, promos)
    ignore_subj_kw = (
        "content rating",
        "parental control",
        "welcome to disney",
        "you may also like",
        "what's new",
        "a pin has been set",
        "the pin for ",
        "subscriber agreement",
    )
    if any(k in subj_l for k in ignore_subj_kw):
        return None, None

    passcode_kw = (
        "one-time passcode", "passcode", "verification code", "verify your email", "temporary access",
        "一次性密码", "一次性密碼", "验证码", "驗證碼", "登入码", "登入碼", "存取码", "存取碼",
    )
    new_login_kw = (
        "we noticed a new login",
        "new login to disney",
        "new login",
        "检测到新登录",
        "偵測到新登入",
        "新的登录",
        "新的登入",
    )

    clean_text = clean_disney_body_text(plain, html_raw)
    clean_l = clean_text.lower()

    # 1. New login notification -> extract login location, device, and time for Disney+ group
    # Checked BEFORE security_alert because new-login emails contain "If this wasn't you, reset your password" boilerplate.
    if any(k in subj_l for k in new_login_kw) and not any(k in subj_l for k in passcode_kw):
        meta = extract_disney_login_meta(clean_text)
        return "new_login", meta

    combined_l = subj_l + "\n" + clean_l
    code = extract_disney_passcode(clean_text)

    # 2. Security alerts (subject OR body confirmation) -> owner DM ONLY + real-time suspect attribution!
    security_subj_kw = (
        "account has been updated", "account details were changed", "account details have been updated",
        "password changed", "password has been changed", "password has been updated",
        "reset your password", "password reset",
        "email address changed", "email has been changed", "email address has been updated", "email has been updated",
        "subscription cancelled", "subscription canceled", "membership cancelled", "membership canceled",
        "payment method", "billing",
        "帐户已更新", "账户已更新", "帳戶已更新", "密码已更新", "密碼已更新", "密码已更改", "密碼已更改",
        "重設密碼", "重置密码", "更改密碼", "更改密码", "修改密碼", "修改密码",
        "變更電子郵件", "变更电子邮件", "更改邮箱", "邮箱已更改", "電子郵件已變更", "取消订阅", "取消訂閱",
    )
    security_body_kw = (
        "password has been updated", "password has been changed", "your mydisney password has been",
        "password for your mydisney account has been changed",
        "email address has been changed", "email address has been updated",
        "email for your mydisney account has been",
        "your mydisney account has been updated",
        "密码已更新", "密码已更改", "密碼已更新", "密碼已更改",
        "电子邮件地址已更改", "邮箱已更改", "電子郵件地址已變更",
    )
    if (not code or not any(k in subj_l for k in passcode_kw)) and (
        any(k in subj_l for k in security_subj_kw) or any(k in clean_l for k in security_body_kw)
    ):
        return "security_alert", {"code": None, "summary": extract_disney_security_summary(clean_text)}

    if not code:
        return None, None

    # 3. Hard-block MyDisney account-management OTPs & explicit high-risk OTPs (NEVER buffer or send to group!)
    # Example blocked: UID 5059 "Your one-time passcode for MyDisney" from verify@my.disney.com (Manage with MyDisney / change email).
    # Example allowed: UID 5044/5060/5210 "Your one-time passcode for Disney+" / "用于登录 Disney+ 的一次性密码".
    has_disney_plus_in_subj = ("disney+" in subj_l) or ("disney plus" in subj_l)
    is_mydisney_mgmt_otp = (
        ("mydisney" in subj_l and not has_disney_plus_in_subj)
        or ("one-time passcode for mydisney" in clean_l and not has_disney_plus_in_subj)
    )
    otp_danger_kw = (
        "reset your password", "change your password", "update your password", "new password",
        "change your email", "update your email", "verify your new email", "confirm your new email",
        "delete your account", "close your account",
        "重置密码", "重設密碼", "修改密码", "修改密碼", "更改密码", "更改密碼",
        "更改邮箱", "修改邮箱", "变更电子邮件", "變更電子郵件", "删除帐户", "删除账户", "刪除帳戶",
    )
    if is_mydisney_mgmt_otp:
        return "mydisney_otp_blocked", {
            "code": None,
            "reason": "检测到 MyDisney 账户管理验证码（非 Disney+ 登录码，疑似进入账户修改邮箱/资料）",
            "summary": extract_disney_security_summary(clean_text),
        }
    if any(k in combined_l for k in otp_danger_kw):
        return "mydisney_otp_blocked", {
            "code": None,
            "reason": "检测到改密/改邮箱/删号高危验证码",
            "summary": extract_disney_security_summary(clean_text),
        }

    household_kw = (
        "household", "away from home", "update household", "extra member",
        "同户", "同戶", "家庭", "外出", "旅行",
    )
    if any(k in combined_l for k in household_kw):
        return "household", {"code": code}

    if any(k in combined_l for k in passcode_kw):
        return "passcode", {"code": code}

    return None, None


def get_disney_group_id(cfg, state):
    with STATE_LOCK:
        gid = state.get("disney_group_chat_id")
    if gid:
        return int(gid)
    raw = (cfg.get("TG_DISNEY_GROUP_CHAT_ID") or "").strip()
    return int(raw) if raw else None


def format_tg_mention_html(user_id, username="", display_name=""):
    """Build clickable HTML Telegram mention that reliably pings the user even without @username."""
    esc = html_lib.escape
    u = (username or "").strip().lstrip("@")
    d = (display_name or "").strip()
    label = f"@{u}" if u else (d or f"用户 {user_id}")
    if user_id:
        return f'<a href="tg://user?id={int(user_id)}">{esc(label)}</a>'
    return esc(label)


def get_disney_allowed_region(cfg=None):
    """Return (allowed_cc, display_label) for Disney+ login compliance check. Set DISNEY_ALLOWED_COUNTRY=ANY to disable."""
    raw_cc = ((cfg or {}).get("DISNEY_ALLOWED_COUNTRY") or "SG").strip().upper()
    if raw_cc in ("ANY", "OFF", "NONE", "*"):
        return "ANY", "任意节点"
    custom_label = ((cfg or {}).get("DISNEY_ALLOWED_COUNTRY_LABEL") or "").strip()
    if custom_label:
        return raw_cc, custom_label
    default_labels = {
        "SG": "🇸🇬 新加坡",
        "HK": "🇭🇰 香港",
        "TW": "🇹🇼 台湾",
        "JP": "🇯🇵 日本",
        "US": "🇺🇸 美国",
        "GB": "🇬🇧 英国",
        "TR": "🇹🇷 土耳其",
    }
    return raw_cc, default_labels.get(raw_cc, f"{country_code_flag(raw_cc)} {raw_cc}".strip())


def classify_disney_is_sg(location, country_code, allowed_cc="SG", allowed_label="新加坡"):
    """Return 1 for compliant region, 0 for confirmed non-compliant region, -1 if location could not be parsed."""
    target_cc = (allowed_cc or "SG").strip().upper()
    if target_cc in ("ANY", "OFF", "NONE", "*"):
        return 1
    cc = (country_code or "").strip().upper()
    loc = (location or "").strip()
    loc_u = loc.upper()
    if target_cc == "SG":
        if cc == "SG" or "SINGAPORE" in loc_u or "新加坡" in loc:
            return 1
    else:
        if cc == target_cc:
            return 1
        plain_label = re.sub(r"[^\w\u4e00-\u9fff]+", "", allowed_label or "")
        if plain_label and plain_label.upper() in loc_u:
            return 1
    if not cc and not loc:
        return -1
    return 0


def has_active_disney_wait(now_ts=None):
    global DISNEY_WAIT_CLAIM
    now_val = float(time.time() if now_ts is None else now_ts)
    with DISNEY_CLAIM_LOCK:
        if DISNEY_WAIT_CLAIM and now_val < float(DISNEY_WAIT_CLAIM.get("expires_at", 0)):
            return True
        if DISNEY_WAIT_CLAIM and now_val >= float(DISNEY_WAIT_CLAIM.get("expires_at", 0)):
            DISNEY_WAIT_CLAIM = None
        return False


def build_disney_guide_card(cfg=None):
    """Return (html_text, inline_buttons) for the pinned Disney+ one-click OTP claim guide card."""
    allowed_cc, allowed_label = get_disney_allowed_region(cfg)
    esc = html_lib.escape
    if allowed_cc == "ANY":
        text = (
            "🏰 <b>Disney+ 登录验证码自助领取</b>\n\n"
            "1️⃣ <b>先点击下方按钮</b>（或在群里发 <code>/code</code>）登记占位（若有人正在登录会自动提示稍等，避免把码弄乱）；\n"
            "2️⃣ 收到机器人「已登记」提示后，再在 Disney+ 页面点击发送一次性验证码，邮件到达后机器人会自动在本群 <b>@你</b> 回复最新 6 位验证码。\n\n"
            "⚠️ <i>请勿填用他人已经登录过的旧码。</i>"
        )
    else:
        lbl = esc(allowed_label)
        text = (
            f"🏰 <b>Disney+ 登录验证码自助领取（请先切换 {lbl} 节点）</b>\n\n"
            f"1️⃣ 先把代理切换至 <b>{lbl} 节点</b>；\n"
            "2️⃣ <b>先点击下方按钮</b>（或在群里发 <code>/code</code>）登记占位（若有人正在登录会自动提示稍等，避免把码弄乱）；\n"
            "3️⃣ 收到机器人「已登记」提示后，再在 Disney+ 页面点击发送一次性验证码，邮件到达后机器人会自动在本群 <b>@你</b> 回复最新 6 位验证码。\n\n"
            f"⚠️ <i>请勿填用他人已经登录过的旧码；登录成功后系统将自动核验登录地，非{lbl}节点将在本群公开警告并抄送车主。</i>"
        )
    buttons = [
        [{"text": "🔑 一键领取 Disney+ 验证码", "callback_data": "dcode:claim"}],
    ]
    return text, buttons


def post_disney_guide_card(cfg, state, pin=True):
    """Post the Disney+ guide card to the bound Disney+ group and optionally pin it silently."""
    token = cfg["TG_BOT_TOKEN"]
    dgid = get_disney_group_id(cfg, state)
    if not dgid:
        return None, "尚未绑定 Disney+ 群，请先在群内发 /binddisney。"
    text, buttons = build_disney_guide_card(cfg)
    res = send_tg(token, dgid, text, buttons=buttons)
    if not res or not res.get("ok"):
        return None, "发送失败，请稍后重试。"
    mid = (res.get("result") or {}).get("message_id")
    pinned = False
    if pin and mid:
        pinned = bool(pin_tg_message(token, dgid, mid, disable_notification=True))
    return {"chat_id": dgid, "message_id": mid, "pinned": pinned}, None


def format_disney_claimed_code_msg(claim_row, cfg=None):
    esc = html_lib.escape
    allowed_cc, allowed_label = get_disney_allowed_region(cfg)
    kind = (claim_row.get("kind") or "passcode").strip()
    code = (claim_row.get("code") or "").strip()
    subject = (claim_row.get("subject") or "").strip()
    email_date = (claim_row.get("email_date") or "").strip()
    mention = format_tg_mention_html(
        claim_row.get("claimed_by_user_id"),
        claim_row.get("claimed_by_username", ""),
        claim_row.get("claimed_by_name", ""),
    )
    header = (
        "🏠 <b>Disney+ 同户 / 外出验证一次性密码</b>（实名申领）"
        if kind == "household"
        else "🏰 <b>Disney+ 一次性验证码</b>（实名申领）"
    )
    lines = [
        header,
        "",
        f"• 申领人：{mention}",
        f"• 验证码：<code>{esc(code)}</code>（点击复制）",
        "• 有效期：约 15 分钟",
    ]
    if subject:
        lines.append(f"• 主题：{esc(subject)}")
    if email_date:
        lines.append(f"• 时间：{esc(email_date)}")
    if allowed_cc != "ANY":
        lbl = esc(allowed_label)
        lines.append("")
        lines.append(f"⚠️ <i>请务必使用 <b>{lbl} 节点</b> 登录；登录成功后系统将自动核验登录地，非{lbl}节点将在本群公开警告并抄送车主。</i>")
    return "\n".join(lines)


def evaluate_disney_claim_risk(mode, risk_profile, is_owner=False):
    """Evaluate whether a /code request can be auto-released or requires owner approval."""
    if is_owner:
        return "allow", ""
    m = (mode or "smart").strip().lower()
    if m == "auto":
        return "allow", ""
    if m == "manual":
        return "require_approval", "当前为车主全人工审批模式"
    # Default: smart risk-gated auto approval
    reasons = []
    warns = int(risk_profile.get("non_sg_warns") or 0)
    recent_sec = risk_profile.get("recent_login_sec")
    claims_24h = int(risk_profile.get("claims_24h") or 0)
    if warns >= 2:
        reasons.append(f"非新加坡违规已达 {warns} 次（灰名单）")
    if recent_sec is not None and int(recent_sec) < 900:
        reasons.append(f"刚在 {int(recent_sec)} 秒前完成登录，短时再次要码疑似改密/改邮箱")
    if claims_24h >= 1:
        reasons.append(f"24 小时内已领过 {claims_24h} 次验证码")
    if reasons:
        return "require_approval", "；".join(reasons)
    return "allow", ""


def handle_disney_code_command(cfg, state, db: CarpoolDB, chat_id, chat_type, s_id, s_uname, s_name, msg_id, now_ts=None):
    """Handle /code in Disney+ group: smart risk gate -> claim newest buffered OTP or register 2-min wait."""
    global DISNEY_WAIT_CLAIM
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    disney_gid = get_disney_group_id(cfg, state)
    now_val = float(time.time() if now_ts is None else now_ts)
    mention = format_tg_mention_html(s_id, s_uname, s_name)
    esc = html_lib.escape

    if not disney_gid:
        send_tg(token, chat_id, "⚠️ 尚未绑定 Disney+ 群，请联系车主先在群内发 <code>/binddisney</code>。", reply_to=msg_id)
        return "no_group"

    if chat_id != disney_gid:
        if chat_type == "private":
            send_tg(token, chat_id, "ℹ️ 请在 <b>Disney+ 合租群</b> 内发送 <code>/code</code> 实名领取验证码。", reply_to=msg_id)
        return "wrong_chat"

    send_text = None
    owner_card = None
    owner_btns = None
    action = None
    with DISNEY_CLAIM_LOCK:
        # Expire stale wait reservation
        if DISNEY_WAIT_CLAIM and now_val >= float(DISNEY_WAIT_CLAIM.get("expires_at", 0)):
            DISNEY_WAIT_CLAIM = None

        # 1. Anti-collision: another member is currently waiting for a code
        if DISNEY_WAIT_CLAIM and int(DISNEY_WAIT_CLAIM["user_id"]) != int(s_id):
            rem = max(1, int(round(float(DISNEY_WAIT_CLAIM["expires_at"]) - now_val)))
            other = format_tg_mention_html(
                DISNEY_WAIT_CLAIM.get("user_id"),
                DISNEY_WAIT_CLAIM.get("username", ""),
                DISNEY_WAIT_CLAIM.get("display_name", ""),
            )
            send_text = (
                f"⏳ {mention}，{other} 正在等待领取 Disney+ 验证码（剩余最多 <b>{rem} 秒</b>）。\n"
                "为避免登录地归因混淆，请稍后再发 <code>/code</code>。"
            )
            action = "blocked_wait"

        # 2. Anti-collision: another member claimed a code within 90s and hasn't finished logging in yet
        if send_text is None:
            lock_row = db.get_active_disney_claim_lock(
                exclude_user_id=s_id,
                lock_sec=DISNEY_CLAIM_LOCK_SEC,
                now_ts=now_val,
            )
            if lock_row:
                other = format_tg_mention_html(
                    lock_row.get("claimed_by_user_id"),
                    lock_row.get("claimed_by_username", ""),
                    lock_row.get("claimed_by_name", ""),
                )
                rem = int(lock_row.get("remaining_sec") or 1)
                send_text = (
                    f"⏳ {mention}，{other} 刚刚领取了验证码正在登录（冷却剩余 <b>{rem} 秒</b>，登录完成会自动解锁）。\n"
                    "为避免登录地归因混淆，请稍后再发 <code>/code</code>。"
                )
                action = "blocked_lock"

        # 3. Smart Risk Gate (v2.8): allow clean first-time claims automatically, hold risky claims for owner approval
        if send_text is None:
            mode = (db.get_setting("disney_otp_mode", "smart") or "smart").strip().lower()
            risk_profile = db.get_disney_user_risk_profile(s_id, now_ts=now_val)
            decision, reason = evaluate_disney_claim_risk(mode, risk_profile, is_owner=(int(s_id) == owner_id))
            if decision == "require_approval":
                peek = db.peek_latest_disney_passcode(now_ts=now_val)
                req_row, is_dup = db.create_disney_approval_request(
                    s_id,
                    s_uname,
                    s_name,
                    chat_id,
                    msg_id,
                    reason,
                    passcode_id=(peek["id"] if peek else None),
                    ttl_sec=600,
                    now_ts=now_val,
                )
                action = "pending_approval"
                if is_dup:
                    send_text = f"🛡️ {mention} 您的领码申请（<code>#{req_row['id']}</code>）已在等待车主审批，请勿重复发送。"
                else:
                    send_text = (
                        f"🛡️ {mention} 本次领码触发安全复核（{esc(reason)}），"
                        f"已通知车主审批（申请 <code>#{req_row['id']}</code>），请稍候。"
                    )
                    code_hint = (
                        f"<code>{esc(peek['code'])}</code>（已入箱待领）"
                        if peek
                        else "暂未入箱（批准后将自动实时收取）"
                    )
                    owner_card = (
                        f"🔐 <b>Disney+ 领码风控复核（#{req_row['id']}）</b>\n\n"
                        f"• 申请人：{mention}（ID: <code>{int(s_id)}</code>）\n"
                        f"• 触发原因：<b>{esc(reason)}</b>\n"
                        f"• 历史档案：24h 已领 {risk_profile['claims_24h']} 次｜"
                        f"🇸🇬 合规 {risk_profile['sg_logins']} 次｜🚨 非SG违规 {risk_profile['non_sg_warns']} 次\n"
                        f"• 当前待领验证码：{code_hint}\n\n"
                        "💡 确认是本人正常登录再点批准；疑似改密/改邮箱或违规惯犯可直接拒绝。"
                    )
                    owner_btns = [
                        [
                            {"text": "✅ 批准发群 @他", "callback_data": f"dcode:approve:{req_row['id']}"},
                            {"text": "❌ 拒绝", "callback_data": f"dcode:reject:{req_row['id']}"},
                        ]
                    ]

        # 4. Try immediate atomic claim of newest buffered OTP
        if send_text is None:
            claimed = db.claim_latest_disney_passcode(s_id, s_uname, s_name, now_ts=now_val)
            if claimed:
                if DISNEY_WAIT_CLAIM and int(DISNEY_WAIT_CLAIM["user_id"]) == int(s_id):
                    DISNEY_WAIT_CLAIM = None
                send_text = format_disney_claimed_code_msg(claimed, cfg=cfg)
                action = "claimed"
            else:
                # 5. Register 2-min real-time wait reservation and wake Gmail IMAP immediately
                prev_notice = 0.0
                if DISNEY_WAIT_CLAIM and int(DISNEY_WAIT_CLAIM["user_id"]) == int(s_id):
                    prev_notice = float(DISNEY_WAIT_CLAIM.get("last_notice_at") or 0.0)
                should_notify = (now_val - prev_notice) >= 10.0
                DISNEY_WAIT_CLAIM = {
                    "user_id": int(s_id),
                    "username": norm_username(s_uname),
                    "display_name": (s_name or "").strip()[:80],
                    "chat_id": int(chat_id),
                    "reply_to": msg_id,
                    "created_at": now_val,
                    "expires_at": now_val + DISNEY_WAIT_TTL_SEC,
                    "last_notice_at": now_val if should_notify else prev_notice,
                }
                DISNEY_WAKE_EVENT.set()
                action = "waiting"
                if should_notify:
                    allowed_cc, allowed_label = get_disney_allowed_region(cfg)
                    step3 = (
                        f"\n3️⃣ 登录前请务必确认已切换至 <b>{esc(allowed_label)} 节点</b>。"
                        if allowed_cc != "ANY"
                        else ""
                    )
                    send_text = (
                        f"⏳ {mention} 已登记 <b>Disney+ 实名领码请求</b>（实时收信中，最多等待 2 分钟）\n\n"
                        "1️⃣ 若还没点发送，请现在在 Disney+ 页面点击发送一次性验证码；\n"
                        "2️⃣ 邮件到达后机器人会自动在本群 <b>@你</b> 回复验证码；"
                        f"{step3}"
                    )

    if send_text:
        send_tg(token, chat_id, send_text, reply_to=msg_id)
    if owner_card:
        send_tg(token, owner_id, owner_card, buttons=owner_btns)
    log.info("Disney+ /code by user=%s (@%s) -> action=%s", s_id, norm_username(s_uname), action)
    return action


def resolve_disney_approval_action(cfg, state, db: CarpoolDB, req_id, approve, now_ts=None):
    """Execute owner's approve/reject button click for a Disney+ /code risk review request."""
    global DISNEY_WAIT_CLAIM
    token = cfg["TG_BOT_TOKEN"]
    now_val = float(time.time() if now_ts is None else now_ts)
    new_st = "approved" if approve else "rejected"
    ok, req = db.resolve_disney_approval_request(req_id, new_st, now_ts=now_val)
    if not req:
        return False, "申请记录不存在", None
    if not ok:
        return False, f"该申请已处理（当前状态：{req.get('status')}）", req

    mention = format_tg_mention_html(
        req.get("tg_user_id"),
        req.get("tg_username", ""),
        req.get("tg_display_name", ""),
    )
    target_chat = int(req["chat_id"])
    reply_mid = req.get("reply_to_msg_id")

    if not approve:
        send_tg(
            token,
            target_chat,
            f"❌ {mention} 本次 Disney+ 领码申请（<code>#{req['id']}</code>）未获车主批准，如有疑问请私聊车主。",
            reply_to=reply_mid,
        )
        return True, "已拒绝并通知群内", req

    # Approved -> deliver buffered OTP immediately or open 2-min real-time wait
    deliver_text = None
    delivered_now = False
    with DISNEY_CLAIM_LOCK:
        claimed = db.claim_latest_disney_passcode(
            req["tg_user_id"],
            req.get("tg_username", ""),
            req.get("tg_display_name", ""),
            now_ts=now_val,
        )
        if claimed:
            if DISNEY_WAIT_CLAIM and int(DISNEY_WAIT_CLAIM["user_id"]) == int(req["tg_user_id"]):
                DISNEY_WAIT_CLAIM = None
            deliver_text = format_disney_claimed_code_msg(claimed, cfg=cfg)
            delivered_now = True
        else:
            DISNEY_WAIT_CLAIM = {
                "user_id": int(req["tg_user_id"]),
                "username": req.get("tg_username", ""),
                "display_name": req.get("tg_display_name", ""),
                "chat_id": target_chat,
                "reply_to": reply_mid,
                "created_at": now_val,
                "expires_at": now_val + DISNEY_WAIT_TTL_SEC,
                "last_notice_at": now_val,
            }
            DISNEY_WAKE_EVENT.set()
            allowed_cc, allowed_label = get_disney_allowed_region(cfg)
            region_hint = f"；请确保已开 {html_lib.escape(allowed_label)} 节点" if allowed_cc != "ANY" else ""
            deliver_text = (
                f"✅ 车主已批准 {mention} 的领码申请（<code>#{req['id']}</code>），"
                f"正在实时收取邮箱验证码（最多等待 2 分钟，邮件到达后将自动在本群 @你 回复{region_hint}）。"
            )

    if deliver_text:
        send_tg(token, target_chat, deliver_text, reply_to=reply_mid)
    note = "已批准并立即发码至群内" if delivered_now else "已批准并开启 2 分钟实时等码"
    return True, note, req


def format_disney_log_report(db: CarpoolDB, violations_only=False):
    esc = html_lib.escape
    st = db.disney_audit_stats()
    title = "🚨 <b>Disney+ 非新加坡违规记录</b>" if violations_only else "📋 <b>Disney+ 登录与合规审计日志</b>"
    lines = [
        title,
        f"• 累计领码：{st['total_claimed']} 次（当前待领：{st['pending_codes']}）",
        f"• 累计登录：{st['total_logins']} 次（🇸🇬 合规 {st['sg_logins']} ｜ 🚨 非新加坡 {st['non_sg_warnings']}，其中无人领码 {st['unattributed_non_sg']}）",
    ]
    lb = db.disney_violation_leaderboard(limit=10)
    if lb:
        lines.append("\n🏆 <b>非新加坡违规统计</b>：")
        for row in lb:
            m = format_tg_mention_html(row.get("tg_user_id"), row.get("tg_username", ""), row.get("tg_display_name", ""))
            lines.append(f"• {m}：<b>{row['warn_cnt']} 次</b>（最近 {esc(row.get('last_at') or '')}）")
    recents = db.recent_disney_logins(limit=15 if violations_only else 12, violations_only=violations_only)
    lines.append("\n🕒 <b>最近记录</b>：" if recents else "\n🕒 暂无登录审计记录。")
    for r in recents:
        is_sg = int(r.get("is_sg", 0))
        icon = "✅" if is_sg == 1 else ("🚨" if is_sg == 0 else "❓")
        cc = (r.get("country_code") or "").strip()
        flag = country_code_flag(cc)
        loc = (r.get("location") or "未知").strip()
        loc_disp = f"{flag} {loc}".strip()
        if r.get("tg_user_id"):
            who = format_tg_mention_html(r.get("tg_user_id"), r.get("tg_username", ""), r.get("tg_display_name", ""))
            delay = f"+{r['claim_delay_sec']}s" if r.get("claim_delay_sec") is not None else ""
            warn_s = f" [第{r['warning_no']}次警告]" if is_sg == 0 and r.get("warning_no") else ""
            who_disp = f"{who} {delay}{warn_s}".strip()
        else:
            who_disp = "<i>无人领码</i>"
        dev = (r.get("device") or "未知").strip()
        lines.append(f"{icon} <code>{esc((r.get('created_at') or '')[5:16])}</code>｜{who_disp}｜<b>{esc(loc_disp)}</b>｜{esc(dev)}")
    return "\n".join(lines)


def format_and_dispatch_disney(cfg, state, db: CarpoolDB, kind, info, subject, email_date, now_ts=None):
    global DISNEY_WAIT_CLAIM
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    disney_gid = get_disney_group_id(cfg, state)
    esc = html_lib.escape
    code = info.get("code")
    now_val = float(time.time() if now_ts is None else now_ts)

    if kind == "security_alert":
        summary = (info.get("summary") or "").strip()
        suspect_line = ""
        with DISNEY_CLAIM_LOCK:
            claim_row = db.match_recent_disney_claim(window_sec=DISNEY_ATTR_WINDOW_SEC, now_ts=now_val)
        if claim_row and claim_row.get("claimed_by_user_id"):
            sm = format_tg_mention_html(
                claim_row.get("claimed_by_user_id"),
                claim_row.get("claimed_by_username", ""),
                claim_row.get("claimed_by_name", ""),
            )
            delay_s = max(0, int(round(now_val - float(claim_row.get("claimed_at") or now_val))))
            suspect_line = (
                f"\n🕵️ <b>疑似关联操作人</b>：{sm}（ID: <code>{claim_row['claimed_by_user_id']}</code>，"
                f"{delay_s} 秒前领取过验证码）\n"
                "⚡ 如非本人操作，请立即重置密码并点击 <b>Log out of all devices</b>！"
            )
        summary_line = f"\n详情：<b>{esc(summary)}</b>" if summary else ""
        text = (
            "🚨 <b>Disney+ 账号高优安全警报（仅私发车主）</b>\n\n"
            f"主题：{esc(subject)}{summary_line}\n"
            f"时间：{esc(email_date or '')}{suspect_line}\n\n"
            "<i>安全类邮件绝不转发至车友群，请立即核查账号安全。</i>"
        )
        send_tg(token, owner_id, text)
    elif kind == "mydisney_otp_blocked":
        reason = (info.get("reason") or "高危 MyDisney 账户管理验证码").strip()
        summary = (info.get("summary") or "").strip()
        suspect_line = ""
        with DISNEY_CLAIM_LOCK:
            claim_row = db.match_recent_disney_claim(window_sec=DISNEY_ATTR_WINDOW_SEC, now_ts=now_val)
            wait_cur = DISNEY_WAIT_CLAIM if (DISNEY_WAIT_CLAIM and now_val < float(DISNEY_WAIT_CLAIM.get("expires_at", 0))) else None
        if wait_cur and wait_cur.get("user_id"):
            wm = format_tg_mention_html(wait_cur.get("user_id"), wait_cur.get("username", ""), wait_cur.get("display_name", ""))
            suspect_line = f"\n🕵️ <b>当前正在等码</b>：{wm}（ID: <code>{wait_cur['user_id']}</code>）"
        elif claim_row and claim_row.get("claimed_by_user_id"):
            sm = format_tg_mention_html(
                claim_row.get("claimed_by_user_id"),
                claim_row.get("claimed_by_username", ""),
                claim_row.get("claimed_by_name", ""),
            )
            delay_s = max(0, int(round(now_val - float(claim_row.get("claimed_at") or now_val))))
            suspect_line = (
                f"\n🕵️ <b>近期领码线索</b>：{sm}（ID: <code>{claim_row['claimed_by_user_id']}</code>，"
                f"{delay_s} 秒前领取过验证码）"
            )
        summary_line = f"\n摘要：{esc(summary)}" if summary else ""
        text = (
            "🛑 <b>已硬拦截高危 MyDisney 验证码（未入库、未发群）</b>\n\n"
            f"• 拦截原因：<b>{esc(reason)}</b>\n"
            f"• 邮件主题：{esc(subject)}{summary_line}\n"
            f"• 时间：{esc(email_date or '')}{suspect_line}\n\n"
            "<i>🛡️ 如非你本人登录 my.disney.com 修改邮箱/密码，请提高警惕并检查群内近期领码记录（/disneylog）。</i>"
        )
        send_tg(token, owner_id, text)
    elif kind in ("household", "passcode"):
        # v2.7: Never auto-broadcast OTP to group! Store pending and deliver only on explicit /code claim.
        deliver_chat = None
        deliver_reply = None
        deliver_text = None
        stored_id = None
        with DISNEY_CLAIM_LOCK:
            stored = db.store_disney_passcode(
                kind,
                code,
                subject=subject,
                email_date=email_date,
                ttl_sec=900,
                now_ts=now_val,
            )
            stored_id = stored["id"] if stored else None
            if DISNEY_WAIT_CLAIM and now_val >= float(DISNEY_WAIT_CLAIM.get("expires_at", 0)):
                DISNEY_WAIT_CLAIM = None
            if DISNEY_WAIT_CLAIM and now_val < float(DISNEY_WAIT_CLAIM.get("expires_at", 0)):
                w = DISNEY_WAIT_CLAIM
                claimed = db.claim_latest_disney_passcode(
                    w["user_id"],
                    w.get("username", ""),
                    w.get("display_name", ""),
                    now_ts=now_val,
                )
                DISNEY_WAIT_CLAIM = None
                if claimed:
                    deliver_chat = w["chat_id"]
                    deliver_reply = w.get("reply_to")
                    deliver_text = format_disney_claimed_code_msg(claimed, cfg=cfg)
        if deliver_text and deliver_chat:
            send_tg(token, deliver_chat, deliver_text, reply_to=deliver_reply)
            log.info("Auto-delivered Disney+ %s (id=%s) to waiting claimer in chat=%s", kind, stored_id, deliver_chat)
        else:
            log.info("Buffered Disney+ %s (id=%s) awaiting /code claim (auto-broadcast disabled).", kind, stored_id)
    elif kind == "new_login":
        loc = (info.get("location") or "").strip()
        cc = (info.get("country_code") or "").strip().upper()
        flag = country_code_flag(cc)
        loc_disp = f"{flag} {loc}".strip() if loc else "未知"
        dev = (info.get("device") or "").strip() or "未知"
        ltime = (info.get("login_time") or "").strip() or (email_date or "未知")
        allowed_cc, allowed_label = get_disney_allowed_region(cfg)
        is_sg = classify_disney_is_sg(loc, cc, allowed_cc=allowed_cc, allowed_label=allowed_label)

        with DISNEY_CLAIM_LOCK:
            claim_row = db.match_recent_disney_claim(window_sec=DISNEY_ATTR_WINDOW_SEC, now_ts=now_val)
            audit = db.record_disney_login_audit(
                dev,
                loc,
                cc,
                ltime,
                is_sg,
                claim_row=claim_row,
                now_ts=now_val,
            )

        target = disney_gid or owner_id
        has_user = bool(audit and audit.get("tg_user_id"))
        mention = (
            format_tg_mention_html(
                audit.get("tg_user_id"),
                audit.get("tg_username", ""),
                audit.get("tg_display_name", ""),
            )
            if has_user
            else ""
        )
        delay_s = audit.get("claim_delay_sec") if audit else None
        delay_txt = f"（领码后 {delay_s} 秒登录）" if delay_s is not None else ""

        if is_sg == 1:
            if has_user:
                text = (
                    "✅ <b>Disney+ 新设备登录确认</b>\n\n"
                    f"• 成员：{mention}{delay_txt}\n"
                    f"• 登录地：<b>{esc(loc_disp)}</b>\n"
                    f"• 设备：<b>{esc(dev)}</b>\n"
                    f"• 时间：{esc(ltime)}"
                )
            else:
                text = (
                    "📍 <b>Disney+ 新设备登录提醒（未见领码记录）</b>\n\n"
                    f"• 登录地：<b>{esc(loc_disp)}</b>\n"
                    f"• 设备：<b>{esc(dev)}</b>\n"
                    f"• 时间：{esc(ltime)}\n"
                    "<i>ℹ️ 近 10 分钟无人发送 /code 领码，可能为密码直登。</i>"
                )
            send_tg(token, target, text)
        elif is_sg == 0:
            warn_no = int(audit.get("warning_no") or 1) if audit else 1
            lbl = esc(allowed_label)
            if has_user:
                group_text = (
                    f"🚨 <b>非{lbl}节点登录警告（第 {warn_no} 次）</b>\n\n"
                    f"• 关联成员：{mention}{delay_txt}\n"
                    f"• 检测到登录地：<b>{esc(loc_disp)}</b>（要求：<b>{lbl} 节点</b>）\n"
                    f"• 设备：<b>{esc(dev)}</b>\n"
                    f"• 时间：{esc(ltime)}\n\n"
                    f"⚠️ <b>请立即切换至 {lbl} 节点并重新登录！</b>\n"
                    f"长期或多次使用非{lbl}节点会触发 Disney+ 同户/风控锁号，请务必遵守车队规则。"
                )
                send_tg(token, target, group_text)
                if target != owner_id:
                    owner_text = (
                        f"🚨 <b>[抄送管理员] Disney+ 非{lbl}节点违规（第 {warn_no} 次）</b>\n\n"
                        f"• 成员：{mention}（ID: <code>{audit['tg_user_id']}</code>）\n"
                        f"• 领码耗时：{delay_s if delay_s is not None else '?'} 秒\n"
                        f"• 登录地：<b>{esc(loc_disp)}</b>\n"
                        f"• 设备：<b>{esc(dev)}</b>\n"
                        f"• 时间：{esc(ltime)}\n\n"
                        "💡 发 <code>/disneylog</code> 可查看全部登录与违规统计。"
                    )
                    send_tg(token, owner_id, owner_text)
            else:
                group_text = (
                    f"🚨 <b>非{lbl}节点异常登录警告（无人领码）</b>\n\n"
                    f"• 检测到登录地：<b>{esc(loc_disp)}</b>（要求：<b>{lbl} 节点</b>）\n"
                    f"• 设备：<b>{esc(dev)}</b>\n"
                    f"• 时间：{esc(ltime)}\n\n"
                    f"⚠️ 近 10 分钟内无群友发送 <code>/code</code> 领码（疑似密码直登或账号外泄），请相关车友立即切换至 {lbl} 节点并重登！"
                )
                send_tg(token, target, group_text)
                if target != owner_id:
                    owner_text = (
                        f"🚨 <b>[抄送管理员] Disney+ 非{lbl}异常登录（无人领码）</b>\n\n"
                        f"• 登录地：<b>{esc(loc_disp)}</b>\n"
                        f"• 设备：<b>{esc(dev)}</b>\n"
                        f"• 时间：{esc(ltime)}\n\n"
                        "⚠️ 近 10 分钟无人发送 <code>/code</code>，疑似密码直登或账号外泄，建议视情况全员踢下线并改密（<code>/disneylog</code> 可查明细）。"
                    )
                    send_tg(token, owner_id, owner_text)
        else:
            # Unknown/unparsed location -> neutral notice, never false-accuse
            who_line = f"• 关联成员：{mention}{delay_txt}\n" if has_user else ""
            text = (
                "📍 <b>Disney+ 新设备登录提醒</b>\n\n"
                f"{who_line}"
                f"• 登录地：<b>{esc(loc_disp)}</b>\n"
                f"• 设备：<b>{esc(dev)}</b>\n"
                f"• 时间：{esc(ltime)}"
            )
            send_tg(token, target, text)
    else:
        return

    with STATE_LOCK:
        st = state.setdefault("disney_stats", {"passcode": 0, "household": 0, "new_login": 0, "security_alert": 0})
        st[kind] = int(st.get(kind, 0)) + 1
        save_state(state)
    log.info(
        "Dispatched Disney+ email kind=%s target=%s subject=%r",
        kind,
        owner_id if kind in ("security_alert", "mydisney_otp_blocked") else (disney_gid or owner_id),
        subject,
    )


def check_gmail_disney_once(M, cfg, state, db: CarpoolDB):
    typ, _ = M.select("INBOX", readonly=True)
    if typ != "OK":
        raise RuntimeError("Gmail INBOX select failed")

    with STATE_LOCK:
        inited = bool(state.get("disney_initialized"))
        last_uid = int(state.get("disney_last_uid") or 0)
        seen_set = set(str(x) for x in state.get("disney_seen_uids", []))

    if not inited or last_uid <= 0:
        typ, data = M.uid("SEARCH", None, "ALL")
        if typ != "OK":
            raise RuntimeError("Gmail UID SEARCH ALL failed")
        uids = [int(u) for u in (data[0].split() if data and data[0] else []) if u.isdigit()]
        max_uid = max(uids) if uids else 0
        recent_uids = [str(u) for u in uids[-200:]]
        with STATE_LOCK:
            state["disney_last_uid"] = max_uid
            state["disney_seen_uids"] = recent_uids
            state["disney_initialized"] = True
            if not state.get("disney_group_chat_id") and cfg.get("TG_DISNEY_GROUP_CHAT_ID"):
                state["disney_group_chat_id"] = int(cfg["TG_DISNEY_GROUP_CHAT_ID"])
            save_state(state)
        log.info(
            "Gmail Disney+ initialized: baseline max_uid=%s (total=%s), skipped historical emails.",
            max_uid,
            len(uids),
        )
        return

    typ, data = M.uid("SEARCH", None, f"UID {last_uid + 1}:*")
    if typ != "OK":
        raise RuntimeError("Gmail incremental UID SEARCH failed")
    raw_uids = [int(u) for u in (data[0].split() if data and data[0] else []) if u.isdigit()]
    new_uids = sorted(u for u in raw_uids if u > last_uid and str(u) not in seen_set)
    if not new_uids:
        return

    for uid_int in new_uids:
        uid_str = str(uid_int)
        ftyp, fdata = M.uid("FETCH", uid_str.encode(), "(RFC822)")
        if ftyp != "OK" or not fdata or not isinstance(fdata[0], tuple):
            continue
        msg = email.message_from_bytes(fdata[0][1])
        sender_raw = decode_mime(msg.get("From", ""))
        sender_addr = parseaddr(sender_raw)[1]
        subject = decode_mime(msg.get("Subject", ""))
        email_date = decode_mime(msg.get("Date", ""))
        plain, html_raw = extract_bodies(msg)

        kind, info = classify_disney_email(sender_addr, subject, plain, html_raw)

        with STATE_LOCK:
            state["disney_last_uid"] = max(int(state.get("disney_last_uid") or 0), uid_int)
            s_list = list(state.get("disney_seen_uids", []))
            if uid_str not in s_list:
                s_list.append(uid_str)
            state["disney_seen_uids"] = s_list[-200:]
            save_state(state)

        if kind:
            format_and_dispatch_disney(cfg, state, db, kind, info, subject, email_date)


def gmail_disney_worker_loop(cfg, state, db: CarpoolDB):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    auth_alert_sent = False

    while not STOP_EVENT.is_set():
        DISNEY_RECHECK_EVENT.clear()
        M = None
        try:
            cfg = load_env()
            gmail_host, gmail_port, gmail_email, gmail_pass, poll_sec = get_car_imap_cfg(cfg, "disney")

            if not gmail_email or not gmail_pass:
                with STATE_LOCK:
                    state["disney_imap_status"] = "disabled"
                    save_state(state)
                DISNEY_RECHECK_EVENT.wait(60)
                continue

            log.info("Connecting to Gmail IMAP %s:%s ...", gmail_host, gmail_port)
            ctx = ssl.create_default_context()
            M = imaplib.IMAP4_SSL(gmail_host, gmail_port, ssl_context=ctx, timeout=20)
            M.login(gmail_email, gmail_pass)
            log.info("Gmail IMAP login succeeded!")
            if auth_alert_sent:
                send_tg(token, owner_id, "✅ <b>Gmail (Disney+) IMAP 已恢复正常连线！</b>")
                auth_alert_sent = False

            with STATE_LOCK:
                state["disney_imap_status"] = "connected"
                state["disney_imap_last_ok"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                state["disney_imap_last_error"] = ""
                if not state.get("disney_group_chat_id") and cfg.get("TG_DISNEY_GROUP_CHAT_ID"):
                    state["disney_group_chat_id"] = int(cfg["TG_DISNEY_GROUP_CHAT_ID"])
                save_state(state)

            session_start = time.time()
            while not STOP_EVENT.is_set() and not DISNEY_RECHECK_EVENT.is_set():
                check_gmail_disney_once(M, cfg, state, db)
                with STATE_LOCK:
                    state["disney_imap_last_ok"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                    save_state(state)
                if time.time() - session_start > 1500:
                    log.info("Periodic 25-min Gmail IMAP session refresh.")
                    break
                wait_s = 3 if has_active_disney_wait() else poll_sec
                deadline = time.time() + wait_s
                while time.time() < deadline:
                    if STOP_EVENT.is_set() or DISNEY_RECHECK_EVENT.is_set():
                        break
                    if DISNEY_WAKE_EVENT.wait(min(0.5, max(0.05, deadline - time.time()))):
                        DISNEY_WAKE_EVENT.clear()
                        break
                if STOP_EVENT.is_set() or DISNEY_RECHECK_EVENT.is_set():
                    break
                typ, _ = M.noop()
                if typ != "OK":
                    raise RuntimeError("Gmail IMAP NOOP failed")

        except imaplib.IMAP4.error as e:
            err_str = str(e)
            log.error("Gmail IMAP error: %s", err_str)
            with STATE_LOCK:
                state["disney_imap_status"] = "auth_error" if "authentication" in err_str.lower() else "imap_error"
                state["disney_imap_last_error"] = err_str
                save_state(state)
            if "authentication" in err_str.lower():
                if not auth_alert_sent:
                    send_tg(token, owner_id, "⚠️ <b>Gmail (Disney+) IMAP 认证失败</b>，请检查应用专用密码或发 <code>/recheck</code> 重试。")
                    auth_alert_sent = True
                DISNEY_RECHECK_EVENT.wait(600)
            else:
                DISNEY_RECHECK_EVENT.wait(30)

        except Exception as e:
            log.error("Gmail IMAP connection error: %s", e)
            with STATE_LOCK:
                state["disney_imap_status"] = "reconnecting"
                state["disney_imap_last_error"] = str(e)
                save_state(state)
            DISNEY_RECHECK_EVENT.wait(30)
        finally:
            if M is not None:
                try:
                    M.logout()
                except Exception:
                    pass


def format_and_dispatch(cfg, state, db: CarpoolDB, kind, info, subject, plain, html_raw, email_date, car_id=1):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    cid = int(car_id)
    car = db.get_car(cid) if db else None
    group_id = car.get("group_chat_id") if car else None
    if not group_id and cid == 1:
        with STATE_LOCK:
            group_id = state.get("group_chat_id")
        if not group_id and cfg.get("TG_GROUP_CHAT_ID"):
            group_id = int(cfg["TG_GROUP_CHAT_ID"])
    car_tag = f"{cid}号车" + (f" · {car['group_title']}" if (car and car.get("group_title")) else "")

    requester, device, req_time = extract_request_meta(plain, html_raw)
    esc = html_lib.escape
    url = info.get("url")
    code = info.get("code")

    meta_lines = []
    if requester:
        meta_lines.append(f"👤 申請人：<b>{esc(requester)}</b>")
    if device:
        meta_lines.append(f"📱 裝置：<b>{esc(device)}</b>")
    if req_time:
        meta_lines.append(f"🕐 時間：{esc(req_time)}")
    elif email_date:
        meta_lines.append(f"🕐 郵件時間：{esc(email_date)}")
    meta_block = ("\n" + "\n".join(meta_lines)) if meta_lines else ""

    if kind == "temp_code":
        lines = ["🎬 <b>Netflix 暫時存取碼</b>"]
        if code:
            lines.append(f"\n🔢 驗證碼：<code>{esc(code)}</code>")
        if meta_block:
            lines.append(meta_block)
        if url:
            lines.append("\n⏳ 連結有效期約 15 分鐘，請申請本人點擊下方按鈕取得驗證碼：")
            buttons = [[{"text": "🔗 取得暫時存取碼", "url": url}]]
        else:
            lines.append("\n⚠️ 未擷取到連結，請聯繫車主查看信箱。")
            buttons = None
        target = group_id if group_id else owner_id
        send_tg(token, target, "\n".join(lines), buttons=buttons)

    elif kind == "login_code":
        lines = ["🔑 <b>Netflix 一次性登入碼</b>"]
        if code:
            lines.append(f"\n🔢 登入碼：<code>{esc(code)}</code>（點擊複製）")
        if meta_block:
            lines.append(meta_block)
        lines.append("\n⏳ 15 分鐘內有效，僅供登入觀看。")
        buttons = [[{"text": "🔗 開啟驗證連結", "url": url}]] if url else None
        target = group_id if group_id else owner_id
        send_tg(token, target, "\n".join(lines), buttons=buttons)

    elif kind == "household_update":
        lines = [
            f"🏠 <b>[{esc(car_tag)} · 僅車主可見] Netflix 更新同戶裝置請求</b>",
            f"📌 主旨：{esc(subject)}",
        ]
        if meta_block:
            lines.append(meta_block)
        if url:
            lines.append("\n⚠️ 為防合租互踢，此類請求不發往車友群。如確認需幫車友兜底更新，請點擊下方按鈕：")
            buttons = [[{"text": "🏠 確認更新同戶裝置", "url": url}]]
        else:
            buttons = None
        send_tg(token, owner_id, "\n".join(lines), buttons=buttons)

    elif kind == "security_alert":
        lines = [
            f"🚨 <b>[{esc(car_tag)} · 帳號安全告警 · 僅車主可見]</b>",
            f"📌 主旨：{esc(subject)}",
            f"🕐 時間：{esc(email_date or '未知')}",
            "\n⚠️ 偵測到 Netflix 密碼/郵箱/帳號敏感變動郵件，已攔截未進群，請盡快登入信箱確認！",
        ]
        send_tg(token, owner_id, "\n".join(lines))

    stat_key = "stats" if cid == 1 else f"car{cid}_stats"
    with STATE_LOCK:
        st = state.setdefault(stat_key, {"temp_code": 0, "login_code": 0, "household_update": 0, "security_alert": 0})
        st[kind] = int(st.get(kind, 0)) + 1
        save_state(state)
    log.info("Dispatched car=%s kind=%s target=%s subject=%r", cid, kind, group_id if kind in ("temp_code", "login_code") else owner_id, subject)


def build_qr_caption(db: CarpoolDB, car: dict, seats_list, headline, paid_seats=None):
    pay_info = car.get("pay_info") or ""
    price_line = format_price_summary(car, seats=seats_list)
    mentions = []
    for s in seats_list:
        mention = format_member_mention(s)
        mentions.append(f"• 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）{mention}｜到期：<code>{s['expire_date']}</code>")
    if paid_seats is None and car.get("car_id"):
        today = today_hkt()
        paid_seats = []
        for ps in db.list_seats(int(car["car_id"])):
            if ps["status"] != "active" or not ps["expire_date"]:
                continue
            try:
                if (date.fromisoformat(ps["expire_date"]) - today).days > 45:
                    paid_seats.append(ps)
            except Exception:
                pass
    paid_line = ""
    if paid_seats:
        paid_names = "、".join(f"车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）" for s in paid_seats)
        paid_line = f"\n\n✅ 本期已续费：{paid_names}"
    example_tip = (
        "\n📸 <b>截图要求（参考图二示例）</b>：请点开支付宝「账单详情」完整截图，<b>清晰露出「订单号」和「商家订单号」数字</b>（勿打码或裁切，方便自动核验秒续）。"
        if os.path.exists(PAY_EXAMPLE_PATH)
        else ""
    )
    return (
        f"💳 <b>{headline}</b>\n\n"
        + "\n".join(mentions)
        + paid_line
        + f"\n\n💰 费用标准：{price_line}\n"
        f"📌 {html_lib.escape(pay_info)}{example_tip}\n"
        f"<i>（可发 <code>{html_lib.escape(bot_cmd('/my'))}</code> 查个人车位与到期时间）</i>"
    )


def build_fallback_ping_text(db: CarpoolDB, car: dict, seats_list, headline):
    """Concise group reminder mentioning ONLY unpaid seats whose bot PM is unavailable."""
    price_line = format_price_summary(car, seats=seats_list)
    bm = html_lib.escape(bot_mention())
    mentions = []
    for s in seats_list:
        mention = format_member_mention(s)
        mentions.append(f"• 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）{mention}｜到期：<code>{s['expire_date']}</code>")
    return (
        f"⏰ <b>Netflix 续费提醒 — {headline}</b>\n\n"
        + "\n".join(mentions)
        + f"\n\n💰 费用标准：{price_line}\n"
        f"📌 收款二维码与截图示例请查看<b>群顶置顶消息</b>；付款后请上传完整付款截图到本群或私聊 {bm}。\n"
        f"<i>（私聊 {bm} 发送 <code>/start</code> 后，后续提醒将仅私聊发送，不再群内 @）</i>"
    )


def run_carpool_schedule_tick(cfg, state, db: CarpoolDB, force_preview_chat=None, target_car_id=None, now_override=None):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    now = now_override or now_hkt()
    today = now.date()

    cars = [db.get_car(target_car_id)] if target_car_id is not None else db.list_cars()
    cars = [c for c in cars if c]

    if force_preview_chat is not None:
        blocks = []
        for car in cars:
            cid = int(car["car_id"])
            seats = db.list_seats(cid)
            grace_days = max(1, int(car.get("grace_days") or 1))
            pay_info = car.get("pay_info") or ""
            gtitle = html_lib.escape(car.get("group_title") or car.get("name") or f"{cid}号车")
            due_lines = []
            for s in seats:
                if s["status"] != "active" or not s["expire_date"]:
                    continue
                days = (date.fromisoformat(s["expire_date"]) - today).days
                who = format_seat_identity_html(s, clickable=True)
                pm_tag = "｜PM已绑" if s.get("tg_user_id") else "｜未绑ID"
                p1 = format_price_num(calc_renewal_amount(car, s["expire_date"], 1, today=today))
                if days >= 0:
                    dtxt = f"剩 {days} 天"
                elif -days < grace_days:
                    dtxt = f"宽限中(逾期{-days}/{grace_days}天)"
                else:
                    dtxt = f"已逾期 {-days} 天"
                due_lines.append(
                    f"• 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）{who}：<code>{s['expire_date']}</code>（{dtxt}｜本期{p1}元{pm_tag}）"
                )
            if grace_days >= 5:
                grace_rule = f"• <b>T+{grace_days-2} / T+{grace_days-1}</b> 10:00 HKT：宽限期温和提醒（仅提醒未续费车友）；<b>T+{grace_days}</b> 12:00 HKT 宽限期满移群"
            elif grace_days >= 2:
                grace_rule = f"• <b>T+{grace_days-1}</b> 10:00 HKT：宽限期最后 1 天提醒（仅提醒未续费车友）；<b>T+{grace_days}</b> 12:00 HKT 宽限期满移群"
            else:
                grace_rule = f"• <b>T+{grace_days}</b> 12:00 HKT：逾期自动移群（已续费自动免催款）"
            blocks.append(
                f"🔔 <b>【{cid}号车】{gtitle} · 续费提醒排期</b>\n"
                "• <b>T-20</b> 10:00 HKT：发群收款码与截图示例并<b>自动置顶</b>（随付款原地刷新名单，全员结清自动取消置顶）\n"
                "• <b>T-7 / T-3 / T-1 / T-0</b> 10:00 HKT：仅提醒尚未续费车友（已开 PM 仅私聊，未开 PM 才群内 @；不重复发图刷屏）\n"
                f"{grace_rule}\n\n"
                + ("\n".join(due_lines) if due_lines else "当前无在期车位。")
                + f"\n\n💳 续费说明：{html_lib.escape(pay_info)}"
            )
        send_tg(token, force_preview_chat, "\n\n──────────────\n\n".join(blocks))
        return

    for car in cars:
        cid = int(car["car_id"])
        group_id = car.get("group_chat_id")
        if not group_id and cid == 1:
            with STATE_LOCK:
                group_id = state.get("group_chat_id")
        seats = db.list_seats(cid)
        pay_info = car.get("pay_info") or ""
        autokick = int(car.get("auto_kick_enabled", 1)) == 1
        grace_days = max(1, int(car.get("grace_days") or 1))
        car_label = car.get("group_title") or car.get("name") or f"{cid}号车"

        # 1. Renewal reminders at >= 10:00 HKT
        if now.hour >= 10:
            if grace_days <= 1:
                t0_label = "今天到期（明日 12:00 未续费将自动移群）"
            elif grace_days >= 5:
                t0_label = f"今天到期（老友宽限期 {grace_days} 天，请于宽限期内完成续费）"
            else:
                t0_label = f"今天到期（享 {grace_days} 天宽限期，请于宽限期内完成续费）"
            buckets = [
                (20, "reminded_20d", f"{html_lib.escape(car_label)} · 本季续费通知（附收款码与截图示例）", True,  True,  "all"),
                (7,  "reminded_7d",  "7 天后到期提醒",                   False, False, "fallback_only"),
                (3,  "reminded_3d",  "3 天后到期提醒",                   False, False, "fallback_only"),
                (1,  "reminded_1d",  "明天到期（最后 1 天）",             False, False, "fallback_only"),
                (0,  "reminded_0d",  t0_label,                           False, False, "fallback_only"),
            ]
            if grace_days >= 5:
                buckets.append(
                    (-(grace_days - 2), "reminded_grace_mid",  "老友宽限期提醒（距宽限截止还剩 2 天）", False, False, "fallback_only")
                )
                buckets.append(
                    (-(grace_days - 1), "reminded_grace_last", "老友宽限期最后 1 天（明日 12:00 宽限期结束）", False, False, "fallback_only")
                )
            elif grace_days >= 2:
                buckets.append(
                    (-(grace_days - 1), "reminded_grace_last", "宽限期最后 1 天（明日 12:00 宽限期结束）", False, False, "fallback_only")
                )

            for target_days, col, label, attach_qr_group, pin_group, group_mode in buckets:
                matched = []
                leaving_today = []
                for s in seats:
                    if s["status"] != "active" or not s["expire_date"]:
                        continue
                    try:
                        d_left = (date.fromisoformat(s["expire_date"]) - today).days
                    except Exception:
                        continue
                    if d_left == target_days and s.get(col) != s["expire_date"]:
                        if effective_intent(s) == "leave":
                            if target_days == 0:
                                leaving_today.append(s)
                            else:
                                db.mark_reminded(s["seat_no"], col, s["expire_date"], car_id=cid)
                        else:
                            matched.append(s)

                if leaving_today:
                    lines = [f"📋 <b>[{html_lib.escape(car_label)} · 今日到期下车提醒 · 仅车主可见]</b>\n以下车友已提前登记到期下车，Bot 未向其催款，明日 12:00 将自动移群："]
                    for s in leaving_today:
                        db.mark_reminded(s["seat_no"], col, s["expire_date"], car_id=cid)
                        who = format_seat_identity_html(s, clickable=True)
                        lines.append(f"• 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）{who}｜到期 <code>{s['expire_date']}</code>")
                    lines.append(f"\n💡 建议提前清理其 Netflix Profile，并在明天移群后改密发送 <code>/setpass {cid} 新密码 notify</code>。")
                    send_tg(token, owner_id, "\n".join(lines))

                if matched:
                    dm_delivered = []
                    group_fallback = []
                    for s in matched:
                        db.mark_reminded(s["seat_no"], col, s["expire_date"], car_id=cid)
                        dm_ok = False
                        if s["tg_user_id"]:
                            p_now = format_price_summary(car, expire_date=s["expire_date"])
                            dm_text = (
                                f"⏰ <b>【{html_lib.escape(car_label)}】续费提醒 — {label}</b>\n\n"
                                f"• 车位：<b>车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）</b>\n"
                                f"• 到期日期：<code>{s['expire_date']}</code>\n"
                                f"• 费用标准：{p_now}\n\n"
                                f"💳 {html_lib.escape(pay_info)}\n"
                                "📸 <i>请上传支付宝「账单详情」完整截图（保持「订单号」和「商家订单号」数字清晰，参考图二示例）。</i>"
                            )
                            dm_res, _ = send_qr_with_example(token, s["tg_user_id"], caption=dm_text)
                            dm_ok = bool(dm_res and dm_res.get("ok"))
                        if dm_ok:
                            dm_delivered.append(s)
                        else:
                            group_fallback.append(s)

                    pin_note = ""
                    group_note = ""
                    if group_id:
                        if group_mode == "all":
                            caption = build_qr_caption(db, car, matched, label)
                            if attach_qr_group:
                                grp_res, sent_mid = send_qr_with_example(token, group_id, caption=caption)
                            else:
                                grp_res = send_tg(token, group_id, caption)
                                sent_mid = (grp_res.get("result") or {}).get("message_id") if (grp_res and grp_res.get("ok")) else None
                            if pin_group and sent_mid:
                                pok, pdetail = pin_group_payment_msg(token, db, group_id, sent_mid, car_id=cid)
                                pin_note = "｜📌 已自动置顶" if pok else f"｜⚠️ 置顶失败({pdetail[:40]})"
                            group_note = f"群公告已发（{len(matched)} 位待续费）{pin_note}"
                        else:
                            if group_fallback:
                                ping_text = build_fallback_ping_text(db, car, group_fallback, label)
                                send_tg(token, group_id, ping_text)
                                fb_names = "、".join(f"车位{x['seat_no']}" for x in group_fallback)
                                group_note = f"群内仅 @ 未开 PM 的 {len(group_fallback)} 人（{fb_names}）"
                            else:
                                group_note = "全部已私聊送达，未打扰群聊"

                    dm_names = "、".join(f"车位{x['seat_no']}" for x in dm_delivered) if dm_delivered else "无"
                    send_tg(
                        token,
                        owner_id,
                        f"📋 <b>[{html_lib.escape(car_label)}]</b> 已自动发送【{label}】（待续费 {len(matched)} 人）\n"
                        f"• 私聊送达：{len(dm_delivered)} 人（{dm_names}）\n"
                        f"• 群聊动作：{group_note or '未绑定车友群'}",
                    )
                    log.info(
                        "Sent car=%s %dd reminder (mode=%s qr=%s pin=%s) matched=%d dm=%d fallback=%d",
                        cid, target_days, group_mode, attach_qr_group, pin_group,
                        len(matched), len(dm_delivered), len(group_fallback),
                    )

        # 2. Grace-period expiry & auto-kick at >= 12:00 HKT (T+1 for Car 1 & opted-out seats; T+grace_days for veteran unpaid seats)
        kicked_any = False
        if now.hour >= 12:
            for s in seats:
                if s["status"] != "active" or not s["expire_date"]:
                    continue
                try:
                    d_left = (date.fromisoformat(s["expire_date"]) - today).days
                except Exception:
                    continue
                was_leave = (effective_intent(s) == "leave")
                kick_threshold = -1 if was_leave else -grace_days
                if d_left <= kick_threshold and s.get("kicked_for_expire") != s["expire_date"]:
                    kicked_any = True
                    who = format_seat_identity_html(s, clickable=True)
                    db.mark_expired_kicked(s["seat_no"], s["expire_date"], car_id=cid)
                    grace_txt = f"（已满 {grace_days} 天老友宽限期）" if (not was_leave and grace_days > 1) else ""
                    if autokick and group_id and s["tg_user_id"]:
                        ok, detail = kick_from_group(token, group_id, s["tg_user_id"])
                        if ok:
                            send_tg(
                                token,
                                group_id,
                                f"📢 <b>车位到期通知</b>：车位 {s['seat_no']}（{who}）已于 <code>{s['expire_date']}</code> 到期{'（已登记下车）' if was_leave else ('且未续费' + grace_txt)}，已移出本群。感谢合租，后会有期～",
                            )
                            send_tg(
                                token,
                                owner_id,
                                f"🚪 <b>[{html_lib.escape(car_label)}] 已自动移出到期车友</b>\n• 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）{who}\n• 原到期日：<code>{s['expire_date']}</code>{grace_txt}\n\n💡 建议改密后发 <code>/setpass {cid} 新密码 notify</code> 同步给在期车友；如有新人补位可发 <code>/setseat {cid}:{s['seat_no']} @新人</code>。",
                            )
                        else:
                            send_tg(
                                token,
                                owner_id,
                                f"⚠️ <b>[{html_lib.escape(car_label)}] 车位 {s['seat_no']}（{who}）已逾期（{s['expire_date']}）{grace_txt}</b>，自动移群失败（<code>{html_lib.escape(detail)}</code>），请确认 Bot 为群管理员或手动移出。",
                            )
                    else:
                        reason = "已关闭自动移群" if not autokick else ("尚未绑定该车友数字 ID" if not s["tg_user_id"] else "未绑定车友群")
                        send_tg(
                            token,
                            owner_id,
                            f"⚠️ <b>[{html_lib.escape(car_label)}] 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])} / {who}）已逾期</b>（<code>{s['expire_date']}</code>{grace_txt}），因{reason}未能自动移出，请手动处理。",
                        )
        if kicked_any:
            maybe_unpin_if_all_paid(token, db, car_id=cid, today=today)


def scheduler_loop(cfg, state, db: CarpoolDB):
    STOP_EVENT.wait(15)
    while not STOP_EVENT.is_set():
        try:
            run_carpool_schedule_tick(cfg, state, db)
        except Exception as e:
            log.error("Carpool scheduler error: %s", e)
        if REMIND_NOW_EVENT.wait(300):
            REMIND_NOW_EVENT.clear()


# =====================================================================
# Alipay Payment Screenshot Auto-Verify & Auto-Approve Engine (v2.6)
# =====================================================================

def download_tg_file(token, file_id, max_bytes=12 * 1024 * 1024):
    """Download a Telegram photo/document by file_id into bytes."""
    r = tg_api(token, "getFile", {"file_id": file_id}, timeout=15)
    if not r or not r.get("ok"):
        raise RuntimeError(f"getFile failed: {r}")
    fpath = (r.get("result") or {}).get("file_path") or ""
    if not fpath:
        raise RuntimeError("empty file_path from getFile")
    url = f"https://api.telegram.org/file/bot{token}/{fpath}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 StreamingCarpoolBot/3.2"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise RuntimeError("image exceeds max_bytes limit")
    return data


def _extract_order_candidates_from_text(txt):
    """Parse Alipay trade_no (24-32 digits starting with YYYYMMDD) and fallback out_trade_no from OCR text."""
    trade_nos = []
    out_trade_nos = []
    wechat_detected = False
    for ln in (txt or "").splitlines():
        compact = re.sub(r"(?<=\d)[\s\-](?=\d)", "", ln)
        for m in re.findall(r"\d{18,36}", compact):
            # Ignore WeChat Pay transaction IDs (start with 420000...)
            if m.startswith("420000") and len(m) >= 24:
                wechat_detected = True
                continue
            if re.match(r"^20[2-3]\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{16,24}$", m):
                if m not in trade_nos:
                    trade_nos.append(m)
            elif 18 <= len(m) <= 32:
                if m not in out_trade_nos:
                    out_trade_nos.append(m)
    return trade_nos, out_trade_nos, wechat_detected


def ocr_extract_alipay_candidates(img_bytes):
    """Run local Tesseract OCR with contrast/dark-mode preprocessing to extract Alipay order numbers."""
    from PIL import Image, ImageOps, ImageEnhance, ImageStat

    im = Image.open(io.BytesIO(img_bytes))
    g = ImageOps.grayscale(im)
    w, h = g.size
    if w < 1000:
        scale = min(3.0, 1200.0 / max(1, w))
        g = g.resize((int(w * scale), int(h * scale)), Image.LANCZOS)

    mean_luma = ImageStat.Stat(g).mean[0]
    if mean_luma < 110:
        g = ImageOps.invert(g)
    g = ImageEnhance.Contrast(g).enhance(1.6)

    def _run_tess(pil_img, psm):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            pil_img.save(tf.name)
            tmp_path = tf.name
        try:
            p = subprocess.run(
                ["tesseract", tmp_path, "stdout", "-l", "eng", "--psm", str(psm)],
                capture_output=True,
                text=True,
                timeout=18,
            )
            return p.stdout or ""
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    txt1 = _run_tess(g, 6)
    trade_nos, out_trade_nos, wechat = _extract_order_candidates_from_text(txt1)
    if not trade_nos and not out_trade_nos and not wechat:
        txt2 = _run_tess(g, 4)
        trade_nos, out_trade_nos, wechat = _extract_order_candidates_from_text(txt2)
    return trade_nos, out_trade_nos, wechat


def verify_alipay_via_panel(cfg, trade_no="", out_trade_no=""):
    """Call main panel read-only Alipay verify endpoint (merchant keys never leave panel)."""
    url = (cfg.get("ALIPAY_VERIFY_URL") or "").strip()
    token = (cfg.get("ALIPAY_VERIFY_TOKEN") or "").strip()
    if not url or not token:
        return False, None, "not_configured"

    payload = {}
    if trade_no:
        payload["trade_no"] = str(trade_no).strip()
    elif out_trade_no:
        payload["out_trade_no"] = str(out_trade_no).strip()
    else:
        return False, None, "missing_order_no"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
            "User-Agent": "Mozilla/5.0 StreamingCarpoolBot/3.2",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=14) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        return True, body, ""
    except urllib.error.HTTPError as e:
        try:
            err_body = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            err_body = ""
        return False, None, f"HTTP {e.code}: {err_body}"
    except Exception as e:
        return False, None, str(e)[:200]


def evaluate_alipay_auto_verify(cfg, db: CarpoolDB, seat, img_bytes, now=None):
    """
    Evaluate an uploaded payment image through OCR + Alipay official query + 6 anti-fraud gates.
    Returns dict: {"action": "auto_approve"|"manual", "reason": str, "badge": str, ...}
    """
    esc = html_lib.escape
    if not (cfg.get("ALIPAY_VERIFY_URL") or "").strip() or not (cfg.get("ALIPAY_VERIFY_TOKEN") or "").strip():
        return {"action": "manual", "reason": "disabled", "badge": ""}

    try:
        trade_nos, out_trade_nos, wechat = ocr_extract_alipay_candidates(img_bytes)
    except Exception as e:
        log.warning("Alipay OCR failed: %s", e)
        return {"action": "manual", "reason": "ocr_error", "badge": "\n⚠️ 本地 OCR 解析失败，已转人工核对。"}

    if wechat and not trade_nos:
        return {"action": "manual", "reason": "wechat", "badge": "\nℹ️ 识别为微信支付截图，请人工核对到账。"}

    if not trade_nos and not out_trade_nos:
        return {"action": "manual", "reason": "no_order_no", "badge": "\nℹ️ 未识别到支付宝订单号（可能为微信或裁剪图），请人工核对。"}

    # Try trade_no candidates first, then fallback to out_trade_no candidates
    queries = [("trade_no", tn) for tn in trade_nos[:2]] + [("out_trade_no", otn) for otn in out_trade_nos[:2]]
    api_err = ""
    found_resp = None
    any_ok = False
    for field, val in queries:
        ok, resp, err = verify_alipay_via_panel(cfg, **{field: val})
        if not ok or not isinstance(resp, dict) or not resp.get("ok"):
            api_err = err or str((resp or {}).get("error") or "api_error")
            continue
        any_ok = True
        if resp.get("found"):
            found_resp = resp
            break

    if not any_ok:
        return {
            "action": "manual",
            "reason": "api_error",
            "badge": f"\n⚠️ 支付宝自动验单接口暂不可达（{esc(api_err[:80])}），已转人工核对。",
        }

    if not found_resp:
        if trade_nos:
            return {
                "action": "manual",
                "reason": "not_found_suspect",
                "badge": (
                    f"\n🚨 <b>疑似假图 / 异常单号预警</b>：识别到支付宝单号 <code>{esc(trade_nos[0])}</code>，"
                    "但支付宝官方接口<b>查无此单</b>，请务必人工核查！"
                ),
            }
        return {
            "action": "manual",
            "reason": "not_found_generic",
            "badge": "\nℹ️ 支付宝官方接口未查到对应单号（可能为非支付宝截图），请人工核对。",
        }

    canon_tn = (found_resp.get("trade_no") or (trade_nos[0] if trade_nos else "")).strip()
    canon_otn = (found_resp.get("out_trade_no") or "").strip()
    trade_status = (found_resp.get("trade_status") or "").strip()
    pay_date = (found_resp.get("send_pay_date") or "").strip()
    try:
        amt = float(found_resp.get("total_amount") or 0)
    except Exception:
        amt = 0.0

    # Gate 1: Must be paid (TRADE_SUCCESS / TRADE_FINISHED)
    if not found_resp.get("paid"):
        return {
            "action": "manual",
            "reason": "unpaid",
            "badge": (
                f"\n🚨 <b>支付宝订单未成功</b>：单号 <code>{esc(canon_tn)}</code> 状态 <code>{esc(trade_status or 'UNKNOWN')}</code>"
                f"（金额 {amt:.2f} 元），未自动通过！"
            ),
        }

    # Gate 2: Replay protection (trade_no / out_trade_no already used)
    prev = db.find_verified_alipay_order(canon_tn, canon_otn)
    if prev:
        return {
            "action": "manual",
            "reason": "replay",
            "badge": (
                f"\n🚨 <b>重复单号拦截</b>：单号 <code>{esc(canon_tn)}</code>（{amt:.2f} 元）已于 "
                f"<code>{esc(prev['used_at'])}</code> 被车位 {prev['seat_no']} 自动核销过，禁止二次通过！"
            ),
        }

    # Gate 3: Seat must be active
    if seat.get("status") != "active":
        return {
            "action": "manual",
            "reason": "seat_inactive",
            "badge": (
                f"\n✅ <b>支付宝已验真</b>（实付 {amt:.2f} 元｜{esc(pay_date)}），"
                f"但车位状态为 <code>{esc(seat.get('status') or '')}</code>，请人工确认。"
            ),
        }

    # Gate 4: Payment timestamp freshness (within ALIPAY_MAX_AGE_DAYS, default 14d)
    max_age_days = max(1, int(cfg.get("ALIPAY_MAX_AGE_DAYS") or "14"))
    now_dt = now or now_hkt()
    if not pay_date:
        return {
            "action": "manual",
            "reason": "missing_pay_date",
            "badge": f"\n⚠️ <b>支付宝已验真</b>（实付 {amt:.2f} 元），但缺少支付时间，请人工确认。",
        }
    try:
        pay_dt = datetime.strptime(pay_date, "%Y-%m-%d %H:%M:%S").replace(tzinfo=now_dt.tzinfo)
    except Exception:
        return {
            "action": "manual",
            "reason": "bad_pay_date",
            "badge": f"\n⚠️ <b>支付宝已验真</b>（实付 {amt:.2f} 元｜时间格式异常 {esc(pay_date)}），请人工确认。",
        }
    age_sec = (now_dt - pay_dt).total_seconds()
    if age_sec > max_age_days * 86400 or age_sec < -900:
        return {
            "action": "manual",
            "reason": "stale",
            "badge": (
                f"\n⚠️ <b>旧订单未自动通过</b>：单号 <code>{esc(canon_tn)}</code> 实付 {amt:.2f} 元，"
                f"但支付时间为 <code>{esc(pay_date)}</code>（超出近 {max_age_days} 天窗口），请人工核对！"
            ),
        }

    # Gate 5: Exact match against per-car tiered quarterly schedule (1..12 quarters)
    cid = int(seat.get("car_id") or 1)
    car = db.get_car(cid) or {"quarter_price": 55.0, "promo_price": 0.0, "promo_cutoff_expire": "", "grace_days": 1}
    matched_q = 0
    for q in range(1, 13):
        expected_amt = calc_renewal_amount(car, seat.get("expire_date", ""), quarters=q, today=now_dt.date())
        if expected_amt > 0 and abs(amt - expected_amt) <= 0.01:
            matched_q = q
            break
    if matched_q <= 0:
        p1 = calc_renewal_amount(car, seat.get("expire_date", ""), quarters=1, today=now_dt.date())
        p2 = calc_renewal_amount(car, seat.get("expire_date", ""), quarters=2, today=now_dt.date())
        return {
            "action": "manual",
            "reason": "amount_mismatch",
            "badge": (
                f"\n✅ <b>支付宝已验真</b>：单号 <code>{esc(canon_tn)}</code> 实付 <b>{amt:.2f} 元</b>"
                f"（{esc(pay_date)}），但与本期标准（1季 {p1:g} 元 / 2季 {p2:g} 元）不符，请人工核对！"
            ),
        }

    # All 6 gates passed -> auto approve!
    return {
        "action": "auto_approve",
        "reason": "verified",
        "badge": "",
        "trade_no": canon_tn,
        "out_trade_no": canon_otn,
        "amount": amt,
        "quarters": matched_q,
        "pay_date": pay_date,
    }


def _process_payment_proof_worker(cfg, state, db: CarpoolDB, seat, proof_id, dup, file_id, chat_id, chat_type, s_id, s_uname, msg_id, caption):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    esc = html_lib.escape
    cid = int(seat.get("car_id") or 1)
    car = db.get_car(cid) or {}
    car_label = car.get("group_title") or car.get("name") or f"{cid}号车"
    gid = car.get("group_chat_id")
    if not gid and cid == 1:
        with STATE_LOCK:
            gid = state.get("group_chat_id")
    who_html = format_seat_identity_html(seat, clickable=True)

    ver = {"action": "manual", "reason": "disabled", "badge": ""}
    if (cfg.get("ALIPAY_VERIFY_URL") or "").strip() and (cfg.get("ALIPAY_VERIFY_TOKEN") or "").strip():
        try:
            img_bytes = download_tg_file(token, file_id)
            ver = evaluate_alipay_auto_verify(cfg, db, seat, img_bytes)
        except Exception as e:
            log.warning("Alipay auto-verify download/eval error for proof #%s: %s", proof_id, e)
            ver = {"action": "manual", "reason": "download_error", "badge": "\n⚠️ 下载截图自动验单失败，已转人工核对。"}

    if ver.get("action") == "auto_approve":
        tn = ver["trade_no"]
        otn = ver.get("out_trade_no", "")
        quarters = int(ver["quarters"])
        amt = float(ver["amount"])
        pay_date = ver["pay_date"]

        claimed_ord, prev_ord = db.claim_verified_alipay_order(
            tn, otn, seat["seat_no"], quarters, amt, pay_date, proof_id=proof_id, tg_user_id=s_id, car_id=cid
        )
        if not claimed_ord:
            ver = {
                "action": "manual",
                "reason": "replay_race",
                "badge": (
                    f"\n🚨 <b>重复单号拦截</b>：单号 <code>{esc(tn)}</code> 已被 "
                    f"{prev_ord.get('car_id', '?') if prev_ord else '?'}号车 车位 "
                    f"{prev_ord['seat_no'] if prev_ord else '?'} 核销过，禁止二次通过！"
                ),
            }
        else:
            proof_row, st = db.claim_payment_proof(proof_id, "auto_approved")
            if st != "claimed":
                log.warning("Proof #%s already handled (%s) during auto-approve", proof_id, st)
                return
            old_exp, new_exp, paid, updated = db.renew_seat(
                seat["seat_no"], quarters=quarters, amount_cny=amt, note=f"alipay_auto:{tn}", car_id=cid
            )
            upd_who = format_seat_identity_html(updated, clickable=True)
            receipt = (
                "✅ <b>支付宝自动核验通过 · 续费已生效</b>\n"
                f"• 车位：<b>车位 {updated['seat_no']}</b>（{esc(updated['profile_name'])}）{upd_who}\n"
                f"• 实付金额：<b>{amt:g} 元</b>（自动续期 <b>{quarters} 季 / {quarters*3} 个月</b>）\n"
                f"• 支付时间：<code>{esc(pay_date)}</code>\n"
                f"• 有效期：<code>{esc(old_exp)}</code> → <b><code>{esc(new_exp)}</code></b>\n"
                "感谢续费，祝观影愉快 🍿"
            )
            if chat_type != "private":
                send_tg(token, chat_id, receipt, reply_to=msg_id)
                if updated.get("tg_user_id"):
                    send_tg(token, updated["tg_user_id"], receipt)
            else:
                send_tg(token, chat_id, receipt, reply_to=msg_id)
                if gid:
                    send_tg(token, gid, receipt)

            owner_notice = (
                f"🤖 <b>[{esc(car_label)} · 支付宝自动核验通过 · 截图 #{proof_id}]</b>\n"
                f"• 车位：<b>车位 {updated['seat_no']}（{esc(updated['profile_name'])}）</b> {upd_who}\n"
                f"• 实付：<b>{amt:g} 元</b>（<b>{quarters} 季</b>）｜支付时间：<code>{esc(pay_date)}</code>\n"
                f"• 支付宝单号：<code>{esc(tn)}</code>\n"
                f"• 有效期：<code>{esc(old_exp)}</code> → <b><code>{esc(new_exp)}</code></b>\n"
                f"<i>已自动完成续期并通知车友；如需调整日期可用 /setexpire {cid}:{updated['seat_no']} YYYY-MM-DD。</i>"
            )
            send_tg(token, owner_id, owner_notice)
            refresh_live_survey(token, db, car_id=cid)
            maybe_unpin_if_all_paid(token, db, car_id=cid)
            log.info(
                "Auto-approved Alipay proof #%s car=%s seat=%s quarters=%s amt=%.2f trade_no=%s exp=%s->%s",
                proof_id, cid, updated["seat_no"], quarters, amt, tn, old_exp, new_exp,
            )
            return

    # Fallback to manual owner approval (with Alipay verification badge / warning attached)
    ocr_hint = (
        "\n💡 <i>提示：未识别到清晰订单号；下次请点开支付宝「账单详情」完整截屏并清晰露出【订单号】和【商家订单号】数字，系统即可秒级自动核验续期。</i>"
        if ver.get("reason") == "no_order_no"
        else ""
    )
    send_tg(
        token,
        chat_id,
        f"📩 已收到 <b>车位 {seat['seat_no']}（{esc(seat['profile_name'])}）</b> 的截图，已提交群主核对到账，确认后将自动顺延有效期～{ocr_hint}",
        reply_to=msg_id,
    )

    p1 = calc_renewal_amount(car, seat.get("expire_date", ""), quarters=1)
    p2 = calc_renewal_amount(car, seat.get("expire_date", ""), quarters=2)
    dup_warn = ""
    if dup:
        dup_warn = f"\n🚨 <b>重复图片警告</b>：此图片曾于 {dup['created_at']} 被 {dup.get('car_id', 1)}号车 车位 {dup['seat_no']} 提交过（状态：{dup['status']}）！"
    src_label = "车友群" if chat_type != "private" else "私聊"
    cap_line = f"\n💬 附言：{esc(caption[:120])}" if caption else ""
    badge = ver.get("badge") or ""
    review_caption = (
        f"💳 <b>[{esc(car_label)} · 待核对续费截图 #{proof_id}]</b>（来自{src_label}）\n"
        f"• 车位：<b>{cid}号车 车位 {seat['seat_no']}（{esc(seat['profile_name'])}）</b>\n"
        f"• 车友：{who_html}\n"
        f"• 当前到期：<code>{esc(seat['expire_date'])}</code>｜本期标准：1季 {p1:g} 元 / 2季 {p2:g} 元"
        f"{cap_line}{dup_warn}{badge}\n\n"
        "请核对手机收款到账后，直接点击下方按钮："
    )
    buttons = [
        [
            {"text": f"✅ 确认到账 · 续 1 季 ({p1:g}元)", "callback_data": f"pay:ok:{proof_id}:1"},
            {"text": f"✅ 续 2 季 ({p2:g}元)", "callback_data": f"pay:ok:{proof_id}:2"},
        ],
        [
            {"text": "❌ 忽略 / 非付款图", "callback_data": f"pay:no:{proof_id}"},
        ],
    ]
    send_tg_photo_file_id(token, owner_id, file_id, caption=review_caption, buttons=buttons)
    log.info(
        "Captured payment proof #%s (manual reason=%s) from car=%s seat=%s user=%s dup=%s",
        proof_id, ver.get("reason"), cid, seat["seat_no"], s_id, bool(dup),
    )


def handle_payment_photo(cfg, state, db: CarpoolDB, msg):
    """Capture payment screenshots from carpoolers across any bound Netflix car and route cleanly."""
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    chat = msg.get("chat", {})
    chat_id = chat.get("id")
    chat_type = chat.get("type", "")
    sender = msg.get("from", {})
    s_id = sender.get("id")
    s_uname = sender.get("username") or ""
    s_name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x).strip()
    msg_id = msg.get("message_id")
    caption = (msg.get("caption") or "").strip()

    if s_id == owner_id:
        return

    car = db.get_car_by_group(chat_id) if chat_type != "private" else None
    if chat_type != "private" and not car:
        return

    file_id = ""
    file_unique_id = ""
    photos = msg.get("photo")
    if photos:
        best = photos[-1]
        file_id = best.get("file_id", "")
        file_unique_id = best.get("file_unique_id", "")
    else:
        doc = msg.get("document")
        if doc and (doc.get("mime_type") or "").startswith("image/"):
            file_id = doc.get("file_id", "")
            file_unique_id = doc.get("file_unique_id", "")
    if not file_id:
        return

    if car:
        seat = db.find_seat_by_user(s_id, s_uname, tg_display_name=s_name, car_id=car["car_id"])
    else:
        hits = db.find_seats_by_user(s_id, s_uname, tg_display_name=s_name)
        if not hits:
            return
        # If user is on multiple cars in DM, prefer the active seat expiring soonest
        hits.sort(key=lambda x: (0 if x["status"] == "active" else 1, x.get("expire_date") or "9999-99-99"))
        seat = hits[0]
        car = db.get_car(seat["car_id"])

    if not seat or seat.get("status") == "owner":
        return

    cid = int(seat["car_id"])
    if chat_type != "private":
        price_kws = set()
        if car:
            for base_p in (car.get("quarter_price"), car.get("promo_price")):
                if base_p and float(base_p) > 0:
                    price_kws.add(format_price_num(base_p))
                    price_kws.add(format_price_num(float(base_p) * 2))
            if car.get("quarter_price") and car.get("promo_price") and float(car["promo_price"]) > 0:
                price_kws.add(format_price_num(float(car["quarter_price"]) + float(car["promo_price"])))
        base_kws = ("付", "转", "续", "交", "paid", "支付宝", "微信", "截图")
        pay_kw = any(k in caption.lower() for k in (base_kws + tuple(price_kws)))
        within_window = False
        try:
            d_left = (date.fromisoformat(seat["expire_date"]) - today_hkt()).days
            within_window = (d_left <= 20)
        except Exception:
            within_window = True
        if not (within_window or pay_kw):
            return

    proof_id, dup = db.create_payment_proof(
        seat["seat_no"], s_id, s_uname or s_name, file_id, file_unique_id, chat_id, msg_id, car_id=cid
    )
    threading.Thread(
        target=_process_payment_proof_worker,
        args=(cfg, state, db, seat, proof_id, dup, file_id, chat_id, chat_type, s_id, s_uname, msg_id, caption),
        name=f"pay-verify-{proof_id}",
        daemon=True,
    ).start()


def post_survey_to_group(token, state, db: CarpoolDB, car_id=1):
    cid = int(car_id)
    car = db.get_car(cid)
    if not car:
        return None, f"车队 {cid} 不存在"
    gid = car.get("group_chat_id")
    if not gid and cid == 1:
        with STATE_LOCK:
            gid = state.get("group_chat_id")
    if not gid:
        return None, f"{cid}号车尚未绑定车友群"
    text, buttons = db.format_survey_group_card(car_id=cid)
    res = send_tg(token, gid, text, buttons=buttons)
    if not res or not res.get("ok"):
        return None, f"发送到 {cid}号车车友群失败"
    mid = res["result"]["message_id"]
    db.update_car(cid, survey_chat_id=str(gid), survey_msg_id=str(mid), survey_all_done_notified="")
    log.info("Posted renewal survey car=%s to group=%s msg_id=%s", cid, gid, mid)
    return mid, ""


def resolve_car_id_from_chat(db: CarpoolDB, chat_id, fallback=1):
    car = db.get_car_by_group(chat_id)
    return int(car["car_id"]) if car else int(fallback)


def handle_bind_command(cfg, state, db: CarpoolDB, chat_id, chat_type, s_id, s_uname, s_name, args, msg_id):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    reply_arg = msg_id if chat_type != "private" else None
    chat_car = db.get_car_by_group(chat_id) if chat_type != "private" else None

    if s_id == owner_id:
        if chat_type in ("group", "supergroup") and not chat_car:
            send_tg(token, chat_id, "ℹ️ 绑定车友群请发送 <code>/bindgroup 1</code> 或 <code>/bindgroup 2</code>。", reply_to=reply_arg)
            return
        cid_view = int(chat_car["car_id"]) if chat_car else None
        lines = [
            "🪪 <b>车位绑定状态（车主视图）</b>\n",
            db.format_seats_overview(car_id=cid_view),
            "\n📌 <i>车友在群内或私聊发 <code>/bind</code> 可自助认领未锁定车位，或发 <code>/bind Profile名</code> 提交核对（均会转你私聊一键确认）；重绑车友群请用 <code>/bindgroup [车号]</code>。</i>",
        ]
        send_tg(token, chat_id, "\n".join(lines), reply_to=reply_arg)
        return

    cid_scope = int(chat_car["car_id"]) if chat_car else None
    seat = db.find_seat_by_user(s_id, s_uname, tg_display_name=s_name, car_id=cid_scope)
    target_cid = int(seat["car_id"]) if seat else (cid_scope or 1)

    # Case 1: member sent "/bind <Netflix Profile Name>" to verify/update their profile name
    if args:
        proposed = " ".join(args).strip()[:40]
        if not seat:
            buttons = build_seat_picker_buttons(db, target_cid, s_id, s_uname, display_name=s_name)
            send_tg(
                token,
                chat_id,
                "🪪 尚未识别到您绑定的车位，请先点击下方按钮选择您的车位，确认后再核对 Profile 名称：",
                buttons=buttons,
                reply_to=reply_arg,
            )
            return
        scid = int(seat["car_id"])
        car = db.get_car(scid) or {}
        car_label = html_lib.escape(car.get("group_title") or car.get("name") or f"{scid}号车")
        req_id, is_dup = db.create_bind_request(
            "profile", seat["seat_no"], s_id, s_uname, s_name, proposed_profile=proposed, source_chat_id=chat_id, car_id=scid
        )
        send_tg(
            token,
            chat_id,
            f"📩 已提交核对申请：<b>车位 {seat['seat_no']}</b> 的 Netflix Profile 名 → <b>{html_lib.escape(proposed)}</b>，等待群主一键确认～",
            reply_to=reply_arg,
        )
        if not is_dup:
            applicant = f"@{html_lib.escape(s_uname)}" if s_uname else f"{html_lib.escape(s_name or '车友')} (UID:{s_id})"
            card = (
                f"🪪 <b>[{car_label} · Profile 名称核对申请 #{req_id}]</b>\n"
                f"• 车位：<b>{scid}号车 车位 {seat['seat_no']}</b>（原名：{html_lib.escape(seat['profile_name'])}）\n"
                f"• 申请人：{applicant}\n"
                f"• 上报 Netflix 名字：<b>{html_lib.escape(proposed)}</b>\n\n"
                "是否更新该车位的 Profile 名称？"
            )
            btns = [[
                {"text": f"✅ 确认更新为 {proposed[:16]}", "callback_data": f"bind:ok:{req_id}"},
                {"text": "❌ 忽略", "callback_data": f"bind:no:{req_id}"},
            ]]
            send_tg(token, owner_id, card, buttons=btns)
        return

    # Case 2: member sent "/bind" with no arguments
    if chat_type == "private" and not seat:
        send_tg(
            token,
            chat_id,
            "ℹ️ 您尚未在对应合租群内绑定车位，请先在您所在的 <b>Netflix 车友群</b> 内发送 <code>/bind</code> 选择车位（绑定后即可在私聊使用 <code>/my</code>）。",
        )
        return

    buttons = build_seat_picker_buttons(db, target_cid, s_id, s_uname, display_name=s_name)
    if seat and seat.get("tg_user_id") and int(seat["tg_user_id"]) == int(s_id):
        text = (
            f"✅ <b>您已绑定车位 {seat['seat_no']}</b>（Profile：<b>{html_lib.escape(seat['profile_name'])}</b>｜到期：<code>{html_lib.escape(seat['expire_date'])}</code>）\n\n"
            "• 如您的 Netflix 观影头像名称不对，可直接发送：<code>/bind 你的Netflix名字</code> 提交群主一键更新\n"
            "• 如车位号有误需申请调整，可点击下方未锁定车位："
        )
    else:
        text = (
            "🪪 <b>自助绑定 Netflix 车位</b>\n"
            "请点击下方您正在使用的车位（已锁定的车位不可被重复认领；提交后群主确认即生效）："
        )
    send_tg(token, chat_id, text, buttons=buttons, reply_to=reply_arg)


def handle_callback_query(cfg, state, db: CarpoolDB, cb):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    cb_id = cb.get("id")
    from_user = cb.get("from") or {}
    from_id = from_user.get("id")
    from_uname = from_user.get("username") or ""
    from_name = " ".join(x for x in (from_user.get("first_name"), from_user.get("last_name")) if x).strip()
    data = cb.get("data") or ""
    msg = cb.get("message") or {}
    chat_id = msg.get("chat", {}).get("id")
    msg_id = msg.get("message_id")
    orig_caption = msg.get("caption") or ""
    orig_text = msg.get("text") or ""

    chat_car = db.get_car_by_group(chat_id) if chat_id else None
    chat_car_id = int(chat_car["car_id"]) if chat_car else None

    # Auto-touch numeric ID & display name on every button tap
    if from_id:
        bound_list = db.touch_tg_user(from_id, from_uname, tg_display_name=from_name, car_id=chat_car_id)
        for bcid, bsno in bound_list:
            log.info("Auto-bound car=%s seat=%s via callback user_id=%s (@%s / %r)", bcid, bsno, from_id, from_uname, from_name)

    parts = data.split(":")
    if not parts:
        return
    ns = parts[0]

    # ---------- 1. Renewal Intent Survey buttons (Disabled) ----------
    if ns == "intent":
        answer_cb(token, cb_id, "续费意向调研已关闭，请直接按群顶置顶收款通知续费即可～", show_alert=True)
        try:
            edit_tg_text(token, chat_id, msg_id, orig_text + "\n\n<i>（续费意向调研已关闭，请直接以群顶置顶续费通知为准）</i>", buttons=[])
        except Exception:
            pass
        return

    # ---------- 2. Self-Service Seat Binding buttons ----------
    if ns == "bind" and len(parts) >= 2:
        action = parts[1]

        if action == "open":
            cid = int(parts[2]) if (len(parts) >= 3 and parts[2].isdigit()) else resolve_car_id_from_chat(db, chat_id, fallback=1)
            if from_id == owner_id:
                answer_cb(token, cb_id, f"你是群主，请私聊发 /seats {cid} 查看所有车位状态。", show_alert=False)
                return
            seat = db.find_seat_by_user(from_id, from_uname, tg_display_name=from_name, car_id=cid)
            if seat and seat.get("tg_user_id") and int(seat["tg_user_id"]) == int(from_id):
                answer_cb(
                    token,
                    cb_id,
                    f"✅ 您已绑定：车位 {seat['seat_no']}（{seat['profile_name']}），到期 {seat['expire_date']}！\n\n如 Profile 名或车位有误，发 /bind 你的Netflix名字 或 /bind 申请调整。",
                    show_alert=True,
                )
                return
            answer_cb(token, cb_id, "请在下方选择您对应的车位～", show_alert=False)
            who = f"@{html_lib.escape(from_uname)}" if from_uname else html_lib.escape(from_name or "车友")
            btns = build_seat_picker_buttons(db, cid, from_id, from_uname, display_name=from_name)
            send_tg(
                token,
                chat_id,
                f"🪪 {who} 请点击下方选择您使用的 <b>Netflix 车位</b>（已锁定车位不可抢占；确认后即可表态与查到期）：",
                buttons=btns,
            )
            return

        if action == "pick" and len(parts) >= 3:
            # Support both bind:pick:<car_id>:<seat_no> and legacy bind:pick:<seat_no>
            if len(parts) >= 4 and parts[2].isdigit() and parts[3].isdigit():
                cid, seat_no = int(parts[2]), int(parts[3])
            else:
                cid = resolve_car_id_from_chat(db, chat_id, fallback=1)
                seat_no = int(parts[2])
            if from_id == owner_id:
                answer_cb(token, cb_id, f"你是群主，可用 /setseat {cid}:{seat_no} 直接调整车位。", show_alert=False)
                return
            s = db.find_seat(seat_no, car_id=cid)
            if not s or s["status"] == "owner":
                answer_cb(token, cb_id, "该车位不可认领", show_alert=True)
                return
            if s["tg_user_id"] and int(s["tg_user_id"]) == int(from_id):
                answer_cb(token, cb_id, f"您已经绑定在车位 {seat_no}（{s['profile_name']}）啦～", show_alert=False)
                return
            if s["tg_user_id"] and int(s["tg_user_id"]) != int(from_id):
                answer_cb(
                    token,
                    cb_id,
                    f"🔒 车位 {seat_no} 已被其他车友绑定，不可抢占；如车位有误请联系群主处理。",
                    show_alert=True,
                )
                return

            car = db.get_car(cid) or {}
            car_label = html_lib.escape(car.get("group_title") or car.get("name") or f"{cid}号车")

            # Pre-assigned @username OR exact display-name hint matches caller -> instant bind!
            u_norm = norm_username(from_uname)
            dn = norm_name(from_name)
            uname_match = bool(u_norm and s["tg_username"] and s["tg_username"] == u_norm)
            hint_match = bool(
                dn and not s["tg_username"] and s.get("tg_name_hint") and norm_name(s["tg_name_hint"]) == dn
            )
            if uname_match or hint_match:
                updated = db.bind_user_to_seat(seat_no, from_id, from_uname, from_name, car_id=cid)
                answer_cb(
                    token,
                    cb_id,
                    f"✅ 自动核验通过！已绑定到 车位 {seat_no}（{updated['profile_name']}）。",
                    show_alert=True,
                )
                who_disp = format_seat_identity_html(updated, clickable=True)
                if chat_id and msg_id:
                    edit_tg_text(
                        token,
                        chat_id,
                        msg_id,
                        f"✅ {who_disp} 已成功绑定 <b>车位 {seat_no}（{html_lib.escape(updated['profile_name'])}）</b>！",
                        buttons=[],
                    )
                refresh_live_survey(token, db, car_id=cid)
                send_tg(
                    token,
                    owner_id,
                    f"✅ <b>[{car_label}] 车友自助绑定完成</b>\n• 车位 {seat_no}（{html_lib.escape(updated['profile_name'])}）已绑定 {who_disp}（实名：{html_lib.escape(from_name or '-')}｜UID: <code>{from_id}</code>）。",
                )
                return

            # Vacant seat or username/name mismatch -> require owner one-click approval
            req_id, is_dup = db.create_bind_request(
                "seat", seat_no, from_id, from_uname, from_name, proposed_profile="", source_chat_id=chat_id, car_id=cid
            )
            answer_cb(
                token,
                cb_id,
                f"📩 已提交认领 车位 {seat_no}（{s['profile_name']}）的申请，群主确认后立即生效！",
                show_alert=True,
            )
            if not is_dup:
                applicant = (f"@{html_lib.escape(from_uname)}" if from_uname else "") + (
                    f" ({html_lib.escape(from_name)})" if from_name else ""
                )
                applicant = applicant.strip() or f"UID:{from_id}"
                orig_u = html_lib.escape(format_seat_identity_plain(s))
                card = (
                    f"🪪 <b>[{car_label} · 待确认车位认领申请 #{req_id}]</b>\n"
                    f"• 申请车位：<b>{cid}号车 车位 {seat_no}</b>（{html_lib.escape(s['profile_name'])}｜原登记：{orig_u}）\n"
                    f"• 申请人：{applicant}\n"
                    f"• 数字 ID：<code>{from_id}</code>\n\n"
                    "请确认是否将该车位绑定给此用户："
                )
                btns = [[
                    {"text": f"✅ 确认绑定 {cid}号车 车位 {seat_no}", "callback_data": f"bind:ok:{req_id}"},
                    {"text": "❌ 拒绝", "callback_data": f"bind:no:{req_id}"},
                ]]
                send_tg(token, owner_id, card, buttons=btns)
            return

        if action in ("ok", "no") and len(parts) >= 3:
            if from_id != owner_id:
                answer_cb(token, cb_id, "仅群主可操作", show_alert=True)
                return
            req_id = int(parts[2])
            new_st = "approved" if action == "ok" else "rejected"
            req, st = db.claim_bind_request(req_id, new_st)
            if st != "claimed":
                answer_cb(token, cb_id, f"该申请已处理（{st}）", show_alert=False)
                return
            rcid = int(req.get("car_id") or 1)

            if action == "ok":
                if req["req_type"] == "seat":
                    updated = db.bind_user_to_seat(
                        req["seat_no"], req["tg_user_id"], req["tg_username"], req["tg_display_name"], car_id=rcid
                    )
                    done_msg = f"\n\n✅ <b>已批准绑定到 {rcid}号车 车位 {updated['seat_no']}</b>（{html_lib.escape(updated['profile_name'])}）"
                    base = orig_text.split("\n\n请确认是否")[0] if "\n\n请确认是否" in orig_text else orig_text
                    edit_tg_text(token, chat_id, msg_id, base + done_msg, buttons=[])
                    answer_cb(token, cb_id, f"✅ 已绑定 {rcid}号车 车位 {updated['seat_no']}")
                    who = format_seat_identity_html(updated, clickable=True)
                    notice = (
                        f"✅ <b>车位绑定成功</b>\n"
                        f"• 车友：{who}\n"
                        f"• 车位：<b>车位 {updated['seat_no']}（{html_lib.escape(updated['profile_name'])}）</b>\n"
                        f"• 到期日期：<code>{html_lib.escape(updated['expire_date'])}</code>\n"
                        "现在可以直接发 <code>/my</code> 查看个人车位与到期时间啦～"
                    )
                    if req.get("source_chat_id"):
                        send_tg(token, req["source_chat_id"], notice)
                    if req["tg_user_id"] and req["tg_user_id"] != req.get("source_chat_id"):
                        send_tg(token, req["tg_user_id"], notice)
                    refresh_live_survey(token, db, car_id=rcid)
                    log.info("Approved seat bind #%s -> car=%s seat=%s uid=%s", req_id, rcid, updated["seat_no"], req["tg_user_id"])
                else:
                    updated = db.set_profile(req["seat_no"], req["proposed_profile"], car_id=rcid)
                    done_msg = f"\n\n✅ <b>已更新 {rcid}号车 车位 {updated['seat_no']} Profile 为：{html_lib.escape(updated['profile_name'])}</b>"
                    base = orig_text.split("\n\n是否更新")[0] if "\n\n是否更新" in orig_text else orig_text
                    edit_tg_text(token, chat_id, msg_id, base + done_msg, buttons=[])
                    answer_cb(token, cb_id, f"✅ 已更新车位 {updated['seat_no']} Profile")
                    notice = f"✅ 群主已确认：<b>车位 {updated['seat_no']}</b> 的 Profile 名称已更新为 <b>{html_lib.escape(updated['profile_name'])}</b>。"
                    if req.get("source_chat_id"):
                        send_tg(token, req["source_chat_id"], notice)
                    refresh_live_survey(token, db, car_id=rcid)
                    log.info("Approved profile update #%s -> car=%s seat=%s profile=%r", req_id, rcid, updated["seat_no"], updated["profile_name"])
            else:
                base = orig_text.split("\n\n请确认是否")[0] if "\n\n请确认是否" in orig_text else (
                    orig_text.split("\n\n是否更新")[0] if "\n\n是否更新" in orig_text else orig_text
                )
                edit_tg_text(token, chat_id, msg_id, base + "\n\n❌ <b>已拒绝 / 忽略</b>", buttons=[])
                answer_cb(token, cb_id, "已拒绝")
                log.info("Rejected bind request #%s", req_id)
            return

    # ---------- 3. Owner-only Survey Push button (Disabled) ----------
    if ns == "survey":
        answer_cb(token, cb_id, "续费意向调研功能已关闭", show_alert=False)
        try:
            edit_tg_text(token, chat_id, msg_id, orig_text + "\n\n<i>（续费意向调研功能已关闭）</i>", buttons=[])
        except Exception:
            pass
        return

    # ---------- 4. Disney+ /code One-Click Claim & Owner Risk Approval buttons ----------
    if ns == "dcode":
        if len(parts) == 2 and parts[1] == "claim":
            chat_type_cb = msg.get("chat", {}).get("type", "")
            act = handle_disney_code_command(
                cfg, state, db, chat_id, chat_type_cb, from_id, from_uname, from_name, None
            )
            toast_map = {
                "claimed": "✅ 验证码已发到群里并 @你，请查收！",
                "waiting": "⏳ 已登记实时收信（最多 2 分钟），邮件一到自动 @你！",
                "pending_approval": "🛡️ 已提交车主安全复核，请稍候。",
                "blocked_lock": "⏳ 其他车友刚领码正在登录，请稍等几秒再点。",
                "blocked_wait": "⏳ 其他车友正在等码，请稍等片刻再点。",
                "wrong_chat": "请在 Disney+ 合租群内点击此按钮。",
                "no_group": "尚未绑定 Disney+ 群。",
            }
            answer_cb(token, cb_id, toast_map.get(act, "已处理"), show_alert=(act in ("blocked_lock", "blocked_wait", "wrong_chat")))
            return

        if len(parts) >= 3 and parts[1] in ("approve", "reject"):
            if from_id != owner_id:
                answer_cb(token, cb_id, "仅车主可操作", show_alert=True)
                return
            act = parts[1]
            try:
                req_id = int(parts[2])
            except ValueError:
                answer_cb(token, cb_id, "无效请求 ID", show_alert=True)
                return
            ok, note, req = resolve_disney_approval_action(cfg, state, db, req_id, approve=(act == "approve"))
            answer_cb(token, cb_id, note, show_alert=not ok)
            if chat_id and msg_id and orig_text:
                badge = "✅ <b>已批准</b>" if act == "approve" else "❌ <b>已拒绝</b>"
                if ok:
                    edit_tg_text(token, chat_id, msg_id, f"{html_lib.escape(orig_text)}\n\n{badge}（{html_lib.escape(note)}）", buttons=[])
                else:
                    edit_tg_text(token, chat_id, msg_id, f"{html_lib.escape(orig_text)}\n\nℹ️ {html_lib.escape(note)}", buttons=[])
            log.info("Disney+ approval #%s action=%s ok=%s (%s)", req_id, act, ok, note)
            return
        return

    # ---------- 5. Owner-only Payment Screenshot Approval buttons ----------
    if ns != "pay" or len(parts) < 3:
        return
    if from_id != owner_id:
        answer_cb(token, cb_id, "仅群主可操作", show_alert=True)
        return

    action = parts[1]
    proof_id = int(parts[2])

    if action == "ok":
        quarters = int(parts[3]) if len(parts) >= 4 else 1
        proof, st = db.claim_payment_proof(proof_id, "approved")
        if st != "claimed":
            answer_cb(token, cb_id, f"该笔记录已处理过（状态：{st}）", show_alert=False)
            return

        pcid = int(proof.get("car_id") or 1)
        car = db.get_car(pcid) or {}
        old_exp, new_exp, paid, updated = db.renew_seat(
            proof["seat_no"], quarters=quarters, note=f"screenshot#{proof_id}", car_id=pcid
        )
        who_html = format_seat_identity_html(updated, clickable=True)
        receipt = (
            f"✅ <b>续费确认回执</b>\n"
            f"• 车位：<b>车位 {updated['seat_no']}</b>（{html_lib.escape(updated['profile_name'])}）{who_html}\n"
            f"• 续费周期：<b>{quarters} 季（{quarters*3} 个月）</b>｜实收 <b>{paid:g} 元</b>\n"
            f"• 有效期：<code>{old_exp}</code> → <b><code>{new_exp}</code></b>\n"
            "感谢续费，祝观影愉快 🍿"
        )
        new_cap = (orig_caption.split("\n\n请核对手机")[0] if "\n\n请核对手机" in orig_caption else orig_caption) + (
            f"\n\n✅ <b>已确认续费 {quarters} 季（{paid:g} 元）</b>：<code>{old_exp}</code> → <code>{new_exp}</code>"
        )
        try:
            tg_api(
                token,
                "editMessageCaption",
                {"chat_id": chat_id, "message_id": msg_id, "caption": new_cap[:1024], "parse_mode": "HTML", "reply_markup": {"inline_keyboard": []}},
            )
        except Exception as e:
            log.warning("editMessageCaption failed: %s", e)

        answer_cb(token, cb_id, f"✅ {pcid}号车 车位 {updated['seat_no']} 已顺延至 {new_exp}")
        gid = car.get("group_chat_id")
        if not gid and pcid == 1:
            with STATE_LOCK:
                gid = state.get("group_chat_id")
        if gid:
            send_tg(token, gid, receipt)
        if updated["tg_user_id"]:
            send_tg(token, updated["tg_user_id"], receipt)
        refresh_live_survey(token, db, car_id=pcid)
        maybe_unpin_if_all_paid(token, db, car_id=pcid)
        log.info("Approved proof #%s -> car=%s seat=%s renewed %s -> %s", proof_id, pcid, updated["seat_no"], old_exp, new_exp)

    elif action == "no":
        proof, st = db.claim_payment_proof(proof_id, "rejected")
        if st != "claimed":
            answer_cb(token, cb_id, f"已处理（{st}）")
            return
        new_cap = (orig_caption.split("\n\n请核对手机")[0] if "\n\n请核对手机" in orig_caption else orig_caption) + "\n\n❌ <b>已忽略（未顺延有效期）</b>"
        try:
            tg_api(
                token,
                "editMessageCaption",
                {"chat_id": chat_id, "message_id": msg_id, "caption": new_cap[:1024], "parse_mode": "HTML", "reply_markup": {"inline_keyboard": []}},
            )
        except Exception:
            pass
        answer_cb(token, cb_id, "已忽略")
        log.info("Rejected/ignored proof #%s", proof_id)


def handle_my_command(token, db: CarpoolDB, chat_id, chat_type, user_id, username, display_name, reply_to):
    chat_car = db.get_car_by_group(chat_id) if chat_type != "private" else None
    cid_scope = int(chat_car["car_id"]) if chat_car else None
    seats = db.find_seats_by_user(user_id, username, tg_display_name=display_name, car_id=cid_scope)
    if not seats:
        contact = html_lib.escape(owner_contact_text())
        if cid_scope is not None:
            btns = build_seat_picker_buttons(db, cid_scope, user_id, username, display_name=display_name)
            send_tg(
                token,
                chat_id,
                f"ℹ️ 暂未查到您已绑定的车位记录，可点击下方按钮自助认领您的车位（或联系{contact}）：",
                buttons=btns,
                reply_to=reply_to if chat_type != "private" else None,
            )
        else:
            send_tg(
                token,
                chat_id,
                f"ℹ️ 暂未查到您已绑定的车位记录，请先在您所在的 <b>Netflix 车友群</b> 内发送 <code>/bind</code> 认领车位（或联系{contact}）。",
            )
        return

    today = today_hkt()
    blocks = []
    for seat in seats:
        cid = int(seat["car_id"])
        car = db.get_car(cid) or {}
        grace_days = max(1, int(car.get("grace_days") or 1))
        car_label = html_lib.escape(car.get("group_title") or car.get("name") or f"Netflix {cid}号车")
        try:
            days = (date.fromisoformat(seat["expire_date"]) - today).days
            if days > 0:
                day_str = f"剩余 <b>{days}</b> 天"
            elif days == 0:
                day_str = "<b>今天到期</b>"
            elif -days < grace_days:
                day_str = f"老友宽限期内（已逾期 <b>{-days}</b> 天，宽限剩余 <b>{grace_days + days}</b> 天）"
            else:
                day_str = f"已逾期 <b>{-days}</b> 天"
        except Exception:
            days = -1
            day_str = "未知"

        in_grace = (seat["status"] == "active" and -grace_days < days < 0)
        is_active = (seat["status"] == "active" and days > -grace_days)
        st_str = "🟢 有效" if (seat["status"] == "active" and days >= 0) else ("🟡 宽限期内" if in_grace else "🔴 已过期")
        price_line = format_price_summary(car, expire_date=seat["expire_date"])
        pay_info = car.get("pay_info") or ""
        intent = effective_intent(seat)
        intent_line = (
            "\n• 下季意向：<b>✅ 已登记继续续费</b>" if intent == "renew" else (
                "\n• 下季意向：<b>❌ 已登记到期下车</b>" if intent == "leave" else ""
            )
        )

        lines = [
            f"🎬 <b>我的 Netflix 车位信息（{car_label}）</b>",
            f"• 车位号：<b>车位 {seat['seat_no']}</b>（Profile：<b>{html_lib.escape(seat['profile_name'])}</b>）",
            f"• 状态：{st_str}",
            f"• 到期日期：<code>{html_lib.escape(seat['expire_date'])}</code>（{day_str}）{intent_line}",
            f"• 续费标准：{price_line}",
        ]
        if chat_type == "private":
            if is_active:
                nf_email = car.get("netflix_email") or ""
                nf_pass = car.get("netflix_password") or ""
                if seat["pin"]:
                    lines.append(f"• 车位 PIN：<code>{html_lib.escape(seat['pin'])}</code>")
                if nf_email:
                    lines.append(f"• 登录邮箱：<code>{html_lib.escape(nf_email)}</code>")
                if nf_pass:
                    lines.append(f"• 当前密码：<code>{html_lib.escape(nf_pass)}</code>（请勿外泄）")
            else:
                lines.append("\n⚠️ 车位已到期，续费后恢复查看账号与群内取码权限。")
            lines.append(f"\n💳 {html_lib.escape(pay_info)}")
        else:
            lines.append(f"\n💳 {html_lib.escape(pay_info)}")
            lines.append(f"🔒 <i>（已自动绑定账号；Profile 名有误可发 <code>/bind 你的Netflix名字</code>，私聊 {html_lib.escape(bot_mention())} 发 /my 可看账号信息）</i>")
        blocks.append("\n".join(lines))

    send_tg(token, chat_id, "\n\n──────────────\n\n".join(blocks), reply_to=reply_to if chat_type != "private" else None)


def _extract_optional_car_id(args, db: CarpoolDB, default_car_id=None):
    """If args[0] is a valid car_id (e.g. '1' or '2'), pop and return (car_id, rest_args)."""
    if args and args[0].isdigit():
        cand = int(args[0])
        if db.get_car(cand):
            return cand, args[1:]
    return default_car_id, list(args)


def tg_poller_loop(cfg, state, db: CarpoolDB):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    while not STOP_EVENT.is_set():
        try:
            with STATE_LOCK:
                offset = int(state.get("last_tg_update_id", 0)) + 1
            res = tg_api(
                token,
                "getUpdates",
                {"offset": offset, "timeout": 25, "allowed_updates": ["message", "callback_query", "chat_member", "my_chat_member"]},
                timeout=35,
            )
            for upd in res.get("result", []):
                uid = upd.get("update_id", 0)
                with STATE_LOCK:
                    if uid > state.get("last_tg_update_id", 0):
                        state["last_tg_update_id"] = uid
                        save_state(state)

                if upd.get("callback_query"):
                    handle_callback_query(cfg, state, db, upd["callback_query"])
                    continue

                cm = upd.get("chat_member")
                if cm and cm.get("new_chat_member", {}).get("user"):
                    uobj = cm["new_chat_member"]["user"]
                    cm_cid = (cm.get("chat") or {}).get("id")
                    cm_car = db.get_car_by_group(cm_cid) if cm_cid else None
                    cm_name = " ".join(x for x in (uobj.get("first_name"), uobj.get("last_name")) if x).strip()
                    cm_uid = uobj.get("id")
                    bound = db.touch_tg_user(
                        cm_uid,
                        uobj.get("username") or "",
                        tg_display_name=cm_name,
                        car_id=(cm_car["car_id"] if cm_car else None),
                    )
                    for bcid, bsno in bound:
                        log.info("Auto-bound car=%s seat=%s via chat_member user_id=%s (%r)", bcid, bsno, cm_uid, cm_name)
                        bs = db.find_seat(bsno, car_id=bcid)
                        who_b = format_seat_identity_html(bs, clickable=True) if bs else html_lib.escape(cm_name or str(cm_uid))
                        send_tg(
                            token,
                            owner_id,
                            f"✅ <b>已通过群成员状态更新自动绑定数字 ID</b>\n• <b>{bcid}号车 车位 {bsno}</b>（{html_lib.escape(bs['profile_name'] if bs else '')}）→ {who_b}（UID: <code>{cm_uid}</code>）\n后续提醒将直接高亮 @ 该车友！",
                        )

                msg = upd.get("message")
                if not msg:
                    continue

                mig = msg.get("migrate_to_chat_id")
                if mig:
                    old_cid = msg.get("chat", {}).get("id")
                    for c_row in db.list_cars():
                        if c_row.get("group_chat_id") == old_cid:
                            db.update_car(c_row["car_id"], group_chat_id=mig)
                            if c_row["car_id"] == 1:
                                with STATE_LOCK:
                                    state["group_chat_id"] = mig
                                    save_state(state)
                            log.info("Migrated car=%s group_chat_id %s -> %s", c_row["car_id"], old_cid, mig)
                            send_tg(token, owner_id, f"ℹ️ Netflix {c_row['car_id']}号车群已升级为超级群，已自动更新群 ID：<code>{mig}</code>")
                    with STATE_LOCK:
                        if state.get("disney_group_chat_id") == old_cid or str(cfg.get("TG_DISNEY_GROUP_CHAT_ID", "")).strip() == str(old_cid):
                            state["disney_group_chat_id"] = mig
                            save_state(state)
                            log.info("Migrated disney_group_chat_id %s -> %s", old_cid, mig)
                            send_tg(token, owner_id, f"ℹ️ Disney+ 群已升级为超级群，已自动更新群 ID：<code>{mig}</code>")

                chat = msg.get("chat", {})
                chat_id = chat.get("id")
                chat_type = chat.get("type", "")
                chat_title = chat.get("title") or chat.get("username") or ""
                msg_id = msg.get("message_id")
                msg_car = db.get_car_by_group(chat_id) if chat_type != "private" else None
                msg_car_id = int(msg_car["car_id"]) if msg_car else None

                sender = msg.get("from", {})
                s_id = sender.get("id")
                s_uname = sender.get("username") or ""
                s_name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x).strip()
                if s_id:
                    bound = db.touch_tg_user(s_id, s_uname, tg_display_name=s_name, car_id=msg_car_id)
                    for bcid, bsno in bound:
                        log.info("Auto-bound car=%s seat=%s to tg_user_id=%s (@%s / %r)", bcid, bsno, s_id, s_uname, s_name)
                for nm in msg.get("new_chat_members") or []:
                    if nm.get("id"):
                        nm_name = " ".join(x for x in (nm.get("first_name"), nm.get("last_name")) if x).strip()
                        db.touch_tg_user(nm.get("id"), nm.get("username") or "", tg_display_name=nm_name, car_id=msg_car_id)

                # Harvest user objects from text_mention entities (when someone @-picks a username-less user in Telegram!),
                # reply_to_message, and forwarded messages -> instantly binds numeric tg_user_id for real @ mentions!
                harvested_users = []
                for ent in (msg.get("entities") or []) + (msg.get("caption_entities") or []):
                    if ent.get("type") == "text_mention" and isinstance(ent.get("user"), dict):
                        harvested_users.append(ent["user"])
                r_from = (msg.get("reply_to_message") or {}).get("from")
                if isinstance(r_from, dict):
                    harvested_users.append(r_from)
                f_user = msg.get("forward_from") or (msg.get("forward_origin") or {}).get("sender_user")
                if isinstance(f_user, dict):
                    harvested_users.append(f_user)
                any_harvested_bound = False
                for hu in harvested_users:
                    h_uid = hu.get("id")
                    if not h_uid or hu.get("is_bot"):
                        continue
                    h_uname = hu.get("username") or ""
                    h_name = " ".join(x for x in (hu.get("first_name"), hu.get("last_name")) if x).strip()
                    h_bound = db.touch_tg_user(h_uid, h_uname, tg_display_name=h_name, car_id=msg_car_id)
                    for bcid, bsno in h_bound:
                        any_harvested_bound = True
                        log.info("Auto-bound car=%s seat=%s via entity/reply/fwd uid=%s (@%s / %r)", bcid, bsno, h_uid, h_uname, h_name)
                        if s_id == owner_id:
                            bs = db.find_seat(bsno, car_id=bcid)
                            who_b = format_seat_identity_html(bs, clickable=True) if bs else html_lib.escape(h_name or str(h_uid))
                            send_tg(
                                token,
                                owner_id,
                                f"✅ <b>已自动识别并绑定数字 ID</b>\n• <b>{bcid}号车 车位 {bsno}</b>（{html_lib.escape(bs['profile_name'] if bs else '')}）→ {who_b}（UID: <code>{h_uid}</code>）\n后续提醒将直接高亮 @ 该车友！",
                            )

                # Helpful owner DM feedback when forwarding a member's message that didn't auto-bind
                if (
                    chat_type == "private"
                    and s_id == owner_id
                    and not any_harvested_bound
                    and (msg.get("forward_origin") or msg.get("forward_from") or msg.get("forward_sender_name"))
                ):
                    if isinstance(f_user, dict) and f_user.get("id") and not f_user.get("is_bot"):
                        f_uid = int(f_user["id"])
                        f_uname = f_user.get("username") or ""
                        f_name = " ".join(x for x in (f_user.get("first_name"), f_user.get("last_name")) if x).strip()
                        existing = db.find_seats_by_user(f_uid, f_uname)
                        if existing:
                            desc = "、".join(f"{x['car_id']}号车 车位{x['seat_no']}（{x['profile_name']}）" for x in existing)
                            send_tg(
                                token,
                                owner_id,
                                f"ℹ️ 该账号已绑定过：<b>{html_lib.escape(desc)}</b>（昵称：<code>{html_lib.escape(f_name or '-')}</code>｜UID：<code>{f_uid}</code>）",
                            )
                        else:
                            log.info("Owner forwarded unbound user uid=%s (@%s / %r)", f_uid, f_uname, f_name)
                            send_tg(
                                token,
                                owner_id,
                                f"🔎 <b>识别到转发消息发送人</b>（昵称与备注不一致，未自动匹配）：\n"
                                f"• 真实 TG 昵称：<code>{html_lib.escape(f_name or '(空)')}</code>"
                                + (f"（@{html_lib.escape(f_uname)}）" if f_uname else "（无 username）")
                                + f"\n• 数字 UID：<code>{f_uid}</code>\n\n"
                                f"如需绑定，直接回复：\n<code>/bindid 2:2 {f_uid} {html_lib.escape(f_name or '')}</code>",
                            )
                    else:
                        hidden_name = (msg.get("forward_origin") or {}).get("sender_user_name") or msg.get("forward_sender_name") or ""
                        log.info("Owner forwarded hidden_user message sender_name=%r", hidden_name)
                        send_tg(
                            token,
                            owner_id,
                            f"⚠️ <b>未能从转发获取数字 ID</b>（对方开启了 Telegram 转发隐私隐藏"
                            + (f"：<code>{html_lib.escape(hidden_name)}</code>" if hidden_name else "")
                            + "）。\n\n"
                            "👉 改用以下任一方式即可绕过转发隐私拿到真实 ID：\n"
                            "1. 在群里<b>回复 TA 的任意一条消息</b>，发送 <code>/bindid 2</code>\n"
                            "2. 在群里输入 <code>/bindid 2:2 @</code> 并从弹窗中选中 TA 后发送",
                        )

                # Handle payment screenshots (Netflix groups / PM only — strictly ignore Disney group photos)
                if msg.get("photo") or (msg.get("document") and (msg["document"].get("mime_type") or "").startswith("image/")):
                    _disney_cid = get_disney_group_id(cfg, state)
                    if not (_disney_cid and chat_id == _disney_cid):
                        handle_payment_photo(cfg, state, db, msg)
                    continue

                text = (msg.get("text") or "").strip()
                if not text.startswith("/"):
                    continue

                parts = text.split()
                cmd = parts[0].split("@")[0].lower()
                args = parts[1:]

                # Member-accessible Disney+ passcode claim command (/code, /disney, /otp)
                _disney_gid_cur = get_disney_group_id(cfg, state)
                if cmd in ("/code", "/disney", "/otp"):
                    handle_disney_code_command(cfg, state, db, chat_id, chat_type, s_id, s_uname, s_name, msg_id)
                    continue

                # Member-accessible Netflix carpool commands (skip inside Disney group)
                if cmd == "/my":
                    if not (_disney_gid_cur and chat_id == _disney_gid_cur):
                        handle_my_command(token, db, chat_id, chat_type, s_id, s_uname, s_name, msg_id)
                    continue

                if cmd == "/bind":
                    if not (_disney_gid_cur and chat_id == _disney_gid_cur):
                        handle_bind_command(cfg, state, db, chat_id, chat_type, s_id, s_uname, s_name, args, msg_id)
                    continue

                # Owner-only commands below
                if s_id != owner_id:
                    continue

                default_cid = msg_car_id if msg_car_id is not None else 1

                if cmd in ("/bindgroup", "/setgroup"):
                    if chat_type in ("group", "supergroup"):
                        cid = int(args[0]) if (args and args[0].isdigit() and db.get_car(int(args[0]))) else 1
                        db.update_car(cid, group_chat_id=chat_id, group_title=chat_title)
                        if cid == 1:
                            with STATE_LOCK:
                                state["group_chat_id"] = chat_id
                                state["group_title"] = chat_title
                                save_state(state)
                        send_tg(token, chat_id, f"✅ <b>已绑定为 Netflix {cid}号车合租通知群</b>")
                        if chat_id != owner_id:
                            send_tg(token, owner_id, f"✅ 已绑定 Netflix {cid}号车群：<b>{html_lib.escape(chat_title)}</b> (<code>{chat_id}</code>)")
                    else:
                        send_tg(token, chat_id, "ℹ️ 请在车友群内发送 <code>/bindgroup 1</code> 或 <code>/bindgroup 2</code>。")

                elif cmd == "/binddisney":
                    if chat_type in ("group", "supergroup"):
                        with STATE_LOCK:
                            state["disney_group_chat_id"] = chat_id
                            state["disney_group_title"] = chat_title
                            save_state(state)
                        register_bot_commands(token, owner_id, disney_gid=chat_id)
                        send_tg(
                            token,
                            chat_id,
                            "✅ <b>已绑定为 Disney+ 实名领码通知群</b>\n"
                            "登录时请先切换 <b>🇸🇬 新加坡节点</b>，再在本群发 <code>/code</code> 领取验证码。",
                        )
                        if chat_id != owner_id:
                            send_tg(token, owner_id, f"✅ 已绑定 Disney+ 群：<b>{html_lib.escape(chat_title)}</b> (<code>{chat_id}</code>)")
                    else:
                        send_tg(token, chat_id, f"ℹ️ 请在 Disney+ 群内发送 <code>{html_lib.escape(bot_cmd('/binddisney'))}</code>。")

                elif cmd == "/disneylog":
                    sub = args[0].lower() if args else ""
                    v_only = sub in ("warn", "warns", "violation", "violations", "nonsg")
                    report = format_disney_log_report(db, violations_only=v_only)
                    target_log_chat = owner_id if chat_type in ("group", "supergroup") else chat_id
                    send_tg(token, target_log_chat, report)

                elif cmd == "/disneyauto":
                    cur_mode = (db.get_setting("disney_otp_mode", "smart") or "smart").strip().lower()
                    if not args:
                        mode_desc = {
                            "smart": "🛡️ <b>smart（智能风控·推荐）</b>：正常成员 24h 首次且信用清白自动放行；24h 重复要码 / 刚登完 15 分钟内又要码 / 非SG违规≥2次惯犯自动拦截转车主审批",
                            "manual": "🔒 <b>manual（全人工审批）</b>：所有群友 /code 均需车主点按钮批准后才发群",
                            "auto": "⚡ <b>auto（全自动放行）</b>：除硬拦 MyDisney 账户码与 90s 防撞车锁外全部自动放行",
                        }
                        send_tg(
                            token,
                            chat_id,
                            f"⚙️ <b>Disney+ 领码审批模式</b>\n当前：{mode_desc.get(cur_mode, cur_mode)}\n\n"
                            "切换指令：<code>/disneyauto smart</code>｜<code>/disneyauto manual</code>｜<code>/disneyauto auto</code>\n"
                            "<i>注：无论哪一档，MyDisney 账户管理验证码与改密/改邮箱高危码始终硬拦截并报警。</i>",
                        )
                    else:
                        raw_m = args[0].strip().lower()
                        alias = {"on": "auto", "off": "manual", "smart": "smart", "manual": "manual", "auto": "auto"}
                        new_m = alias.get(raw_m)
                        if not new_m:
                            send_tg(token, chat_id, "⚠️ 参数无效，请使用 <code>/disneyauto smart</code>、<code>manual</code> 或 <code>auto</code>。")
                        else:
                            db.set_setting("disney_otp_mode", new_m)
                            send_tg(token, chat_id, f"✅ Disney+ 领码审批模式已切换为：<b>{new_m}</b>。")

                elif cmd in ("/seats", "/list"):
                    cid_opt, _ = _extract_optional_car_id(args, db, default_car_id=msg_car_id)
                    send_tg(token, chat_id, db.format_seats_overview(car_id=cid_opt))

                elif cmd == "/survey":
                    send_tg(
                        token,
                        chat_id,
                        "ℹ️ <b>续费意向调研功能已关闭</b>。\n查看车位状态与续费提醒排期请使用 <code>/seats</code> 或 <code>/remind</code>。",
                    )

                elif cmd == "/sendqr":
                    cid_opt, rest = _extract_optional_car_id(args, db, default_car_id=default_cid)
                    cid = cid_opt or 1
                    car = db.get_car(cid)
                    if not car:
                        send_tg(token, chat_id, f"⚠️ 车队 {cid} 不存在。")
                        continue
                    today = today_hkt()
                    active_seats = []
                    for s in db.list_seats(cid):
                        if s["status"] != "active":
                            continue
                        if effective_intent(s) == "leave":
                            continue
                        try:
                            if (date.fromisoformat(s["expire_date"]) - today).days > 45:
                                continue
                        except Exception:
                            pass
                        active_seats.append(s)
                    if not active_seats:
                        active_seats = [s for s in db.list_seats(cid) if s["status"] == "active"]
                    target_chat = chat_id
                    if rest and rest[0].lower() == "group":
                        gid = car.get("group_chat_id")
                        if not gid:
                            send_tg(token, chat_id, f"⚠️ {cid}号车尚未绑定车友群。")
                            continue
                        target_chat = gid
                    cname = html_lib.escape(car.get("group_title") or car.get("name") or f"Netflix {cid}号车")
                    caption = build_qr_caption(db, car, active_seats, f"{cname} 收款二维码与本期续费车位")
                    res, sent_mid = send_qr_with_example(token, target_chat, caption=caption)
                    if target_chat != chat_id:
                        pin_msg = ""
                        if sent_mid:
                            pok, pdetail = pin_group_payment_msg(token, db, target_chat, sent_mid, car_id=cid)
                            pin_msg = "并自动置顶" if pok else f"（⚠️置顶失败：{pdetail[:40]}）"
                        send_tg(token, chat_id, f"✅ 已将 {cid}号车收款二维码与截图示例发送到车友群{pin_msg}（面向 {len(active_seats)} 位待续费车友，已自动排除已续费/车主位）。")

                elif cmd == "/renew":
                    if not args:
                        send_tg(token, chat_id, "用法：<code>/renew 车位号或车号:车位号或@用户名 [季数=1] [金额]</code>\n示例：<code>/renew 2:3</code>、<code>/renew @username 1</code>")
                        continue
                    q_cid, q_target = parse_car_seat_query(args[0], default_car_id=default_cid)
                    seat = db.find_seat(q_target, car_id=q_cid)
                    if not seat:
                        send_tg(token, chat_id, f"❌ 未找到车位：{html_lib.escape(args[0])}")
                        continue
                    scid = int(seat["car_id"])
                    car = db.get_car(scid) or {}
                    try:
                        q = int(args[1]) if len(args) >= 2 else 1
                        amt = float(args[2]) if len(args) >= 3 else None
                        old_exp, new_exp, paid, updated = db.renew_seat(seat["seat_no"], quarters=q, amount_cny=amt, car_id=scid)
                        who_html = format_seat_identity_html(updated, clickable=True)
                        receipt = (
                            f"✅ <b>续费成功回执</b>\n"
                            f"• 车位：<b>车位 {updated['seat_no']}</b>（{html_lib.escape(updated['profile_name'])}）{who_html}\n"
                            f"• 续费周期：<b>{q} 季（{q*3} 个月）</b>｜实收 <b>{paid:g} 元</b>\n"
                            f"• 有效期：<code>{old_exp}</code> → <b><code>{new_exp}</code></b>"
                        )
                        send_tg(token, chat_id, receipt)
                        if updated["tg_user_id"] and updated["tg_user_id"] != chat_id:
                            send_tg(token, updated["tg_user_id"], receipt)
                        gid = car.get("group_chat_id")
                        if gid and chat_id != gid:
                            send_tg(token, gid, receipt)
                        refresh_live_survey(token, db, car_id=scid)
                        maybe_unpin_if_all_paid(token, db, car_id=scid)
                    except Exception as e:
                        send_tg(token, chat_id, f"❌ 续费失败：{html_lib.escape(str(e))}")

                elif cmd == "/setexpire":
                    if len(args) < 2:
                        send_tg(token, chat_id, "用法：<code>/setexpire 车号:车位号 YYYY-MM-DD</code>（示例：<code>/setexpire 2:3 2027-03-31</code>）")
                        continue
                    q_cid, q_target = parse_car_seat_query(args[0], default_car_id=default_cid)
                    seat = db.find_seat(q_target, car_id=q_cid)
                    if not seat:
                        send_tg(token, chat_id, f"❌ 未找到车位：{html_lib.escape(args[0])}")
                        continue
                    scid = int(seat["car_id"])
                    try:
                        u = db.set_expire(seat["seat_no"], args[1], car_id=scid)
                        refresh_live_survey(token, db, car_id=scid)
                        maybe_unpin_if_all_paid(token, db, car_id=scid)
                        send_tg(token, chat_id, f"✅ 已更新 <b>{scid}号车 车位 {u['seat_no']}</b> 到期日为 <code>{u['expire_date']}</code>。")
                    except Exception as e:
                        send_tg(token, chat_id, f"❌ 格式错误：{html_lib.escape(str(e))}")

                elif cmd == "/setprofile":
                    if len(args) < 2:
                        send_tg(token, chat_id, "用法：<code>/setprofile 车号:车位号 Profile名 [4位PIN]</code>")
                        continue
                    q_cid, q_target = parse_car_seat_query(args[0], default_car_id=default_cid)
                    seat = db.find_seat(q_target, car_id=q_cid)
                    if not seat:
                        send_tg(token, chat_id, f"❌ 未找到车位：{html_lib.escape(args[0])}")
                        continue
                    scid = int(seat["car_id"])
                    pin = None
                    if len(args) >= 3 and re.fullmatch(r"\d{4}", args[-1]):
                        pin = args[-1]
                        pname = " ".join(args[1:-1])
                    else:
                        pname = " ".join(args[1:])
                    u = db.set_profile(seat["seat_no"], pname, pin=pin, car_id=scid)
                    refresh_live_survey(token, db, car_id=scid)
                    send_tg(token, chat_id, f"✅ 已更新 <b>{scid}号车 车位 {u['seat_no']}</b>：Profile=<b>{html_lib.escape(u['profile_name'])}</b>" + (f"，PIN=<code>{u['pin']}</code>" if u["pin"] else ""))

                elif cmd == "/setseat":
                    if len(args) < 2:
                        send_tg(token, chat_id, "用法：<code>/setseat 车号:车位号 @用户名 [Profile名] [PIN] [YYYY-MM-DD]</code>")
                        continue
                    q_cid, q_target = parse_car_seat_query(args[0], default_car_id=default_cid)
                    seat = db.find_seat(q_target, car_id=q_cid)
                    if not seat:
                        send_tg(token, chat_id, f"❌ 未找到车位：{html_lib.escape(args[0])}")
                        continue
                    scid = int(seat["car_id"])
                    if not args[1].startswith("@") and args[1].lower() not in ("none", "空", "-") and seat.get("tg_username"):
                        rest_p = args[1:]
                        pin_p = rest_p.pop() if (len(rest_p) >= 2 and re.fullmatch(r"\d{4}", rest_p[-1])) else None
                        pname_p = " ".join(rest_p)
                        u = db.set_profile(seat["seat_no"], pname_p, pin=pin_p, car_id=scid)
                        refresh_live_survey(token, db, car_id=scid)
                        send_tg(token, chat_id, f"✅ 已更新 <b>{scid}号车 车位 {u['seat_no']}</b> Profile 名为 <b>{html_lib.escape(u['profile_name'])}</b>")
                        continue
                    uname = args[1]
                    rest = args[2:]
                    exp = None
                    pin = None
                    if rest and re.fullmatch(r"\d{4}-\d{2}-\d{2}", rest[-1]):
                        exp = rest.pop()
                    if rest and re.fullmatch(r"\d{4}", rest[-1]):
                        pin = rest.pop()
                    pname = " ".join(rest) if rest else None
                    try:
                        u = db.set_seat_member(seat["seat_no"], uname, profile_name=pname, pin=pin, expire_date=exp, car_id=scid)
                        refresh_live_survey(token, db, car_id=scid)
                        who_txt = html_lib.escape(format_seat_identity_plain(u))
                        send_tg(token, chat_id, f"✅ 已更新 <b>{scid}号车 车位 {u['seat_no']}</b>：{who_txt}｜{html_lib.escape(u['profile_name'])}｜到期 <code>{u['expire_date']}</code>")
                    except Exception as e:
                        send_tg(token, chat_id, f"❌ 更新失败：{html_lib.escape(str(e))}")

                elif cmd == "/setpay":
                    cid_opt, rest = _extract_optional_car_id(args, db, default_car_id=default_cid)
                    cid = cid_opt or 1
                    car = db.get_car(cid) or {}
                    body = " ".join(rest).strip()
                    if not body:
                        cur = car.get("pay_info") or ""
                        send_tg(token, chat_id, f"当前 {cid}号车续费收款说明：\n{html_lib.escape(cur)}\n\n修改用法：<code>/setpay {cid} 新文案</code>")
                    else:
                        db.update_car(cid, pay_info=body)
                        send_tg(token, chat_id, f"✅ 已更新 {cid}号车续费收款说明：\n{html_lib.escape(body)}")

                elif cmd == "/setpass":
                    if chat_type != "private":
                        send_tg(token, chat_id, f"🔒 请<b>私聊</b> {html_lib.escape(bot_mention())} 使用 <code>/setpass</code>！", reply_to=msg_id)
                        continue
                    cid_opt, rest = _extract_optional_car_id(args, db, default_car_id=1)
                    cid = cid_opt or 1
                    car = db.get_car(cid)
                    if not car:
                        send_tg(token, chat_id, f"❌ 车队 {cid} 不存在。")
                        continue
                    if not rest:
                        has_pw = bool(car.get("netflix_password"))
                        send_tg(token, chat_id, f"当前 {cid}号车密码状态：{'已录入' if has_pw else '未录入'}\n用法：<code>/setpass {cid} 新密码 [notify]</code>")
                        continue
                    db.update_car(cid, netflix_password=rest[0])
                    notified = 0
                    if len(rest) >= 2 and rest[1].lower() == "notify":
                        for s in db.list_seats(cid):
                            if s["status"] == "active" and s["tg_user_id"]:
                                send_tg(token, s["tg_user_id"], f"🔑 <b>Netflix（{html_lib.escape(car.get('group_title') or car['name'])}）账号密码已更新</b>\n请私聊本机器人发送 <code>/my</code> 查看最新密码。")
                                notified += 1
                    send_tg(token, chat_id, f"✅ 已保存 {cid}号车最新 Netflix 密码（仅该车在期车友私聊 /my 可见）。" + (f"已私聊通知 {notified} 位在期车友。" if notified else ""))

                elif cmd == "/setprice":
                    if len(args) < 2:
                        lines = ["💰 <b>当前各车队计费标准</b>："]
                        for c_row in db.list_cars():
                            lines.append(
                                f"• {c_row['car_id']}号车（{html_lib.escape(c_row['group_title'] or c_row['name'])}）：{format_price_summary(c_row)}"
                            )
                        lines.append(
                            "\n修改用法：\n"
                            "• 固定季价：<code>/setprice 车号 季价</code>（如 <code>/setprice 1 55</code>）\n"
                            "• 阶梯优惠价：<code>/setprice 车号 常规价 优惠价 优惠截止到期日</code>（如 <code>/setprice 2 42 39 2026-12-31</code>）"
                        )
                        send_tg(token, chat_id, "\n".join(lines))
                        continue
                    cid_opt, rest = _extract_optional_car_id(args, db, default_car_id=default_cid)
                    cid = cid_opt or 1
                    if not db.get_car(cid):
                        send_tg(token, chat_id, f"❌ 车队 {cid} 不存在。")
                        continue
                    try:
                        reg_p = float(rest[0])
                        promo_p = float(rest[1]) if len(rest) >= 2 else 0.0
                        cutoff = rest[2].strip() if len(rest) >= 3 else ""
                        if cutoff:
                            date.fromisoformat(cutoff)
                        db.update_car(cid, quarter_price=reg_p, promo_price=promo_p, promo_cutoff_expire=cutoff)
                        c_upd = db.get_car(cid)
                        send_tg(token, chat_id, f"✅ 已更新 <b>{cid}号车</b> 费用标准：{format_price_summary(c_upd)}")
                    except Exception as e:
                        send_tg(token, chat_id, f"❌ 参数格式错误：{html_lib.escape(str(e))}")

                elif cmd == "/addcar":
                    if len(args) < 2 or not args[0].isdigit():
                        send_tg(
                            token,
                            chat_id,
                            "用法：<code>/addcar 车号 车队名称 [季价=55] [宽限天数=3]</code>\n示例：<code>/addcar 2 Netflix2号车 45 7</code>",
                        )
                        continue
                    try:
                        new_cid = int(args[0])
                        new_name = args[1]
                        new_price = float(args[2]) if len(args) >= 3 else 55.0
                        new_grace = max(1, min(30, int(args[3]))) if len(args) >= 4 else 3
                        c_new = db.create_car(
                            new_cid,
                            new_name,
                            group_title=new_name,
                            quarter_price=new_price,
                            grace_days=new_grace,
                            imap_channel=f"car{new_cid}",
                            seat_count=5,
                        )
                        send_tg(
                            token,
                            chat_id,
                            f"✅ 已创建 <b>{c_new['car_id']}号车（{html_lib.escape(c_new['name'])}）</b>（季付 {format_price_num(c_new['quarter_price'])} 元｜宽限 {c_new['grace_days']} 天｜默认 5 个空位）。\n"
                            f"下一步：将机器人拉入对应群并发送 <code>/bindgroup {c_new['car_id']}</code>。",
                        )
                    except Exception as e:
                        send_tg(token, chat_id, f"❌ 创建失败：{html_lib.escape(str(e))}")

                elif cmd == "/setgrace":
                    if len(args) < 2 or not args[0].isdigit() or not args[1].isdigit():
                        lines = ["⚙️ <b>当前各车队宽限期</b>："]
                        for c_row in db.list_cars():
                            lines.append(f"• {c_row['car_id']}号车（{html_lib.escape(c_row['group_title'] or c_row['name'])}）：<b>{c_row['grace_days']} 天</b>")
                        lines.append("\n修改用法：<code>/setgrace 车号 天数</code>（如 <code>/setgrace 2 7</code>）")
                        send_tg(token, chat_id, "\n".join(lines))
                        continue
                    cid, gdays = int(args[0]), max(1, min(30, int(args[1])))
                    if not db.get_car(cid):
                        send_tg(token, chat_id, f"❌ 车队 {cid} 不存在。")
                        continue
                    db.update_car(cid, grace_days=gdays)
                    send_tg(token, chat_id, f"✅ 已将 <b>{cid}号车</b> 到期宽限期设为 <b>{gdays} 天</b>。")

                elif cmd == "/bindid":
                    if not args:
                        send_tg(
                            token,
                            chat_id,
                            "用法：在群内发 <code>/bindid 车号:车位号 @从列表选中该人</code>（或直接回复该车友消息发 <code>/bindid 车位号</code>，或传入数字 ID <code>/bindid 2:2 123456789</code>）。",
                        )
                        continue
                    q_cid, q_target = parse_car_seat_query(args[0], default_car_id=default_cid)
                    seat = db.find_seat(q_target, car_id=q_cid)
                    if not seat:
                        send_tg(token, chat_id, f"❌ 未找到车位：{html_lib.escape(args[0])}")
                        continue
                    target_u = None
                    for ent in msg.get("entities") or []:
                        if ent.get("type") == "text_mention" and isinstance(ent.get("user"), dict):
                            target_u = ent["user"]
                            break
                    if not target_u and isinstance((msg.get("reply_to_message") or {}).get("from"), dict):
                        target_u = msg["reply_to_message"]["from"]
                    if target_u and target_u.get("id"):
                        t_uid = int(target_u["id"])
                        t_uname = target_u.get("username") or ""
                        t_name = " ".join(x for x in (target_u.get("first_name"), target_u.get("last_name")) if x).strip()
                    elif len(args) >= 2 and args[1].isdigit():
                        t_uid = int(args[1])
                        t_uname = ""
                        t_name = " ".join(args[2:]).strip()
                    else:
                        send_tg(
                            token,
                            chat_id,
                            "⚠️ 未检测到目标用户 ID：请在群里输入 <code>/bindid 车位号 @</code> 后从弹窗选中该人（或回复 TA 的消息发送 <code>/bindid 车位号</code>）。",
                        )
                        continue
                    try:
                        scid = int(seat["car_id"])
                        updated = db.bind_user_to_seat(seat["seat_no"], t_uid, t_uname, t_name, car_id=scid)
                        who_html = format_seat_identity_html(updated, clickable=True)
                        refresh_live_survey(token, db, car_id=scid)
                        send_tg(
                            token,
                            chat_id,
                            f"✅ 已将 <b>{scid}号车 车位 {updated['seat_no']}</b>（{html_lib.escape(updated['profile_name'])}）绑定至 {who_html}（UID: <code>{t_uid}</code>），后续提醒可直接高亮 @ 该车友！",
                        )
                    except Exception as e:
                        send_tg(token, chat_id, f"❌ 绑定失败：{html_lib.escape(str(e))}")

                elif cmd == "/autokick":
                    cid_opt, rest = _extract_optional_car_id(args, db, default_car_id=default_cid)
                    cid = cid_opt or 1
                    car = db.get_car(cid) or {}
                    if not rest or rest[0].lower() not in ("on", "off"):
                        cur = "开启" if int(car.get("auto_kick_enabled", 1)) == 1 else "关闭"
                        send_tg(token, chat_id, f"当前 {cid}号车到期自动移群：<b>{cur}</b>（宽限 {car.get('grace_days', 1)} 天；<code>/autokick {cid} on|off</code>）")
                        continue
                    val = 1 if rest[0].lower() == "on" else 0
                    db.update_car(cid, auto_kick_enabled=val)
                    send_tg(token, chat_id, f"✅ 已{'开启' if val == 1 else '关闭'} {cid}号车到期自动移群。")

                elif cmd == "/kick":
                    if not args:
                        send_tg(token, chat_id, "用法：<code>/kick 车号:车位号或@用户名</code>")
                        continue
                    q_cid, q_target = parse_car_seat_query(args[0], default_car_id=default_cid)
                    seat = db.find_seat(q_target, car_id=q_cid)
                    if not seat:
                        send_tg(token, chat_id, f"❌ 未找到车位：{html_lib.escape(args[0])}")
                        continue
                    scid = int(seat["car_id"])
                    car = db.get_car(scid) or {}
                    gid = car.get("group_chat_id")
                    who_html = format_seat_identity_html(seat, clickable=True)
                    if not gid or not seat["tg_user_id"]:
                        db.mark_expired_kicked(seat["seat_no"], seat["expire_date"], car_id=scid)
                        send_tg(token, chat_id, f"⚠️ 已标记 {scid}号车 车位 {seat['seat_no']} 过期，但未绑数字 ID，请在群内手动移出。")
                        continue
                    ok, detail = kick_from_group(token, gid, seat["tg_user_id"])
                    db.mark_expired_kicked(seat["seat_no"], seat["expire_date"], car_id=scid)
                    if ok:
                        send_tg(token, chat_id, f"✅ 已从 {scid}号车移出车位 {seat['seat_no']}（{who_html}）。")
                    else:
                        send_tg(token, chat_id, f"❌ 移群失败（<code>{html_lib.escape(detail)}</code>），请确认 Bot 是群管理员。")

                elif cmd == "/remind":
                    cid_opt, _ = _extract_optional_car_id(args, db, default_car_id=msg_car_id)
                    run_carpool_schedule_tick(cfg, state, db, force_preview_chat=chat_id, target_car_id=cid_opt)
                    REMIND_NOW_EVENT.set()

                elif cmd == "/ledger":
                    cid_opt, _ = _extract_optional_car_id(args, db, default_car_id=msg_car_id)
                    rows = db.recent_ledger(15, car_id=cid_opt)
                    if not rows:
                        send_tg(token, chat_id, "📒 暂无续费记录。")
                    else:
                        lines = [f"📒 <b>最近续费账本{'（' + str(cid_opt) + '号车）' if cid_opt else '（全部车队）'}</b>"]
                        for r in rows:
                            lines.append(
                                f"• [{r['created_at'][:10]}] {r.get('car_id', 1)}号车·车位{r['seat_no']} {html_lib.escape(r['tg_username'])}：+{r['quarters']}季 / {r['amount_cny']:g}元（<code>{r['old_expire']}</code>→<code>{r['new_expire']}</code>）"
                            )
                        send_tg(token, chat_id, "\n".join(lines))

                elif cmd == "/chatid":
                    send_tg(token, chat_id, f"🆔 当前对话 Chat ID：<code>{chat_id}</code>（{html_lib.escape(chat_type)}）")

                elif cmd == "/status":
                    with STATE_LOCK:
                        ist = state.get("imap_status", "unknown")
                        iok = state.get("imap_last_ok") or "尚未连线"
                        ierr = state.get("imap_last_error") or "无"
                        st1 = dict(state.get("stats", {}))
                        i2st = state.get("car2_imap_status", "pending_app_password")
                        i2ok = state.get("car2_imap_last_ok") or "尚未连线"
                        i2err = state.get("car2_imap_last_error") or "无"
                        st2 = dict(state.get("car2_stats", {}))
                        dgid = state.get("disney_group_chat_id") or cfg.get("TG_DISNEY_GROUP_CHAT_ID")
                        dgtitle = state.get("disney_group_title", "")
                        dist = state.get("disney_imap_status", "disabled")
                        diok = state.get("disney_imap_last_ok") or "尚未连线"
                        dierr = state.get("disney_imap_last_error") or "无"
                        dst = dict(state.get("disney_stats", {}))

                    qr_ok = "✅已就绪" if os.path.exists(QR_PATH) else "❌缺失"
                    av_on = "✅已启用" if ((cfg.get("ALIPAY_VERIFY_URL") or "").strip() and (cfg.get("ALIPAY_VERIFY_TOKEN") or "").strip()) else "未启用"

                    def car_block(cid, imap_label, imap_st, imap_ok, imap_err, stats_d):
                        car = db.get_car(cid) or {}
                        seats = db.list_seats(cid)
                        billable = [s for s in seats if s["status"] != "owner"]
                        active_cnt = sum(1 for s in billable if s["status"] == "active")
                        bound_cnt = sum(1 for s in billable if s["tg_user_id"])
                        sv = db.survey_stats(cid)
                        pin_mid = car.get("pinned_pay_msg_id") or ""
                        pin_st = f"📌 msg#{pin_mid}" if pin_mid else "无"
                        av_cnt = db.count_verified_alipay_orders(car_id=cid)
                        gtitle = html_lib.escape(car.get("group_title") or car.get("name") or f"{cid}号车")
                        gid_val = car.get("group_chat_id")
                        price_s = format_price_summary(car, seats=seats)
                        paid_cnt = len(sv["paid"])
                        unpaid_cnt = len(sv["renew"]) + len(sv["leave"]) + len(sv["pending"])
                        return (
                            f"🎬 <b>Netflix {cid}号车 · {gtitle}</b>（{imap_label}）\n"
                            f"• IMAP 状态：<b>{html_lib.escape(str(imap_st))}</b>（{html_lib.escape(str(imap_ok))}）｜错：{html_lib.escape(str(imap_err))}\n"
                            f"• 绑定群：<code>{gid_val}</code>｜宽限期：<b>{car.get('grace_days', 1)} 天</b>｜群置顶：{pin_st}\n"
                            f"• 计费：{price_s}｜车位：<b>{active_cnt}/{len(billable)}</b>（已绑ID {bound_cnt}/{len(billable)}）\n"
                            f"• 本季进度：💚已续费 {paid_cnt} / ⏳待续费 {unpaid_cnt}｜自动核销 {av_cnt} 笔\n"
                            f"• 累计推送：暂时码 {stats_d.get('temp_code',0)} / 登入码 {stats_d.get('login_code',0)} / 同户 {stats_d.get('household_update',0)} / 安全 {stats_d.get('security_alert',0)}"
                        )

                    da_st = db.disney_audit_stats()
                    d_mode = (db.get_setting("disney_otp_mode", "smart") or "smart").strip().lower()
                    d_pend_app = db.count_pending_disney_approvals()
                    c1_host, _, _, _, _ = get_car_imap_cfg(cfg, 1)
                    c2_host, _, _, _, _ = get_car_imap_cfg(cfg, 2)
                    d_host, _, _, _, _ = get_car_imap_cfg(cfg, "disney")
                    _, d_region_label = get_disney_allowed_region(cfg)
                    car_sections = []
                    for c_row in db.list_cars():
                        cid_i = int(c_row["car_id"])
                        if cid_i == 1:
                            car_sections.append(car_block(1, f"IMAP · {c1_host}", ist, iok, ierr, st1))
                        elif cid_i == 2:
                            car_sections.append(car_block(2, f"IMAP · {c2_host}", i2st, i2ok, i2err, st2))
                        else:
                            car_sections.append(car_block(cid_i, "未配置独立 IMAP", "disabled", "无", "无", {}))
                    send_tg(
                        token,
                        chat_id,
                        "📊 <b>Netflix &amp; Disney+ 合租管理 Bot 状态 (v3.2)</b>\n"
                        f"💳 收款码：{qr_ok}｜示例图：{'✅已就绪' if os.path.exists(PAY_EXAMPLE_PATH) else '未配置'}｜支付宝自动验真：{av_on}\n\n"
                        + "\n\n".join(car_sections)
                        + "\n\n"
                        f"🏰 <b>Disney+ 线 ({html_lib.escape(d_host)} · 实名领码 + 防改密拦截 + {html_lib.escape(d_region_label)}核验)</b>\n"
                        f"• IMAP 状态：<b>{html_lib.escape(dist)}</b>（{html_lib.escape(str(diok))}）｜错：{html_lib.escape(str(dierr))}\n"
                        f"• 绑定群：<code>{dgid}</code> {html_lib.escape(dgtitle)}\n"
                        f"• 审批模式：<b>{html_lib.escape(d_mode)}</b>（待审 {d_pend_app}）｜硬拦高危码：{dst.get('mydisney_otp_blocked',0)} 次\n"
                        f"• 实名领码：已领 {da_st['total_claimed']} 次（待领 {da_st['pending_codes']}）｜登录审计：{da_st['total_logins']} 次（合规 {da_st['sg_logins']} / 🚨 异常 {da_st['non_sg_warnings']}）\n"
                        f"• 邮件收信：验证码 {dst.get('passcode',0)} / 同户 {dst.get('household',0)} / 登录地 {dst.get('new_login',0)} / 安全 {dst.get('security_alert',0)}",
                    )

                elif cmd == "/recheck":
                    RECHECK_EVENT.set()
                    ICLOUD_RECHECK_EVENT.set()
                    DISNEY_RECHECK_EVENT.set()
                    send_tg(token, chat_id, "🔄 已触发立即重连全部 IMAP 邮箱通道。")

                elif cmd == "/testgroup":
                    cid_opt, _ = _extract_optional_car_id(args, db, default_car_id=default_cid)
                    cid = cid_opt or 1
                    car = db.get_car(cid) or {}
                    gid = car.get("group_chat_id")
                    if not gid:
                        send_tg(token, chat_id, f"⚠️ {cid}号车尚未绑定 Netflix 车友群。")
                    else:
                        send_tg(token, gid, f"🧪 测试通知：Netflix {cid}号车合租管理与验证码推送机器人运行正常！")
                        if chat_id != gid:
                            send_tg(token, chat_id, f"✅ 已向 {cid}号车群 <code>{gid}</code> 发送测试消息。")

                elif cmd == "/disneycard":
                    res_card, err = post_disney_guide_card(cfg, state, pin=True)
                    if err:
                        send_tg(token, chat_id, f"⚠️ {html_lib.escape(err)}")
                    elif chat_id != res_card["chat_id"]:
                        pin_note = "并已静默置顶" if res_card["pinned"] else "（置顶需给机器人管理员置顶权限）"
                        send_tg(
                            token,
                            chat_id,
                            f"✅ 已向 Disney+ 群 <code>{res_card['chat_id']}</code> 发送一键领码引导卡（msg#{res_card['message_id']}）{pin_note}。",
                        )

                elif cmd == "/testdisney":
                    dgid = get_disney_group_id(cfg, state)
                    if not dgid:
                        send_tg(token, chat_id, "⚠️ 尚未绑定 Disney+ 群，请在群内发 <code>/binddisney</code>。")
                    else:
                        text_card, btns_card = build_disney_guide_card(cfg)
                        send_tg(token, dgid, text_card, buttons=btns_card)
                        if chat_id != dgid:
                            send_tg(token, chat_id, f"✅ 已向 Disney+ 群 <code>{dgid}</code> 发送引导测试消息。")

                elif cmd in ("/start", "/help"):
                    car_lines = []
                    for c_row in db.list_cars():
                        cname = html_lib.escape(c_row.get("group_title") or c_row.get("name") or f"{c_row['car_id']}号车")
                        p_sum = format_price_summary(c_row)
                        car_lines.append(
                            f"• <b>Netflix {c_row['car_id']}号车（{cname}）</b>：{p_sum}｜宽限 {c_row.get('grace_days', 3)} 天"
                        )
                    _, d_region_label = get_disney_allowed_region(cfg)
                    send_tg(
                        token,
                        chat_id,
                        "👋 <b>Netflix &amp; Disney+ 合租管理与安全风控 Bot (v3.2)</b>\n\n"
                        + ("\n".join(car_lines) + "\n" if car_lines else "")
                        + f"• <b>Disney+ 群</b>：硬拦 MyDisney 账户码 + <code>/code</code> 实名领码 + {html_lib.escape(d_region_label)}登录核验\n"
                        "• 常用指令：<code>/seats</code>、<code>/sendqr 1 group</code>、<code>/renew 1:2</code>、<code>/setseat</code>、<code>/setprice</code>、<code>/setgrace</code>、<code>/addcar</code>、<code>/remind</code>、<code>/status</code>",
                    )
        except Exception as e:
            log.warning("TG poller error: %s", e)
            STOP_EVENT.wait(5)


def check_mailbox_once(M, cfg, state, db: CarpoolDB, car_id=1):
    cid = int(car_id)
    seen_key = "seen_uids" if cid == 1 else f"car{cid}_seen_uids"
    init_key = "initialized" if cid == 1 else f"car{cid}_initialized"

    typ, _ = M.select("INBOX", readonly=True)
    if typ != "OK":
        raise RuntimeError(f"Car {cid} failed to select INBOX")
    typ, data = M.uid("search", None, "FROM", '"netflix.com"')
    if typ != "OK":
        return
    uids = [u.decode("ascii", "ignore") for u in (data[0].split() if data and data[0] else [])]

    with STATE_LOCK:
        initialized = state.get(init_key, False)
        seen = set(state.get(seen_key, []))

    if not initialized:
        with STATE_LOCK:
            state[seen_key] = uids[-500:]
            state[init_key] = True
            save_state(state)
        log.info("Car %s initial sync complete: seeded %d existing Netflix UIDs.", cid, len(uids))
        return

    new_uids = [u for u in uids if u not in seen]
    for uid in new_uids:
        typ, msg_data = M.uid("fetch", uid, "(RFC822)")
        if typ != "OK" or not msg_data or not msg_data[0] or not isinstance(msg_data[0], tuple):
            continue
        raw = msg_data[0][1]
        msg = email.message_from_bytes(raw)
        _, sender_addr = parseaddr(msg.get("From", ""))
        subject = decode_mime(msg.get("Subject", ""))
        email_date = msg.get("Date", "")
        plain, html_raw = extract_bodies(msg)

        kind, info = classify_netflix_email(sender_addr, subject, plain, html_raw)
        log.info("Car %s new Netflix mail UID=%s from=%s subject=%r -> kind=%s", cid, uid, sender_addr, subject, kind)

        with STATE_LOCK:
            s_list = state.get(seen_key, [])
            if uid not in s_list:
                s_list.append(uid)
            state[seen_key] = s_list[-500:]
            save_state(state)

        if kind:
            format_and_dispatch(cfg, state, db, kind, info, subject, plain, html_raw, email_date, car_id=cid)


def imap_worker_loop(cfg, state, db: CarpoolDB):
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    auth_alert_sent = False

    while not STOP_EVENT.is_set():
        RECHECK_EVENT.clear()
        M = None
        try:
            cfg = load_env()
            c1_host, c1_port, c1_email, c1_pass, poll_sec = get_car_imap_cfg(cfg, 1)
            if not c1_email or not c1_pass:
                with STATE_LOCK:
                    state["imap_status"] = "disabled"
                    state["imap_last_error"] = ""
                    save_state(state)
                RECHECK_EVENT.wait(60)
                continue

            log.info("Connecting to Car 1 IMAP %s:%s ...", c1_host, c1_port)
            ctx = ssl.create_default_context()
            M = imaplib.IMAP4_SSL(c1_host, c1_port, ssl_context=ctx, timeout=20)
            M.login(c1_email, c1_pass)
            log.info("Car 1 IMAP login succeeded!")
            if auth_alert_sent:
                send_tg(token, owner_id, "✅ <b>Netflix 1号车 IMAP 已恢复正常连线！</b>")
                auth_alert_sent = False

            with STATE_LOCK:
                state["imap_status"] = "connected"
                state["imap_last_ok"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                state["imap_last_error"] = ""
                save_state(state)

            session_start = time.time()
            while not STOP_EVENT.is_set() and not RECHECK_EVENT.is_set():
                check_mailbox_once(M, cfg, state, db, car_id=1)
                with STATE_LOCK:
                    state["imap_last_ok"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                    save_state(state)
                if time.time() - session_start > 1500:
                    log.info("Periodic 25-min Car 1 IMAP session refresh.")
                    break
                if RECHECK_EVENT.wait(poll_sec):
                    break
                if STOP_EVENT.is_set():
                    break
                typ, _ = M.noop()
                if typ != "OK":
                    raise RuntimeError("IMAP NOOP failed")

        except imaplib.IMAP4.error as e:
            err_str = str(e)
            log.error("Car 1 IMAP error: %s", err_str)
            with STATE_LOCK:
                state["imap_status"] = "auth_error" if "authentication" in err_str.lower() else "imap_error"
                state["imap_last_error"] = err_str
                save_state(state)
            if "authentication" in err_str.lower():
                if not auth_alert_sent:
                    send_tg(token, owner_id, "⚠️ <b>Netflix 1号车 IMAP 认证失败</b>，请检查邮箱密码/应用专用密码后发 <code>/recheck</code> 重试。")
                    auth_alert_sent = True
                RECHECK_EVENT.wait(600)
            else:
                RECHECK_EVENT.wait(30)

        except Exception as e:
            log.error("Car 1 IMAP connection error: %s", e)
            with STATE_LOCK:
                state["imap_status"] = "reconnecting"
                state["imap_last_error"] = str(e)
                save_state(state)
            RECHECK_EVENT.wait(30)
        finally:
            if M is not None:
                try:
                    M.logout()
                except Exception:
                    pass


def icloud_netflix_worker_loop(cfg, state, db: CarpoolDB):
    """Independent IMAP worker for Netflix Car 2 (any IMAP server: iCloud / Gmail / GMX / Outlook)."""
    token = cfg["TG_BOT_TOKEN"]
    owner_id = int(cfg["TG_OWNER_CHAT_ID"])
    auth_alert_sent = False

    while not STOP_EVENT.is_set():
        ICLOUD_RECHECK_EVENT.clear()
        M = None
        try:
            cfg = load_env()
            ic_host, ic_port, ic_email, ic_pass, poll_sec = get_car_imap_cfg(cfg, 2)

            if not ic_email or not ic_pass:
                with STATE_LOCK:
                    state["car2_imap_status"] = "disabled"
                    state["car2_imap_last_error"] = ""
                    save_state(state)
                ICLOUD_RECHECK_EVENT.wait(60)
                continue

            log.info("Connecting to Car 2 IMAP %s:%s ...", ic_host, ic_port)
            ctx = ssl.create_default_context()
            M = imaplib.IMAP4_SSL(ic_host, ic_port, ssl_context=ctx, timeout=20)
            M.login(ic_email, ic_pass)
            log.info("Car 2 IMAP login succeeded!")
            if auth_alert_sent:
                send_tg(token, owner_id, "✅ <b>Netflix 2号车 IMAP 已恢复正常连线！</b>")
                auth_alert_sent = False

            with STATE_LOCK:
                state["car2_imap_status"] = "connected"
                state["car2_imap_last_ok"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                state["car2_imap_last_error"] = ""
                save_state(state)

            session_start = time.time()
            while not STOP_EVENT.is_set() and not ICLOUD_RECHECK_EVENT.is_set():
                check_mailbox_once(M, cfg, state, db, car_id=2)
                with STATE_LOCK:
                    state["car2_imap_last_ok"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                    save_state(state)
                if time.time() - session_start > 1500:
                    log.info("Periodic 25-min Car 2 IMAP session refresh.")
                    break
                if ICLOUD_RECHECK_EVENT.wait(poll_sec):
                    break
                if STOP_EVENT.is_set():
                    break
                typ, _ = M.noop()
                if typ != "OK":
                    raise RuntimeError("Car 2 IMAP NOOP failed")

        except imaplib.IMAP4.error as e:
            err_str = str(e)
            log.error("Car 2 IMAP error: %s", err_str)
            with STATE_LOCK:
                state["car2_imap_status"] = "auth_error" if "authentication" in err_str.lower() else "imap_error"
                state["car2_imap_last_error"] = err_str
                save_state(state)
            if "authentication" in err_str.lower():
                if not auth_alert_sent:
                    send_tg(token, owner_id, "⚠️ <b>Netflix 2号车 IMAP 认证失败</b>，请检查应用专用密码后发 <code>/recheck</code> 重试。")
                    auth_alert_sent = True
                ICLOUD_RECHECK_EVENT.wait(600)
            else:
                ICLOUD_RECHECK_EVENT.wait(30)

        except Exception as e:
            log.error("Car 2 IMAP connection error: %s", e)
            with STATE_LOCK:
                state["car2_imap_status"] = "reconnecting"
                state["car2_imap_last_error"] = str(e)
                save_state(state)
            ICLOUD_RECHECK_EVENT.wait(30)
        finally:
            if M is not None:
                try:
                    M.logout()
                except Exception:
                    pass


def main():
    global BOT_USERNAME, OWNER_USERNAME

    def handle_sig(signum, frame):
        log.info("Received signal %s, shutting down...", signum)
        STOP_EVENT.set()
        RECHECK_EVENT.set()
        ICLOUD_RECHECK_EVENT.set()
        DISNEY_RECHECK_EVENT.set()
        DISNEY_WAKE_EVENT.set()
        REMIND_NOW_EVENT.set()

    signal.signal(signal.SIGTERM, handle_sig)
    signal.signal(signal.SIGINT, handle_sig)

    if not os.path.exists(ENV_PATH) and not os.environ.get("TG_BOT_TOKEN"):
        log.error(
            "未找到配置文件 %s，且未通过环境变量传入 TG_BOT_TOKEN。请先复制 env.example 并填写 TG_BOT_TOKEN 与 TG_OWNER_CHAT_ID。",
            ENV_PATH,
        )
        sys.exit(1)

    cfg = load_env()
    token = (cfg.get("TG_BOT_TOKEN") or "").strip()
    owner_raw = (cfg.get("TG_OWNER_CHAT_ID") or "").strip()
    if not token or "YOUR_BOT_TOKEN" in token or not owner_raw.lstrip("-").isdigit():
        log.error(
            "配置未完成：请在 %s 中填写有效的 TG_BOT_TOKEN（从 @BotFather 获取）与数字格式的 TG_OWNER_CHAT_ID（从 @userinfobot 获取）。",
            ENV_PATH,
        )
        sys.exit(1)

    OWNER_USERNAME = (cfg.get("TG_OWNER_USERNAME") or "").strip().lstrip("@")
    BOT_USERNAME = (cfg.get("TG_BOT_USERNAME") or "").strip().lstrip("@")
    if not BOT_USERNAME:
        try:
            me = tg_api(token, "getMe", timeout=10)
            if me and me.get("ok") and isinstance(me.get("result"), dict):
                BOT_USERNAME = (me["result"].get("username") or "").strip().lstrip("@")
                if BOT_USERNAME:
                    log.info("Detected bot username via getMe: @%s", BOT_USERNAME)
        except Exception as e:
            log.warning("Could not auto-detect bot username via getMe: %s", e)

    state = load_state()
    if not state.get("disney_group_chat_id") and (cfg.get("TG_DISNEY_GROUP_CHAT_ID") or "").strip().lstrip("-").isdigit():
        state["disney_group_chat_id"] = int(cfg["TG_DISNEY_GROUP_CHAT_ID"].strip())
        save_state(state)

    _, _, c1_email, _, _ = get_car_imap_cfg(cfg, 1)
    _, _, c2_email, _, _ = get_car_imap_cfg(cfg, 2)
    c1_gid_env = (cfg.get("TG_GROUP_CHAT_ID") or "").strip()
    c1_gid = state.get("group_chat_id") or (int(c1_gid_env) if c1_gid_env.lstrip("-").isdigit() else None)
    c2_gid_env = (cfg.get("TG_CAR2_GROUP_CHAT_ID") or "").strip()
    c2_gid = int(c2_gid_env) if c2_gid_env.lstrip("-").isdigit() else None

    cars_init = load_cars_init_json(ENV_PATH)
    try:
        def_price = float(cfg.get("DEFAULT_QUARTER_PRICE") or "55")
    except Exception:
        def_price = 55.0
    try:
        def_grace = max(1, int(cfg.get("DEFAULT_GRACE_DAYS") or "3"))
    except Exception:
        def_grace = 3

    db = CarpoolDB(
        default_email=c1_email,
        default_group_chat_id=c1_gid,
        default_group_title=state.get("group_title", ""),
        cars_init=cars_init,
        default_price=def_price,
        default_grace_days=def_grace,
        default_car2_email=c2_email,
        default_car2_group_chat_id=c2_gid,
    )
    register_bot_commands(token, int(owner_raw), disney_gid=get_disney_group_id(cfg, state))

    t_tg = threading.Thread(target=tg_poller_loop, args=(cfg, state, db), name="tg-poller", daemon=True)
    t_sched = threading.Thread(target=scheduler_loop, args=(cfg, state, db), name="carpool-sched", daemon=True)
    t_gmail = threading.Thread(target=gmail_disney_worker_loop, args=(cfg, state, db), name="gmail-disney", daemon=True)
    t_icloud = threading.Thread(target=icloud_netflix_worker_loop, args=(cfg, state, db), name="icloud-car2", daemon=True)
    t_tg.start()
    t_sched.start()
    t_gmail.start()
    t_icloud.start()

    imap_worker_loop(cfg, state, db)
    t_icloud.join(timeout=5)
    t_gmail.join(timeout=5)
    t_tg.join(timeout=5)
    t_sched.join(timeout=3)
    log.info("Stopped cleanly.")


if __name__ == "__main__":
    main()
