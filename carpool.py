#!/usr/bin/env python3
import calendar
import html as html_lib
import os
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone

DATA_DIR = os.environ.get("BOT_DATA_DIR", "/var/lib/netflix-tg-bot")
DB_PATH = os.environ.get("BOT_DB_PATH", os.path.join(DATA_DIR, "carpool.db"))
QR_PATH = os.environ.get("BOT_QR_PATH", os.path.join(DATA_DIR, "pay_qr.jpg"))
PAY_EXAMPLE_PATH = os.environ.get("BOT_PAY_EXAMPLE_PATH", os.path.join(DATA_DIR, "pay_example.jpg"))
HKT = timezone(timedelta(hours=int(os.environ.get("BOT_TIMEZONE_OFFSET_HOURS", "8"))))

DEFAULT_PAY_INFO = (
    "请扫描收款码完成季付转账后，直接把付款截图发到本群（或私聊机器人），核验确认后自动顺延有效期。"
)


def today_hkt() -> date:
    return datetime.now(HKT).date()


def now_hkt() -> datetime:
    return datetime.now(HKT)


def add_months(iso_date: str, months: int) -> str:
    d = date.fromisoformat(iso_date)
    total_m = (d.year * 12 + (d.month - 1)) + months
    y = total_m // 12
    m = (total_m % 12) + 1
    last_day = calendar.monthrange(y, m)[1]
    orig_last_day = calendar.monthrange(d.year, d.month)[1]
    day = last_day if d.day == orig_last_day else min(d.day, last_day)
    return date(y, m, day).isoformat()


def norm_username(u: str) -> str:
    return (u or "").strip().lstrip("@").lower()


def norm_name(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").strip()).lower()


def effective_intent(seat: dict) -> str:
    """Return active renewal intent ('renew'|'leave'|'') matching seat's current expire_date."""
    intent = (seat.get("renewal_intent") or "").strip()
    if intent in ("renew", "leave") and seat.get("intent_for_expire") == seat.get("expire_date"):
        return intent
    return ""


def format_price_num(val) -> str:
    try:
        f = float(val)
    except Exception:
        return str(val)
    if abs(f - round(f)) < 1e-6:
        return str(int(round(f)))
    return f"{f:.2f}".rstrip("0").rstrip(".")


def calc_renewal_amount(car: dict, expire_date: str = "", quarters: int = 1, today: date = None) -> float:
    """Calculate total renewal amount for N quarters, supporting promo transition pricing per car."""
    q = max(1, int(quarters))
    reg_price = float(car.get("quarter_price") or 55.0)
    promo_price = float(car.get("promo_price") or 0.0)
    cutoff = (car.get("promo_cutoff_expire") or "").strip()
    grace_days = max(1, int(car.get("grace_days") or 1))
    today = today or today_hkt()

    if not promo_price or not cutoff:
        return round(reg_price * q, 2)

    cur_base = (expire_date or "").strip()
    try:
        exp_d = date.fromisoformat(cur_base)
        overdue = (today - exp_d).days
        if overdue > grace_days:
            cur_base = today.isoformat()
    except Exception:
        cur_base = today.isoformat()

    total = 0.0
    for _ in range(q):
        if cur_base <= cutoff:
            total += promo_price
        else:
            total += reg_price
        try:
            cur_base = add_months(cur_base, 3)
        except Exception:
            break
    return round(total, 2)


def car_has_promo_seats(car: dict, seats=None) -> bool:
    promo = float(car.get("promo_price") or 0.0)
    cutoff = (car.get("promo_cutoff_expire") or "").strip()
    if promo <= 0 or not cutoff:
        return False
    if seats is None:
        return True
    for s in seats:
        if s.get("status") != "active":
            continue
        exp = (s.get("expire_date") or "").strip()
        if exp and exp <= cutoff:
            return True
    return False


def format_price_summary(car: dict, seats=None, expire_date: str = "") -> str:
    reg_s = format_price_num(car.get("quarter_price") or 55)
    promo = float(car.get("promo_price") or 0.0)
    cutoff = (car.get("promo_cutoff_expire") or "").strip()
    if promo > 0 and cutoff:
        show_promo = (bool(expire_date) and expire_date <= cutoff) or (not expire_date and car_has_promo_seats(car, seats))
        if show_promo:
            promo_s = format_price_num(promo)
            try:
                next_start = (date.fromisoformat(cutoff) + timedelta(days=1)).isoformat()
                after_start = (date.fromisoformat(add_months(cutoff, 3)) + timedelta(days=1)).isoformat()
            except Exception:
                next_start = "本期"
                after_start = "下下期"
            return f"本期（{next_start} 起）<b>{promo_s} 元 / 季</b>，下下期起（{after_start} 起）<b>{reg_s} 元 / 季</b>"
    return f"季付 <b>{reg_s} 元 / 季（3个月）</b>"


def format_seat_identity_plain(seat: dict) -> str:
    """Plain-text user label without fake '@' when member has no Telegram username."""
    if seat.get("status") == "owner":
        return "车主自用"
    if seat.get("tg_username"):
        disp = (seat.get("tg_username_display") or seat["tg_username"]).lstrip("@")
        return f"@{disp}"
    if seat.get("tg_display_name"):
        return seat["tg_display_name"]
    if seat.get("tg_name_hint"):
        return seat["tg_name_hint"]
    if seat.get("tg_username_display"):
        return seat["tg_username_display"]
    return "（空位）" if seat.get("status") == "vacant" else f"车位{seat.get('seat_no', '?')}"


def format_seat_identity_html(seat: dict, clickable: bool = True) -> str:
    """HTML user mention/label: @username when available, clickable tg://user link when user_id bound, else hint."""
    esc = html_lib.escape
    if seat.get("status") == "owner":
        return "车主自用"
    if seat.get("tg_username"):
        disp = (seat.get("tg_username_display") or seat["tg_username"]).lstrip("@")
        if clickable and seat.get("tg_user_id"):
            return f'<a href="tg://user?id={int(seat["tg_user_id"])}">@{esc(disp)}</a>'
        return f"@{esc(disp)}"
    label = (
        seat.get("tg_display_name")
        or seat.get("tg_name_hint")
        or seat.get("tg_username_display")
        or seat.get("profile_name")
        or f"车位{seat.get('seat_no', '?')}"
    )
    if clickable and seat.get("tg_user_id"):
        return f'<a href="tg://user?id={int(seat["tg_user_id"])}">{esc(label)}</a>'
    return esc(label)


def parse_car_seat_query(raw: str, default_car_id: int = 1):
    """Parse '2:3' -> (2, '3'), '3' -> (default_car_id, '3'), '@alice' -> (None, '@alice')."""
    q = (raw or "").strip()
    m = re.fullmatch(r"(\d+):(\d+)", q)
    if m:
        return int(m.group(1)), m.group(2)
    if q.isdigit():
        return default_car_id, q
    return None, q


class CarpoolDB:
    def __init__(
        self,
        path=DB_PATH,
        default_email="",
        default_group_chat_id=None,
        default_group_title="",
        cars_init=None,
        default_price=55.0,
        default_grace_days=3,
        default_car2_email="",
        default_car2_group_chat_id=None,
    ):
        self.path = path
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_db(
            default_email=default_email,
            default_group_chat_id=default_group_chat_id,
            default_group_title=default_group_title,
            cars_init=cars_init,
            default_price=default_price,
            default_grace_days=default_grace_days,
            default_car2_email=default_car2_email,
            default_car2_group_chat_id=default_car2_group_chat_id,
        )

    def _conn(self):
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(
        self,
        default_email="",
        default_group_chat_id=None,
        default_group_title="",
        cars_init=None,
        default_price=55.0,
        default_grace_days=3,
        default_car2_email="",
        default_car2_group_chat_id=None,
    ):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS cars (
                    car_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    group_chat_id INTEGER,
                    group_title TEXT NOT NULL DEFAULT '',
                    netflix_email TEXT NOT NULL DEFAULT '',
                    netflix_password TEXT NOT NULL DEFAULT '',
                    quarter_price REAL NOT NULL DEFAULT 55.0,
                    promo_price REAL NOT NULL DEFAULT 0.0,
                    promo_cutoff_expire TEXT NOT NULL DEFAULT '',
                    grace_days INTEGER NOT NULL DEFAULT 1,
                    pay_info TEXT NOT NULL DEFAULT '',
                    auto_kick_enabled INTEGER NOT NULL DEFAULT 1,
                    survey_chat_id TEXT NOT NULL DEFAULT '',
                    survey_msg_id TEXT NOT NULL DEFAULT '',
                    survey_all_done_notified TEXT NOT NULL DEFAULT '',
                    pinned_pay_chat_id TEXT NOT NULL DEFAULT '',
                    pinned_pay_msg_id TEXT NOT NULL DEFAULT '',
                    imap_channel TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS settings (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS observed_members (
                    car_id INTEGER NOT NULL,
                    tg_user_id INTEGER NOT NULL,
                    tg_username TEXT NOT NULL DEFAULT '',
                    tg_display_name TEXT NOT NULL DEFAULT '',
                    last_seen TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (car_id, tg_user_id)
                );
                CREATE TABLE IF NOT EXISTS renewal_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    car_id INTEGER NOT NULL DEFAULT 1,
                    seat_no INTEGER NOT NULL,
                    tg_username TEXT NOT NULL DEFAULT '',
                    quarters INTEGER NOT NULL DEFAULT 1,
                    amount_cny REAL NOT NULL DEFAULT 55.0,
                    old_expire TEXT NOT NULL DEFAULT '',
                    new_expire TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS payment_proofs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    car_id INTEGER NOT NULL DEFAULT 1,
                    seat_no INTEGER NOT NULL,
                    tg_user_id INTEGER,
                    tg_username TEXT NOT NULL DEFAULT '',
                    file_id TEXT NOT NULL DEFAULT '',
                    file_unique_id TEXT NOT NULL DEFAULT '',
                    source_chat_id INTEGER,
                    source_msg_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL DEFAULT '',
                    resolved_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS verified_alipay_orders (
                    trade_no TEXT PRIMARY KEY,
                    out_trade_no TEXT NOT NULL DEFAULT '',
                    car_id INTEGER NOT NULL DEFAULT 1,
                    seat_no INTEGER NOT NULL,
                    quarters INTEGER NOT NULL DEFAULT 1,
                    amount_cny REAL NOT NULL DEFAULT 0,
                    pay_date TEXT NOT NULL DEFAULT '',
                    proof_id INTEGER,
                    tg_user_id INTEGER,
                    used_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_verified_alipay_out_trade_no
                    ON verified_alipay_orders(out_trade_no);
                CREATE TABLE IF NOT EXISTS bind_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    car_id INTEGER NOT NULL DEFAULT 1,
                    req_type TEXT NOT NULL DEFAULT 'seat',
                    seat_no INTEGER NOT NULL,
                    tg_user_id INTEGER NOT NULL,
                    tg_username TEXT NOT NULL DEFAULT '',
                    tg_display_name TEXT NOT NULL DEFAULT '',
                    proposed_profile TEXT NOT NULL DEFAULT '',
                    source_chat_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL DEFAULT '',
                    resolved_at TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS disney_passcodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL DEFAULT 'passcode',
                    code TEXT NOT NULL,
                    subject TEXT NOT NULL DEFAULT '',
                    email_date TEXT NOT NULL DEFAULT '',
                    received_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    claimed_by_user_id INTEGER,
                    claimed_by_username TEXT NOT NULL DEFAULT '',
                    claimed_by_name TEXT NOT NULL DEFAULT '',
                    claimed_at REAL,
                    matched_login_id INTEGER
                );
                CREATE INDEX IF NOT EXISTS idx_disney_passcodes_status_recv
                    ON disney_passcodes(status, received_at DESC);
                CREATE TABLE IF NOT EXISTS disney_login_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    passcode_id INTEGER,
                    tg_user_id INTEGER,
                    tg_username TEXT NOT NULL DEFAULT '',
                    tg_display_name TEXT NOT NULL DEFAULT '',
                    device TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    country_code TEXT NOT NULL DEFAULT '',
                    login_time TEXT NOT NULL DEFAULT '',
                    is_sg INTEGER NOT NULL DEFAULT 0,
                    warning_no INTEGER NOT NULL DEFAULT 0,
                    claim_delay_sec INTEGER,
                    created_at TEXT NOT NULL DEFAULT '',
                    created_ts REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_disney_login_audit_user_sg
                    ON disney_login_audit(tg_user_id, is_sg);
                CREATE TABLE IF NOT EXISTS disney_approval_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tg_user_id INTEGER NOT NULL,
                    tg_username TEXT NOT NULL DEFAULT '',
                    tg_display_name TEXT NOT NULL DEFAULT '',
                    chat_id INTEGER NOT NULL,
                    reply_to_msg_id INTEGER,
                    reason TEXT NOT NULL DEFAULT '',
                    passcode_id INTEGER,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    resolved_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_disney_approval_status_user
                    ON disney_approval_requests(status, tg_user_id, created_at DESC);
                """
            )

            # Check whether seats exists and whether it is legacy single-car schema (missing car_id)
            seats_exists = c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats'"
            ).fetchone()
            if not seats_exists:
                self._create_seats_table(c)
            else:
                seat_cols = {r[1] for r in c.execute("PRAGMA table_info(seats)")}
                if "car_id" not in seat_cols:
                    # Atomic migration from v2 single-car seats -> v3 multi-car seats(car_id, seat_no)
                    c.execute("ALTER TABLE seats RENAME TO seats_v2_legacy")
                    self._create_seats_table(c)
                    old_cols = {r[1] for r in c.execute("PRAGMA table_info(seats_v2_legacy)")}
                    rem14 = "reminded_14d" if "reminded_14d" in old_cols else "''"
                    rint = "renewal_intent" if "renewal_intent" in old_cols else "''"
                    iexp = "intent_for_expire" if "intent_for_expire" in old_cols else "''"
                    iupd = "intent_updated_at" if "intent_updated_at" in old_cols else "''"
                    c.execute(
                        f"""
                        INSERT INTO seats(
                            car_id, seat_no, profile_name, pin, tg_username, tg_username_display,
                            tg_user_id, tg_display_name, tg_name_hint, expire_date, status,
                            reminded_14d, reminded_7d, reminded_3d, reminded_1d, reminded_0d,
                            reminded_grace_mid, reminded_grace_last, kicked_for_expire,
                            renewal_intent, intent_for_expire, intent_updated_at, note, updated_at
                        )
                        SELECT
                            1, seat_no, profile_name, pin, tg_username, tg_username_display,
                            tg_user_id, '', '', expire_date, status,
                            {rem14}, reminded_7d, reminded_3d, reminded_1d, reminded_0d,
                            '', '', kicked_for_expire,
                            {rint}, {iexp}, {iupd}, note, updated_at
                        FROM seats_v2_legacy
                        """
                    )
                    c.execute("DROP TABLE seats_v2_legacy")
                else:
                    for col_name in (
                        "tg_display_name",
                        "tg_name_hint",
                        "reminded_20d",
                        "reminded_14d",
                        "reminded_grace_mid",
                        "reminded_grace_last",
                        "renewal_intent",
                        "intent_for_expire",
                        "intent_updated_at",
                    ):
                        if col_name not in seat_cols:
                            c.execute(f"ALTER TABLE seats ADD COLUMN {col_name} TEXT NOT NULL DEFAULT ''")

            # Migrate car_id onto auxiliary tables if upgrading from v2
            for tbl in ("renewal_log", "payment_proofs", "verified_alipay_orders", "bind_requests"):
                tcols = {r[1] for r in c.execute(f"PRAGMA table_info({tbl})")}
                if "car_id" not in tcols:
                    c.execute(f"ALTER TABLE {tbl} ADD COLUMN car_id INTEGER NOT NULL DEFAULT 1")

            audit_cols = {r[1] for r in c.execute("PRAGMA table_info(disney_login_audit)")}
            if "created_ts" not in audit_cols:
                c.execute("ALTER TABLE disney_login_audit ADD COLUMN created_ts REAL NOT NULL DEFAULT 0")

            defaults = {
                "netflix_email": default_email or "",
                "netflix_password": "",
                "quarter_price": format_price_num(default_price),
                "pay_info": DEFAULT_PAY_INFO,
                "auto_kick_enabled": "1",
                "survey_chat_id": "",
                "survey_msg_id": "",
                "survey_all_done_notified": "",
                "disney_otp_mode": "smart",
            }
            for k, v in defaults.items():
                c.execute("INSERT OR IGNORE INTO settings(k, v) VALUES(?, ?)", (k, v))

            # Seed initial cars ONLY when cars table is completely empty (first boot)
            existing_cars_cnt = c.execute("SELECT COUNT(*) FROM cars").fetchone()[0]
            if existing_cars_cnt == 0:
                seed_cars = []
                if isinstance(cars_init, list) and cars_init:
                    seed_cars = cars_init
                else:
                    smap = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM settings")}
                    c1_gid = default_group_chat_id
                    if c1_gid is None and smap.get("survey_chat_id", "").lstrip("-").isdigit():
                        c1_gid = int(smap["survey_chat_id"])
                    try:
                        c1_price = float(smap.get("quarter_price") or default_price or 55.0)
                    except Exception:
                        c1_price = float(default_price or 55.0)
                    seed_cars.append(
                        {
                            "car_id": 1,
                            "name": "1号车 · Netflix合租",
                            "group_chat_id": c1_gid,
                            "group_title": default_group_title or "Netflix 1号车",
                            "netflix_email": smap.get("netflix_email") or default_email or "",
                            "netflix_password": smap.get("netflix_password") or "",
                            "quarter_price": c1_price,
                            "promo_price": 0.0,
                            "promo_cutoff_expire": "",
                            "grace_days": max(1, int(default_grace_days or 3)),
                            "pay_info": smap.get("pay_info") or DEFAULT_PAY_INFO,
                            "auto_kick_enabled": 1 if smap.get("auto_kick_enabled", "1") == "1" else 0,
                            "imap_channel": "car1",
                            "seat_count": 5,
                        }
                    )
                    if default_car2_email or default_car2_group_chat_id is not None:
                        seed_cars.append(
                            {
                                "car_id": 2,
                                "name": "2号车 · Netflix合租",
                                "group_chat_id": default_car2_group_chat_id,
                                "group_title": "Netflix 2号车",
                                "netflix_email": default_car2_email or "",
                                "netflix_password": "",
                                "quarter_price": c1_price,
                                "promo_price": 0.0,
                                "promo_cutoff_expire": "",
                                "grace_days": max(1, int(default_grace_days or 3)),
                                "pay_info": DEFAULT_PAY_INFO,
                                "auto_kick_enabled": 1,
                                "imap_channel": "car2",
                                "seat_count": 5,
                            }
                        )

                for idx, car_cfg in enumerate(seed_cars, start=1):
                    cid = int(car_cfg.get("car_id") or idx)
                    gid_raw = car_cfg.get("group_chat_id")
                    gid_val = int(gid_raw) if (gid_raw is not None and str(gid_raw).strip().lstrip("-").isdigit()) else None
                    c.execute(
                        """
                        INSERT INTO cars(
                            car_id, name, group_chat_id, group_title, netflix_email, netflix_password,
                            quarter_price, promo_price, promo_cutoff_expire, grace_days, pay_info,
                            auto_kick_enabled, survey_chat_id, survey_msg_id, survey_all_done_notified,
                            pinned_pay_chat_id, pinned_pay_msg_id, imap_channel, created_at
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', '', '', '', ?, ?)
                        """,
                        (
                            cid,
                            str(car_cfg.get("name") or f"{cid}号车 · Netflix合租"),
                            gid_val,
                            str(car_cfg.get("group_title") or car_cfg.get("name") or f"Netflix {cid}号车"),
                            str(car_cfg.get("netflix_email") or ""),
                            str(car_cfg.get("netflix_password") or ""),
                            float(car_cfg.get("quarter_price") or default_price or 55.0),
                            float(car_cfg.get("promo_price") or 0.0),
                            str(car_cfg.get("promo_cutoff_expire") or ""),
                            max(1, int(car_cfg.get("grace_days") or default_grace_days or 3)),
                            str(car_cfg.get("pay_info") or DEFAULT_PAY_INFO),
                            1 if int(car_cfg.get("auto_kick_enabled", 1)) == 1 else 0,
                            str(car_cfg.get("imap_channel") or f"car{cid}"),
                            ts,
                        ),
                    )
                    cnt_s = c.execute("SELECT COUNT(*) FROM seats WHERE car_id=?", (cid,)).fetchone()[0]
                    if cnt_s == 0:
                        seats_cfg = car_cfg.get("seats")
                        if isinstance(seats_cfg, list) and seats_cfg:
                            for s_idx, sc in enumerate(seats_cfg, start=1):
                                sno = int(sc.get("seat_no") or s_idx)
                                uname_raw = str(sc.get("tg_username") or "").strip()
                                uid_raw = sc.get("tg_user_id")
                                uid_val = int(uid_raw) if (uid_raw is not None and str(uid_raw).strip().isdigit()) else None
                                exp_val = str(sc.get("expire_date") or "").strip()
                                st_val = str(sc.get("status") or "").strip().lower()
                                if st_val not in ("active", "vacant", "owner", "expired"):
                                    st_val = "active" if (uname_raw or uid_val or sc.get("tg_name_hint") or exp_val) else "vacant"
                                c.execute(
                                    """
                                    INSERT INTO seats(
                                        car_id, seat_no, profile_name, pin, tg_username, tg_username_display,
                                        tg_user_id, tg_display_name, tg_name_hint, expire_date, status, note, updated_at
                                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                    """,
                                    (
                                        cid,
                                        sno,
                                        str(sc.get("profile_name") or f"车位 {sno}"),
                                        str(sc.get("pin") or ""),
                                        norm_username(uname_raw),
                                        uname_raw.lstrip("@") if uname_raw else "",
                                        uid_val,
                                        str(sc.get("tg_display_name") or ""),
                                        str(sc.get("tg_name_hint") or ""),
                                        exp_val,
                                        st_val,
                                        str(sc.get("note") or ""),
                                        ts,
                                    ),
                                )
                        else:
                            seat_count = max(1, min(10, int(car_cfg.get("seat_count") or 5)))
                            for sno in range(1, seat_count + 1):
                                c.execute(
                                    """
                                    INSERT INTO seats(
                                        car_id, seat_no, profile_name, pin, tg_username, tg_username_display,
                                        tg_user_id, tg_display_name, tg_name_hint, expire_date, status, note, updated_at
                                    ) VALUES(?, ?, ?, '', '', '', NULL, '', '', '', 'vacant', '', ?)
                                    """,
                                    (cid, sno, f"车位 {sno}", ts),
                                )
        try:
            os.chmod(self.path, 0o600)
        except Exception:
            pass

    @staticmethod
    def _create_seats_table(c):
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS seats (
                car_id INTEGER NOT NULL DEFAULT 1,
                seat_no INTEGER NOT NULL,
                profile_name TEXT NOT NULL DEFAULT '',
                pin TEXT NOT NULL DEFAULT '',
                tg_username TEXT NOT NULL DEFAULT '',
                tg_username_display TEXT NOT NULL DEFAULT '',
                tg_user_id INTEGER,
                tg_display_name TEXT NOT NULL DEFAULT '',
                tg_name_hint TEXT NOT NULL DEFAULT '',
                expire_date TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active',
                reminded_20d TEXT NOT NULL DEFAULT '',
                reminded_14d TEXT NOT NULL DEFAULT '',
                reminded_7d TEXT NOT NULL DEFAULT '',
                reminded_3d TEXT NOT NULL DEFAULT '',
                reminded_1d TEXT NOT NULL DEFAULT '',
                reminded_0d TEXT NOT NULL DEFAULT '',
                reminded_grace_mid TEXT NOT NULL DEFAULT '',
                reminded_grace_last TEXT NOT NULL DEFAULT '',
                kicked_for_expire TEXT NOT NULL DEFAULT '',
                renewal_intent TEXT NOT NULL DEFAULT '',
                intent_for_expire TEXT NOT NULL DEFAULT '',
                intent_updated_at TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (car_id, seat_no)
            )
            """
        )

    # --- Global Settings ---

    def get_setting(self, k, default=""):
        with self._conn() as c:
            row = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
            return row["v"] if row else default

    def set_setting(self, k, v):
        with self._conn() as c:
            c.execute("INSERT INTO settings(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

    # --- Car Management ---

    def list_cars(self):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM cars ORDER BY car_id")]

    def get_car(self, car_id=1):
        with self._conn() as c:
            r = c.execute("SELECT * FROM cars WHERE car_id=?", (int(car_id),)).fetchone()
            return dict(r) if r else None

    def get_car_by_group(self, chat_id):
        if chat_id is None:
            return None
        with self._conn() as c:
            r = c.execute("SELECT * FROM cars WHERE group_chat_id=?", (int(chat_id),)).fetchone()
            return dict(r) if r else None

    def get_car_by_imap(self, channel):
        ch = (channel or "").strip().lower()
        if not ch:
            return None
        with self._conn() as c:
            r = c.execute("SELECT * FROM cars WHERE LOWER(imap_channel)=?", (ch,)).fetchone()
            return dict(r) if r else None

    def create_car(
        self,
        car_id,
        name,
        group_chat_id=None,
        group_title="",
        netflix_email="",
        quarter_price=55.0,
        promo_price=0.0,
        promo_cutoff_expire="",
        grace_days=3,
        pay_info="",
        imap_channel="",
        seat_count=5,
    ):
        cid = int(car_id)
        if cid < 1:
            raise ValueError("车号必须 >= 1")
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            if c.execute("SELECT 1 FROM cars WHERE car_id=?", (cid,)).fetchone():
                raise ValueError(f"{cid}号车已存在")
            c.execute(
                """
                INSERT INTO cars(
                    car_id, name, group_chat_id, group_title, netflix_email, netflix_password,
                    quarter_price, promo_price, promo_cutoff_expire, grace_days, pay_info,
                    auto_kick_enabled, survey_chat_id, survey_msg_id, survey_all_done_notified,
                    pinned_pay_chat_id, pinned_pay_msg_id, imap_channel, created_at
                ) VALUES(?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, 1, '', '', '', '', '', ?, ?)
                """,
                (
                    cid,
                    str(name or f"{cid}号车 · Netflix合租"),
                    int(group_chat_id) if group_chat_id is not None else None,
                    str(group_title or name or f"Netflix {cid}号车"),
                    str(netflix_email or ""),
                    float(quarter_price or 55.0),
                    float(promo_price or 0.0),
                    str(promo_cutoff_expire or ""),
                    max(1, int(grace_days or 3)),
                    str(pay_info or DEFAULT_PAY_INFO),
                    str(imap_channel or f"car{cid}"),
                    ts,
                ),
            )
            for sno in range(1, max(1, min(10, int(seat_count or 5))) + 1):
                c.execute(
                    """
                    INSERT OR IGNORE INTO seats(
                        car_id, seat_no, profile_name, pin, tg_username, tg_username_display,
                        tg_user_id, tg_display_name, tg_name_hint, expire_date, status, note, updated_at
                    ) VALUES(?, ?, ?, '', '', '', NULL, '', '', '', 'vacant', '', ?)
                    """,
                    (cid, sno, f"车位 {sno}", ts),
                )
            r = c.execute("SELECT * FROM cars WHERE car_id=?", (cid,)).fetchone()
            return dict(r) if r else None

    def update_car(self, car_id, **kwargs):
        allowed = {
            "name",
            "group_chat_id",
            "group_title",
            "netflix_email",
            "netflix_password",
            "quarter_price",
            "promo_price",
            "promo_cutoff_expire",
            "grace_days",
            "pay_info",
            "auto_kick_enabled",
            "survey_chat_id",
            "survey_msg_id",
            "survey_all_done_notified",
            "pinned_pay_chat_id",
            "pinned_pay_msg_id",
            "imap_channel",
        }
        updates = [(k, v) for k, v in kwargs.items() if k in allowed]
        if not updates:
            return self.get_car(car_id)
        cols_sql = ", ".join(f"{k}=?" for k, _ in updates)
        vals = [v for _, v in updates] + [int(car_id)]
        with self._conn() as c:
            c.execute(f"UPDATE cars SET {cols_sql} WHERE car_id=?", vals)
            r = c.execute("SELECT * FROM cars WHERE car_id=?", (int(car_id),)).fetchone()
            return dict(r) if r else None

    # --- Seat Queries & Auto-Recognition ---

    def list_seats(self, car_id=1):
        with self._conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM seats WHERE car_id=? ORDER BY seat_no", (int(car_id),))]

    def list_observed_members(self, car_id):
        with self._conn() as c:
            return [
                dict(r)
                for r in c.execute(
                    "SELECT * FROM observed_members WHERE car_id=? ORDER BY last_seen DESC",
                    (int(car_id),),
                )
            ]

    def find_seat(self, query, car_id=None):
        """Find seat by 'car:seat', numeric seat_no (requires car_id or defaults to 1), tg_user_id, or @username."""
        q = str(query).strip()
        m = re.fullmatch(r"(\d+):(\d+)", q)
        if m:
            cid, sno = int(m.group(1)), int(m.group(2))
            with self._conn() as c:
                r = c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, sno)).fetchone()
                return dict(r) if r else None
        with self._conn() as c:
            if q.isdigit():
                num = int(q)
                cid = int(car_id) if car_id is not None else 1
                r = c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, num)).fetchone()
                if r:
                    return dict(r)
                if car_id is not None:
                    r = c.execute("SELECT * FROM seats WHERE car_id=? AND tg_user_id=?", (cid, num)).fetchone()
                else:
                    r = c.execute("SELECT * FROM seats WHERE tg_user_id=? ORDER BY car_id LIMIT 1", (num,)).fetchone()
                return dict(r) if r else None
            u = norm_username(q)
            if car_id is not None:
                r = c.execute("SELECT * FROM seats WHERE car_id=? AND tg_username=?", (int(car_id), u)).fetchone()
                if r:
                    return dict(r)
            r = c.execute("SELECT * FROM seats WHERE tg_username=? ORDER BY car_id LIMIT 1", (u,)).fetchone()
            return dict(r) if r else None

    def find_seats_by_user(self, tg_user_id, tg_username="", tg_display_name="", car_id=None):
        """Return matching rider seats (excluding 'owner' seats) for a TG user across car_id or all cars."""
        u = norm_username(tg_username)
        dn = norm_name(tg_display_name)
        matches = []
        seen = set()
        with self._conn() as c:
            scope_sql = " AND car_id=?" if car_id is not None else ""
            scope_arg = (int(car_id),) if car_id is not None else ()

            if tg_user_id:
                rows = c.execute(
                    f"SELECT * FROM seats WHERE status<>'owner' AND tg_user_id=?{scope_sql} ORDER BY car_id, seat_no",
                    (int(tg_user_id),) + scope_arg,
                ).fetchall()
                for r in rows:
                    key = (r["car_id"], r["seat_no"])
                    if key not in seen:
                        seen.add(key)
                        matches.append(dict(r))

            if u:
                rows = c.execute(
                    f"SELECT * FROM seats WHERE status<>'owner' AND tg_username=?{scope_sql} ORDER BY car_id, seat_no",
                    (u,) + scope_arg,
                ).fetchall()
                for r in rows:
                    key = (r["car_id"], r["seat_no"])
                    if key not in seen:
                        seen.add(key)
                        matches.append(dict(r))

            if not matches and dn:
                rows = c.execute(
                    f"SELECT * FROM seats WHERE status='active' AND tg_username='' AND tg_user_id IS NULL AND tg_name_hint<>''{scope_sql}",
                    scope_arg,
                ).fetchall()
                name_hits = [dict(r) for r in rows if norm_name(r["tg_name_hint"]) == dn]
                if len(name_hits) == 1:
                    matches.append(name_hits[0])
        return matches

    def find_seat_by_user(self, tg_user_id, tg_username="", tg_display_name="", car_id=None):
        hits = self.find_seats_by_user(tg_user_id, tg_username, tg_display_name=tg_display_name, car_id=car_id)
        return hits[0] if hits else None

    def touch_tg_user(self, tg_user_id, tg_username="", tg_display_name="", car_id=None):
        """Observe a group member and auto-bind their numeric TG ID when username or exact name hint matches."""
        if not tg_user_id:
            return []
        uid = int(tg_user_id)
        u = norm_username(tg_username)
        u_disp = (tg_username or "").strip().lstrip("@")
        d_clean = (tg_display_name or "").strip()[:80]
        dn = norm_name(d_clean)
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        bound = []

        with self._conn() as c:
            if car_id is not None:
                c.execute(
                    """
                    INSERT INTO observed_members(car_id, tg_user_id, tg_username, tg_display_name, last_seen)
                    VALUES(?, ?, ?, ?, ?)
                    ON CONFLICT(car_id, tg_user_id) DO UPDATE SET
                        tg_username=excluded.tg_username,
                        tg_display_name=CASE WHEN excluded.tg_display_name<>'' THEN excluded.tg_display_name ELSE observed_members.tg_display_name END,
                        last_seen=excluded.last_seen
                    """,
                    (int(car_id), uid, u_disp, d_clean, ts),
                )

            scope_sql = " AND car_id=?" if car_id is not None else ""
            scope_arg = (int(car_id),) if car_id is not None else ()

            # 1. Refresh username / display name for already-bound seats
            already = c.execute(
                f"SELECT car_id, seat_no, tg_username, tg_username_display, tg_display_name FROM seats WHERE status<>'owner' AND tg_user_id=?{scope_sql}",
                (uid,) + scope_arg,
            ).fetchall()
            already_cars = set()
            for r in already:
                already_cars.add(int(r["car_id"]))
                new_u = u or r["tg_username"]
                new_ud = u_disp if u else r["tg_username_display"]
                new_dn = d_clean or r["tg_display_name"]
                if (new_u, new_ud, new_dn) != (r["tg_username"], r["tg_username_display"], r["tg_display_name"]):
                    c.execute(
                        "UPDATE seats SET tg_username=?, tg_username_display=?, tg_display_name=?, updated_at=? WHERE car_id=? AND seat_no=?",
                        (new_u, new_ud, new_dn, ts, r["car_id"], r["seat_no"]),
                    )

            # 2. Auto-bind by exact @username
            if u:
                rows = c.execute(
                    f"SELECT car_id, seat_no, tg_user_id, tg_display_name FROM seats WHERE status<>'owner' AND tg_username=?{scope_sql}",
                    (u,) + scope_arg,
                ).fetchall()
                for r in rows:
                    if r["tg_user_id"] != uid:
                        c.execute(
                            "UPDATE seats SET tg_user_id=?, tg_username_display=?, tg_display_name=?, updated_at=? WHERE car_id=? AND seat_no=?",
                            (uid, u_disp, d_clean or r["tg_display_name"], ts, r["car_id"], r["seat_no"]),
                        )
                        bound.append((int(r["car_id"]), int(r["seat_no"])))
                        already_cars.add(int(r["car_id"]))

            # 3. Auto-bind username-less veteran seat by exact TG display name hint (scoped to car_id or unique across cars)
            if dn and (car_id is None or int(car_id) not in already_cars):
                if car_id is not None:
                    rows = c.execute(
                        """
                        SELECT car_id, seat_no, tg_name_hint FROM seats
                        WHERE car_id=? AND status='active' AND tg_username='' AND tg_user_id IS NULL AND tg_name_hint<>''
                        """,
                        (int(car_id),),
                    ).fetchall()
                else:
                    rows = c.execute(
                        """
                        SELECT car_id, seat_no, tg_name_hint FROM seats
                        WHERE status='active' AND tg_username='' AND tg_user_id IS NULL AND tg_name_hint<>''
                        """
                    ).fetchall()
                hits = [r for r in rows if norm_name(r["tg_name_hint"]) == dn and int(r["car_id"]) not in already_cars]
                if len(hits) == 1:
                    h = hits[0]
                    hcid = int(h["car_id"])
                    c.execute(
                        "UPDATE seats SET tg_user_id=?, tg_display_name=?, updated_at=? WHERE car_id=? AND seat_no=?",
                        (uid, d_clean, ts, hcid, int(h["seat_no"])),
                    )
                    bound.append((hcid, int(h["seat_no"])))
        return bound

    def bind_user_to_seat(self, seat_no, tg_user_id, tg_username="", tg_display_name="", car_id=1):
        """Directly bind a TG user_id to a seat within car_id (never touches owner seat)."""
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        sno = int(seat_no)
        u_norm = norm_username(tg_username)
        u_disp = (tg_username or "").strip().lstrip("@") if u_norm else ""
        d_clean = (tg_display_name or "").strip()[:80]
        with self._conn() as c:
            row = c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, sno)).fetchone()
            if not row:
                raise ValueError(f"{cid}号车 车位 {sno} 不存在")
            if row["status"] == "owner":
                raise ValueError(f"{cid}号车 车位 {sno} 为车主自用位，不可绑定")
            c.execute(
                "UPDATE seats SET tg_user_id=NULL, updated_at=? WHERE car_id=? AND tg_user_id=? AND seat_no!=? AND status<>'owner'",
                (ts, cid, int(tg_user_id), sno),
            )
            new_status = "active" if row["status"] == "vacant" else row["status"]
            new_uname = u_norm or row["tg_username"]
            new_disp = u_disp if u_norm else row["tg_username_display"]
            new_dname = d_clean or row["tg_display_name"]
            c.execute(
                """
                UPDATE seats
                SET tg_user_id=?, tg_username=?, tg_username_display=?, tg_display_name=?, status=?, updated_at=?
                WHERE car_id=? AND seat_no=?
                """,
                (int(tg_user_id), new_uname, new_disp, new_dname, new_status, ts, cid, sno),
            )
            return dict(c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, sno)).fetchone())

    def create_bind_request(
        self, req_type, seat_no, tg_user_id, tg_username, tg_display_name, proposed_profile="", source_chat_id=None, car_id=1
    ):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        with self._conn() as c:
            existing = c.execute(
                """
                SELECT id FROM bind_requests
                WHERE car_id=? AND req_type=? AND seat_no=? AND tg_user_id=? AND proposed_profile=? AND status='pending'
                ORDER BY id DESC LIMIT 1
                """,
                (cid, req_type, int(seat_no), int(tg_user_id), proposed_profile or ""),
            ).fetchone()
            if existing:
                return existing["id"], True
            cur = c.execute(
                """
                INSERT INTO bind_requests(car_id, req_type, seat_no, tg_user_id, tg_username, tg_display_name,
                                          proposed_profile, source_chat_id, status, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    cid,
                    req_type,
                    int(seat_no),
                    int(tg_user_id),
                    tg_username or "",
                    tg_display_name or "",
                    proposed_profile or "",
                    source_chat_id,
                    ts,
                ),
            )
            return cur.lastrowid, False

    def claim_bind_request(self, req_id, new_status):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            row = c.execute("SELECT * FROM bind_requests WHERE id=?", (int(req_id),)).fetchone()
            if not row:
                return None, "not_found"
            if row["status"] != "pending":
                return dict(row), row["status"]
            cur = c.execute(
                "UPDATE bind_requests SET status=?, resolved_at=? WHERE id=? AND status='pending'",
                (new_status, ts, int(req_id)),
            )
            if cur.rowcount == 0:
                return dict(row), "already_handled"
            return dict(row), "claimed"

    def set_renewal_intent(self, seat_no, intent, car_id=1):
        if intent not in ("renew", "leave", ""):
            raise ValueError("invalid intent")
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        with self._conn() as c:
            row = c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone()
            if not row:
                raise ValueError(f"{cid}号车 车位 {seat_no} 不存在")
            prev = effective_intent(dict(row))
            exp = row["expire_date"] if intent else ""
            c.execute(
                """
                UPDATE seats
                SET renewal_intent=?, intent_for_expire=?, intent_updated_at=?, updated_at=?
                WHERE car_id=? AND seat_no=?
                """,
                (intent, exp, ts if intent else "", ts, cid, int(seat_no)),
            )
            updated = dict(c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone())
            return prev, updated

    def reset_all_intents(self, car_id=1):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        with self._conn() as c:
            c.execute(
                "UPDATE seats SET renewal_intent='', intent_for_expire='', intent_updated_at='', updated_at=? WHERE car_id=?",
                (ts, cid),
            )
            c.execute("UPDATE cars SET survey_all_done_notified='' WHERE car_id=?", (cid,))

    def create_payment_proof(self, seat_no, tg_user_id, tg_username, file_id, file_unique_id, source_chat_id, source_msg_id, car_id=1):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        with self._conn() as c:
            dup = None
            if file_unique_id:
                r = c.execute(
                    "SELECT id, car_id, seat_no, status, created_at FROM payment_proofs WHERE file_unique_id=? ORDER BY id DESC LIMIT 1",
                    (file_unique_id,),
                ).fetchone()
                if r:
                    dup = dict(r)
            cur = c.execute(
                """
                INSERT INTO payment_proofs(car_id, seat_no, tg_user_id, tg_username, file_id, file_unique_id,
                                           source_chat_id, source_msg_id, status, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (cid, int(seat_no), tg_user_id, tg_username or "", file_id, file_unique_id or "", source_chat_id, source_msg_id, ts),
            )
            return cur.lastrowid, dup

    def claim_payment_proof(self, proof_id, new_status):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            row = c.execute("SELECT * FROM payment_proofs WHERE id=?", (int(proof_id),)).fetchone()
            if not row:
                return None, "not_found"
            if row["status"] != "pending":
                return dict(row), row["status"]
            cur = c.execute(
                "UPDATE payment_proofs SET status=?, resolved_at=? WHERE id=? AND status='pending'",
                (new_status, ts, int(proof_id)),
            )
            if cur.rowcount == 0:
                return dict(row), "already_handled"
            return dict(row), "claimed"

    def find_verified_alipay_order(self, trade_no, out_trade_no=""):
        tn = (trade_no or "").strip()
        otn = (out_trade_no or "").strip()
        if not tn and not otn:
            return None
        with self._conn() as c:
            if tn:
                r = c.execute("SELECT * FROM verified_alipay_orders WHERE trade_no=?", (tn,)).fetchone()
                if r:
                    return dict(r)
            if otn:
                r = c.execute("SELECT * FROM verified_alipay_orders WHERE out_trade_no<>'' AND out_trade_no=?", (otn,)).fetchone()
                if r:
                    return dict(r)
        return None

    def claim_verified_alipay_order(
        self, trade_no, out_trade_no, seat_no, quarters, amount_cny, pay_date, proof_id=None, tg_user_id=None, car_id=1
    ):
        tn = (trade_no or "").strip()
        otn = (out_trade_no or "").strip()
        if not tn:
            return False, None
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            r = c.execute("SELECT * FROM verified_alipay_orders WHERE trade_no=?", (tn,)).fetchone()
            if r:
                return False, dict(r)
            if otn:
                r2 = c.execute("SELECT * FROM verified_alipay_orders WHERE out_trade_no<>'' AND out_trade_no=?", (otn,)).fetchone()
                if r2:
                    return False, dict(r2)
            try:
                c.execute(
                    """
                    INSERT INTO verified_alipay_orders(
                        trade_no, out_trade_no, car_id, seat_no, quarters, amount_cny, pay_date, proof_id, tg_user_id, used_at
                    ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (tn, otn, int(car_id), int(seat_no), int(quarters), float(amount_cny), str(pay_date or ""), proof_id, tg_user_id, ts),
                )
            except sqlite3.IntegrityError:
                r3 = c.execute("SELECT * FROM verified_alipay_orders WHERE trade_no=?", (tn,)).fetchone()
                return False, dict(r3) if r3 else None
        return True, None

    def count_verified_alipay_orders(self, car_id=None):
        with self._conn() as c:
            if car_id is not None:
                r = c.execute("SELECT COUNT(*) AS cnt FROM verified_alipay_orders WHERE car_id=?", (int(car_id),)).fetchone()
            else:
                r = c.execute("SELECT COUNT(*) AS cnt FROM verified_alipay_orders").fetchone()
            return int(r["cnt"]) if r else 0

    # --- Disney+ passcode claim & SG login audit (v2.7/v2.8 preserved untouched) ---

    def store_disney_passcode(self, kind, code, subject="", email_date="", ttl_sec=900, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        exp_val = now_val + max(60, int(ttl_sec))
        with self._conn() as c:
            c.execute(
                "UPDATE disney_passcodes SET status='expired' WHERE status='pending' AND expires_at<=?",
                (now_val,),
            )
            cur = c.execute(
                """
                INSERT INTO disney_passcodes(kind, code, subject, email_date, received_at, expires_at, status)
                VALUES(?, ?, ?, ?, ?, ?, 'pending')
                """,
                (str(kind or "passcode"), str(code), str(subject or ""), str(email_date or ""), now_val, exp_val),
            )
            pid = cur.lastrowid
            r = c.execute("SELECT * FROM disney_passcodes WHERE id=?", (pid,)).fetchone()
            return dict(r) if r else None

    def get_active_disney_claim_lock(self, exclude_user_id=None, lock_sec=90, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        cutoff = now_val - max(10, int(lock_sec))
        with self._conn() as c:
            if exclude_user_id is not None:
                r = c.execute(
                    """
                    SELECT * FROM disney_passcodes
                    WHERE status='claimed' AND matched_login_id IS NULL
                      AND claimed_at>=? AND claimed_by_user_id IS NOT NULL AND claimed_by_user_id<>?
                    ORDER BY claimed_at DESC, id DESC LIMIT 1
                    """,
                    (cutoff, int(exclude_user_id)),
                ).fetchone()
            else:
                r = c.execute(
                    """
                    SELECT * FROM disney_passcodes
                    WHERE status='claimed' AND matched_login_id IS NULL AND claimed_at>=?
                    ORDER BY claimed_at DESC, id DESC LIMIT 1
                    """,
                    (cutoff,),
                ).fetchone()
            if not r:
                return None
            out = dict(r)
            out["remaining_sec"] = max(1, int(round(float(out["claimed_at"]) + lock_sec - now_val)))
            return out

    def claim_latest_disney_passcode(self, user_id, username="", display_name="", now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        u_clean = norm_username(username)
        d_clean = (display_name or "").strip()[:80]
        with self._conn() as c:
            c.execute(
                "UPDATE disney_passcodes SET status='expired' WHERE status='pending' AND expires_at<=?",
                (now_val,),
            )
            r = c.execute(
                """
                SELECT * FROM disney_passcodes
                WHERE status='pending' AND expires_at>?
                ORDER BY received_at DESC, id DESC LIMIT 1
                """,
                (now_val,),
            ).fetchone()
            if not r:
                return None
            pid = int(r["id"])
            c.execute(
                """
                UPDATE disney_passcodes
                SET status='claimed', claimed_by_user_id=?, claimed_by_username=?, claimed_by_name=?, claimed_at=?
                WHERE id=? AND status='pending'
                """,
                (int(user_id), u_clean, d_clean, now_val, pid),
            )
            c.execute(
                "UPDATE disney_passcodes SET status='expired' WHERE status='pending' AND id<?",
                (pid,),
            )
            r2 = c.execute("SELECT * FROM disney_passcodes WHERE id=?", (pid,)).fetchone()
            return dict(r2) if r2 else None

    def match_recent_disney_claim(self, window_sec=600, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        cutoff = now_val - max(30, int(window_sec))
        with self._conn() as c:
            r = c.execute(
                """
                SELECT * FROM disney_passcodes
                WHERE status='claimed' AND matched_login_id IS NULL AND claimed_at>=?
                ORDER BY claimed_at DESC, id DESC LIMIT 1
                """,
                (cutoff,),
            ).fetchone()
            if not r:
                r = c.execute(
                    """
                    SELECT * FROM disney_passcodes
                    WHERE status='claimed' AND claimed_at>=?
                    ORDER BY claimed_at DESC, id DESC LIMIT 1
                    """,
                    (cutoff,),
                ).fetchone()
            return dict(r) if r else None

    def record_disney_login_audit(self, device, location, country_code, login_time, is_sg, claim_row=None, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        ts_str = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        pid = int(claim_row["id"]) if claim_row and claim_row.get("id") is not None else None
        uid = int(claim_row["claimed_by_user_id"]) if claim_row and claim_row.get("claimed_by_user_id") is not None else None
        uname = (claim_row.get("claimed_by_username") or "") if claim_row else ""
        dname = (claim_row.get("claimed_by_name") or "") if claim_row else ""
        delay_sec = None
        if claim_row and claim_row.get("claimed_at") is not None:
            delay_sec = max(0, int(round(now_val - float(claim_row["claimed_at"]))))
        is_sg_int = int(is_sg)
        with self._conn() as c:
            warn_no = 0
            if is_sg_int == 0 and uid is not None:
                prev = c.execute(
                    "SELECT COUNT(*) AS cnt FROM disney_login_audit WHERE tg_user_id=? AND is_sg=0",
                    (uid,),
                ).fetchone()
                warn_no = (int(prev["cnt"]) if prev else 0) + 1
            cur = c.execute(
                """
                INSERT INTO disney_login_audit(
                    passcode_id, tg_user_id, tg_username, tg_display_name,
                    device, location, country_code, login_time,
                    is_sg, warning_no, claim_delay_sec, created_at, created_ts
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pid, uid, uname, dname,
                    str(device or ""), str(location or ""), str(country_code or "").upper(), str(login_time or ""),
                    is_sg_int, warn_no, delay_sec, ts_str, now_val,
                ),
            )
            aid = cur.lastrowid
            if pid is not None:
                if uid is not None:
                    c.execute(
                        """
                        UPDATE disney_passcodes
                        SET matched_login_id=?
                        WHERE status='claimed' AND matched_login_id IS NULL
                          AND claimed_by_user_id=? AND claimed_at>=?
                        """,
                        (aid, uid, now_val - 600),
                    )
                elif claim_row.get("matched_login_id") is None:
                    c.execute(
                        "UPDATE disney_passcodes SET matched_login_id=? WHERE id=? AND matched_login_id IS NULL",
                        (aid, pid),
                    )
            r = c.execute("SELECT * FROM disney_login_audit WHERE id=?", (aid,)).fetchone()
            return dict(r) if r else None

    def disney_audit_stats(self, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        with self._conn() as c:
            pending = c.execute(
                "SELECT COUNT(*) AS cnt FROM disney_passcodes WHERE status='pending' AND expires_at>?",
                (now_val,),
            ).fetchone()["cnt"]
            claimed = c.execute("SELECT COUNT(*) AS cnt FROM disney_passcodes WHERE status='claimed'").fetchone()["cnt"]
            total_logins = c.execute("SELECT COUNT(*) AS cnt FROM disney_login_audit").fetchone()["cnt"]
            sg_logins = c.execute("SELECT COUNT(*) AS cnt FROM disney_login_audit WHERE is_sg=1").fetchone()["cnt"]
            non_sg = c.execute("SELECT COUNT(*) AS cnt FROM disney_login_audit WHERE is_sg=0").fetchone()["cnt"]
            unattr_non_sg = c.execute(
                "SELECT COUNT(*) AS cnt FROM disney_login_audit WHERE is_sg=0 AND tg_user_id IS NULL"
            ).fetchone()["cnt"]
        return {
            "pending_codes": int(pending),
            "total_claimed": int(claimed),
            "total_logins": int(total_logins),
            "sg_logins": int(sg_logins),
            "non_sg_warnings": int(non_sg),
            "unattributed_non_sg": int(unattr_non_sg),
        }

    def recent_disney_logins(self, limit=15, violations_only=False):
        with self._conn() as c:
            if violations_only:
                rows = c.execute(
                    "SELECT * FROM disney_login_audit WHERE is_sg=0 ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM disney_login_audit ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def disney_violation_leaderboard(self, limit=10):
        with self._conn() as c:
            rows = c.execute(
                """
                SELECT tg_user_id,
                       MAX(tg_username) AS tg_username,
                       MAX(tg_display_name) AS tg_display_name,
                       COUNT(*) AS warn_cnt,
                       MAX(created_at) AS last_at
                FROM disney_login_audit
                WHERE is_sg=0 AND tg_user_id IS NOT NULL
                GROUP BY tg_user_id
                ORDER BY warn_cnt DESC, last_at DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def peek_latest_disney_passcode(self, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        with self._conn() as c:
            r = c.execute(
                """
                SELECT * FROM disney_passcodes
                WHERE status='pending' AND expires_at>?
                ORDER BY received_at DESC, id DESC LIMIT 1
                """,
                (now_val,),
            ).fetchone()
            return dict(r) if r else None

    def get_disney_user_risk_profile(self, tg_user_id, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        uid = int(tg_user_id)
        with self._conn() as c:
            claims_24h = c.execute(
                """
                SELECT COUNT(*) AS cnt FROM disney_passcodes
                WHERE status='claimed' AND claimed_by_user_id=? AND claimed_at>=?
                """,
                (uid, now_val - 86400),
            ).fetchone()["cnt"]
            sg_logins = c.execute(
                "SELECT COUNT(*) AS cnt FROM disney_login_audit WHERE tg_user_id=? AND is_sg=1",
                (uid,),
            ).fetchone()["cnt"]
            non_sg_warns = c.execute(
                "SELECT COUNT(*) AS cnt FROM disney_login_audit WHERE tg_user_id=? AND is_sg=0",
                (uid,),
            ).fetchone()["cnt"]
            last_login = c.execute(
                """
                SELECT created_ts FROM disney_login_audit
                WHERE tg_user_id=? AND created_ts>0
                ORDER BY created_ts DESC, id DESC LIMIT 1
                """,
                (uid,),
            ).fetchone()
        recent_login_sec = None
        if last_login and last_login["created_ts"]:
            diff = int(round(now_val - float(last_login["created_ts"])))
            if diff >= 0:
                recent_login_sec = diff
        return {
            "claims_24h": int(claims_24h),
            "recent_login_sec": recent_login_sec,
            "sg_logins": int(sg_logins),
            "non_sg_warns": int(non_sg_warns),
        }

    def create_disney_approval_request(
        self,
        tg_user_id,
        tg_username,
        tg_display_name,
        chat_id,
        reply_to_msg_id,
        reason,
        passcode_id=None,
        ttl_sec=600,
        now_ts=None,
    ):
        now_val = float(time.time() if now_ts is None else now_ts)
        exp_val = now_val + max(60, int(ttl_sec))
        uid = int(tg_user_id)
        u_clean = norm_username(tg_username)
        d_clean = (tg_display_name or "").strip()[:80]
        with self._conn() as c:
            c.execute(
                "UPDATE disney_approval_requests SET status='expired' WHERE status='pending' AND expires_at<=?",
                (now_val,),
            )
            existing = c.execute(
                """
                SELECT * FROM disney_approval_requests
                WHERE status='pending' AND tg_user_id=? AND created_at>=?
                ORDER BY id DESC LIMIT 1
                """,
                (uid, now_val - 60),
            ).fetchone()
            if existing:
                return dict(existing), True
            cur = c.execute(
                """
                INSERT INTO disney_approval_requests(
                    tg_user_id, tg_username, tg_display_name, chat_id,
                    reply_to_msg_id, reason, passcode_id, status, created_at, expires_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (uid, u_clean, d_clean, int(chat_id), reply_to_msg_id, str(reason or ""), passcode_id, now_val, exp_val),
            )
            rid = cur.lastrowid
            r = c.execute("SELECT * FROM disney_approval_requests WHERE id=?", (rid,)).fetchone()
            return dict(r) if r else None, False

    def get_disney_approval_request(self, req_id):
        with self._conn() as c:
            r = c.execute("SELECT * FROM disney_approval_requests WHERE id=?", (int(req_id),)).fetchone()
            return dict(r) if r else None

    def resolve_disney_approval_request(self, req_id, new_status, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        with self._conn() as c:
            c.execute(
                "UPDATE disney_approval_requests SET status='expired' WHERE status='pending' AND expires_at<=?",
                (now_val,),
            )
            r = c.execute("SELECT * FROM disney_approval_requests WHERE id=?", (int(req_id),)).fetchone()
            if not r:
                return False, None
            if r["status"] != "pending":
                return False, dict(r)
            c.execute(
                "UPDATE disney_approval_requests SET status=?, resolved_at=? WHERE id=? AND status='pending'",
                (str(new_status), now_val, int(req_id)),
            )
            r2 = c.execute("SELECT * FROM disney_approval_requests WHERE id=?", (int(req_id),)).fetchone()
            return True, dict(r2) if r2 else None

    def count_pending_disney_approvals(self, now_ts=None):
        now_val = float(time.time() if now_ts is None else now_ts)
        with self._conn() as c:
            r = c.execute(
                "SELECT COUNT(*) AS cnt FROM disney_approval_requests WHERE status='pending' AND expires_at>?",
                (now_val,),
            ).fetchone()
            return int(r["cnt"]) if r else 0

    # --- Seat Mutations (Car-Scoped) ---

    def renew_seat(self, seat_no, quarters=1, amount_cny=None, note="", car_id=1, today=None):
        if quarters < 1 or quarters > 20:
            raise ValueError("季数需在 1~20 之间")
        cid = int(car_id)
        car = self.get_car(cid)
        if not car:
            raise ValueError(f"车队 {cid} 不存在")
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        today = today or today_hkt()
        grace_days = max(1, int(car.get("grace_days") or 1))
        with self._conn() as c:
            row = c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone()
            if not row:
                raise ValueError(f"{cid}号车 车位 {seat_no} 不存在")
            if row["status"] == "owner":
                raise ValueError(f"{cid}号车 车位 {seat_no} 为车主自用位，无需续费")
            old_exp = row["expire_date"]
            if amount_cny is None:
                amount_cny = calc_renewal_amount(car, old_exp, quarters=quarters, today=today)
            base = old_exp
            try:
                exp_d = date.fromisoformat(old_exp)
                overdue = (today - exp_d).days
                # Veteran grace-period renewals keep continuous alignment from old_exp!
                if overdue > grace_days or row["status"] == "expired":
                    base = today.isoformat()
            except Exception:
                base = today.isoformat()
            new_exp = add_months(base, quarters * 3)
            c.execute(
                """
                UPDATE seats
                SET expire_date=?, status='active',
                    reminded_20d='', reminded_14d='', reminded_7d='', reminded_3d='', reminded_1d='', reminded_0d='',
                    reminded_grace_mid='', reminded_grace_last='',
                    kicked_for_expire='', renewal_intent='', intent_for_expire='', intent_updated_at='',
                    updated_at=?
                WHERE car_id=? AND seat_no=?
                """,
                (new_exp, ts, cid, int(seat_no)),
            )
            who_label = format_seat_identity_plain(dict(row)).lstrip("@")
            c.execute(
                """
                INSERT INTO renewal_log(car_id, seat_no, tg_username, quarters, amount_cny, old_expire, new_expire, note, created_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, int(seat_no), who_label, quarters, float(amount_cny), old_exp, new_exp, note, ts),
            )
            updated = dict(c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone())
        return old_exp, new_exp, float(amount_cny), updated

    def set_expire(self, seat_no, new_expire, car_id=1):
        date.fromisoformat(new_expire)
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        with self._conn() as c:
            cur = c.execute(
                """
                UPDATE seats
                SET expire_date=?, status='active',
                    reminded_20d='', reminded_14d='', reminded_7d='', reminded_3d='', reminded_1d='', reminded_0d='',
                    reminded_grace_mid='', reminded_grace_last='',
                    kicked_for_expire='', renewal_intent='', intent_for_expire='', intent_updated_at='',
                    updated_at=?
                WHERE car_id=? AND seat_no=?
                """,
                (new_expire, ts, cid, int(seat_no)),
            )
            if cur.rowcount == 0:
                raise ValueError(f"{cid}号车 车位 {seat_no} 不存在")
            return dict(c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone())

    def set_profile(self, seat_no, profile_name, pin=None, car_id=1):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        with self._conn() as c:
            if pin is not None:
                cur = c.execute(
                    "UPDATE seats SET profile_name=?, pin=?, updated_at=? WHERE car_id=? AND seat_no=?",
                    (profile_name, pin, ts, cid, int(seat_no)),
                )
            else:
                cur = c.execute(
                    "UPDATE seats SET profile_name=?, updated_at=? WHERE car_id=? AND seat_no=?",
                    (profile_name, ts, cid, int(seat_no)),
                )
            if cur.rowcount == 0:
                raise ValueError(f"{cid}号车 车位 {seat_no} 不存在")
            return dict(c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone())

    def set_seat_member(self, seat_no, tg_username, profile_name=None, pin=None, expire_date=None, car_id=1):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        cid = int(car_id)
        u_norm = norm_username(tg_username)
        u_disp = tg_username.strip().lstrip("@")
        with self._conn() as c:
            row = c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone()
            if not row:
                raise ValueError(f"{cid}号车 车位 {seat_no} 不存在")
            new_pname = profile_name if profile_name is not None else row["profile_name"]
            new_pin = pin if pin is not None else row["pin"]
            new_exp = expire_date if expire_date is not None else row["expire_date"]
            if expire_date:
                date.fromisoformat(expire_date)
            is_owner = u_norm in ("owner", "车主")
            is_vacant = u_norm in ("", "none", "空", "-")
            same_user = (not is_vacant and not is_owner and u_norm == row["tg_username"])
            new_uid = row["tg_user_id"] if same_user else None
            new_status = "owner" if is_owner else ("vacant" if is_vacant else "active")
            if is_owner and not new_exp:
                new_exp = "2099-12-31"
            if same_user:
                c.execute(
                    """
                    UPDATE seats
                    SET tg_username=?, tg_username_display=?, tg_user_id=?,
                        profile_name=?, pin=?, expire_date=?, status=?, updated_at=?
                    WHERE car_id=? AND seat_no=?
                    """,
                    (u_norm, u_disp, new_uid, new_pname, new_pin, new_exp, new_status, ts, cid, int(seat_no)),
                )
            else:
                c.execute(
                    """
                    UPDATE seats
                    SET tg_username=?, tg_username_display=?, tg_user_id=?, tg_display_name='', tg_name_hint='',
                        profile_name=?, pin=?, expire_date=?, status=?,
                        reminded_20d='', reminded_14d='', reminded_7d='', reminded_3d='', reminded_1d='', reminded_0d='',
                        reminded_grace_mid='', reminded_grace_last='',
                        kicked_for_expire='', renewal_intent='', intent_for_expire='', intent_updated_at='',
                        updated_at=?
                    WHERE car_id=? AND seat_no=?
                    """,
                    (
                        "" if (is_vacant or is_owner) else u_norm,
                        "" if (is_vacant or is_owner) else u_disp,
                        new_uid,
                        new_pname,
                        new_pin,
                        new_exp,
                        new_status,
                        ts,
                        cid,
                        int(seat_no),
                    ),
                )
            return dict(c.execute("SELECT * FROM seats WHERE car_id=? AND seat_no=?", (cid, int(seat_no))).fetchone())

    def mark_reminded(self, seat_no, col, exp_date, car_id=1):
        assert col in (
            "reminded_20d",
            "reminded_14d",
            "reminded_7d",
            "reminded_3d",
            "reminded_1d",
            "reminded_0d",
            "reminded_grace_mid",
            "reminded_grace_last",
        )
        with self._conn() as c:
            c.execute(f"UPDATE seats SET {col}=? WHERE car_id=? AND seat_no=?", (exp_date, int(car_id), int(seat_no)))

    def mark_expired_kicked(self, seat_no, exp_date, car_id=1):
        ts = now_hkt().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as c:
            c.execute(
                "UPDATE seats SET status='expired', kicked_for_expire=?, updated_at=? WHERE car_id=? AND seat_no=?",
                (exp_date, ts, int(car_id), int(seat_no)),
            )

    def recent_ledger(self, limit=15, car_id=None):
        with self._conn() as c:
            if car_id is not None:
                return [
                    dict(r)
                    for r in c.execute(
                        "SELECT * FROM renewal_log WHERE car_id=? ORDER BY id DESC LIMIT ?",
                        (int(car_id), limit),
                    )
                ]
            return [dict(r) for r in c.execute("SELECT * FROM renewal_log ORDER BY id DESC LIMIT ?", (limit,))]

    # --- Survey & Overview Formatting (Per-Car) ---

    def survey_stats(self, car_id=1):
        today = today_hkt()
        res = {"paid": [], "renew": [], "leave": [], "pending": [], "vacant": [], "owner": []}
        for s in self.list_seats(car_id):
            if s["status"] == "owner":
                res["owner"].append(s)
                continue
            if s["status"] == "vacant":
                res["vacant"].append(s)
                continue
            if s["status"] != "active":
                continue
            days = 0
            try:
                days = (date.fromisoformat(s["expire_date"]) - today).days
            except Exception:
                pass
            if days > 45:
                res["paid"].append(s)
                continue
            intent = effective_intent(s)
            if intent == "renew":
                res["renew"].append(s)
            elif intent == "leave":
                res["leave"].append(s)
            else:
                res["pending"].append(s)
        return res

    def format_survey_group_card(self, car_id=1):
        cid = int(car_id)
        car = self.get_car(cid) or {}
        seats = self.list_seats(cid)
        st = self.survey_stats(cid)
        today = today_hkt()
        car_label = html_lib.escape(car.get("group_title") or car.get("name") or f"Netflix {cid}号车")
        price_line = format_price_summary(car, seats=seats)
        grace_days = max(1, int(car.get("grace_days") or 1))
        grace_note = (
            f"｜老友宽限期 {grace_days} 天"
            if grace_days >= 5
            else (f"｜宽限期 {grace_days} 天" if grace_days >= 2 else "")
        )

        # Button display price (current cycle unit price)
        btn_price = format_price_num(
            car.get("promo_price") if car_has_promo_seats(car, seats) else (car.get("quarter_price") or 55)
        )

        lines = [
            f"📋 <b>{car_label} · 下季续费意向确认</b>",
            f"💰 费用标准：{price_line}{grace_note}",
            "<i>（先统计下季去留方便安排空位，暂无需马上转账；点下方按钮即可表态并自动绑定账号，到期前可随时改选）</i>\n",
        ]
        for s in seats:
            sno = s["seat_no"]
            pname = html_lib.escape(s["profile_name"] or f"车位{sno}")
            if s["status"] == "owner":
                lines.append(f"👑 <b>车位 {sno}</b>（{pname}）— 车主自用")
                continue
            if s["status"] == "vacant":
                lines.append(f"▫️ <b>车位 {sno}</b>（{pname}）— 空位可认领")
                continue
            if s["status"] != "active":
                lines.append(f"🔴 <b>车位 {sno}</b>（{pname}）— 已过期")
                continue
            who = format_seat_identity_html(s, clickable=True)
            days = 0
            try:
                days = (date.fromisoformat(s["expire_date"]) - today).days
            except Exception:
                pass
            if days > 45:
                lines.append(f"💚 <b>车位 {sno}</b>（{pname}）{who} — 已续费至 <code>{s['expire_date']}</code>")
            else:
                intent = effective_intent(s)
                if intent == "renew":
                    lines.append(f"✅ <b>车位 {sno}</b>（{pname}）{who} — <b>下季续费</b>")
                elif intent == "leave":
                    lines.append(f"❌ <b>车位 {sno}</b>（{pname}）{who} — <b>到期下车</b>")
                else:
                    lines.append(f"⏳ <b>车位 {sno}</b>（{pname}）{who} — 待表态（<code>{s['expire_date']}</code>到期）")

        stat_parts = [f"✅ 续费 {len(st['renew'])} 人"]
        if st["paid"]:
            stat_parts.insert(0, f"💚 已续费 {len(st['paid'])} 人")
        stat_parts.append(f"❌ 下车 {len(st['leave'])} 人")
        stat_parts.append(f"⏳ 待表态 {len(st['pending'])} 人")
        lines.append("\n📊 当前统计：" + " ｜ ".join(stat_parts))
        lines.append("💡 <i>若 Profile 名字不对或尚未绑定账号，可点下方「认领/核对车位」或发 <code>/bind 你的Netflix名字</code></i>")

        buttons = [
            [
                {"text": f"✅ 下季继续续费 ({btn_price}元/季)", "callback_data": f"intent:renew:{cid}"},
                {"text": "❌ 到期下车（不续）", "callback_data": f"intent:leave:{cid}"},
            ],
            [
                {"text": "🪪 认领 / 核对我的车位", "callback_data": f"bind:open:{cid}"},
            ],
        ]
        return "\n".join(lines), buttons

    def format_survey_owner_summary(self, car_id=1, headline=None):
        cid = int(car_id)
        car = self.get_car(cid) or {}
        st = self.survey_stats(cid)
        cname = html_lib.escape(car.get("name") or f"{cid}号车")
        hl = headline or f"📊 <b>【{cname}】下季续费意向汇总</b>"
        lines = [hl, f"📅 统计时间：{now_hkt().strftime('%Y-%m-%d %H:%M')} (HKT)\n"]

        def fmt_item(s):
            who = format_seat_identity_html(s, clickable=True)
            uid_s = "已绑ID" if s["tg_user_id"] else "未绑ID"
            return f"• 车位 {s['seat_no']}（{html_lib.escape(s['profile_name'])}）{who} [{uid_s}]｜到期 <code>{s['expire_date']}</code>"

        if st["paid"]:
            lines.append(f"💚 <b>已完成下季续费（{len(st['paid'])} 人）</b>：")
            lines.extend(fmt_item(s) for s in st["paid"])
            lines.append("")
        lines.append(f"✅ <b>确认下季续费（{len(st['renew'])} 人）</b>：")
        lines.extend([fmt_item(s) for s in st["renew"]] or ["• 暂无"])
        lines.append("")
        lines.append(f"❌ <b>确认到期下车（{len(st['leave'])} 人）</b>：")
        if st["leave"]:
            lines.extend(fmt_item(s) for s in st["leave"])
            lines.append(f"👉 <i>预计空出 {len(st['leave']) + len(st['vacant'])} 个车位，可提前招新人补位；Bot 后续将不再向上述车友催款。</i>")
        else:
            lines.append("• 暂无")
        lines.append("")
        lines.append(f"⏳ <b>尚未表态（{len(st['pending'])} 人）</b>：")
        lines.extend([fmt_item(s) for s in st["pending"]] or ["• 全部已表态 🎉"])
        if st["vacant"]:
            lines.append(f"\n▫️ 当前空置车位：{', '.join('车位' + str(s['seat_no']) for s in st['vacant'])}")
        return "\n".join(lines)

    def format_seats_overview(self, car_id=None):
        cars = [self.get_car(car_id)] if car_id is not None else self.list_cars()
        cars = [c for c in cars if c]
        today = today_hkt()
        qr_flag = "✅已就绪" if os.path.exists(QR_PATH) else "未配置"
        blocks = []
        for car in cars:
            cid = int(car["car_id"])
            seats = self.list_seats(cid)
            grace_days = max(1, int(car.get("grace_days") or 1))
            autokick = (
                f"开启（到期+{grace_days}天 12:00）" if int(car.get("auto_kick_enabled", 1)) == 1 else "关闭（仅提醒）"
            )
            price_line = format_price_summary(car, seats=seats)
            gtitle = html_lib.escape(car.get("group_title") or car.get("name") or f"{cid}号车")
            gid_s = f"<code>{car['group_chat_id']}</code>" if car.get("group_chat_id") else "未绑群"
            lines = [
                f"🚗 <b>【{cid}号车】{gtitle}</b>（{gid_s}）",
                f"💰 {price_line}｜收款码：{qr_flag}",
                f"📅 今日：{today.isoformat()} (HKT)｜自动移群：{autokick}\n",
            ]
            for s in seats:
                sno = s["seat_no"]
                pname = s["profile_name"] or f"车位{sno}"
                pin_txt = f" [PIN:{s['pin']}]" if s["pin"] else ""
                st = s["status"]
                if st == "owner":
                    lines.append(f"👑 <b>车位 {sno}</b>｜{html_lib.escape(pname)}{html_lib.escape(pin_txt)}｜车主自用")
                    continue
                if st == "vacant":
                    lines.append(f"▫️ <b>车位 {sno}</b>｜{html_lib.escape(pname)}｜空置")
                    continue
                who_html = format_seat_identity_html(s, clickable=True)
                extra_name = ""
                if s.get("tg_username") and s.get("tg_display_name"):
                    extra_name = f" ({html_lib.escape(s['tg_display_name'])})"
                uid_flag = "✅已绑ID" if s["tg_user_id"] else "⏳未绑ID"
                try:
                    days = (date.fromisoformat(s["expire_date"]) - today).days
                    if days > 0:
                        day_str = f"剩 {days} 天"
                    elif days == 0:
                        day_str = "今天到期"
                    elif -days < grace_days:
                        day_str = f"宽限中(逾期{-days}/{grace_days}天)"
                    else:
                        day_str = f"已逾期 {-days} 天"
                except Exception:
                    day_str = "?"
                icon = "🟢" if st == "active" else "🔴"
                lines.append(
                    f"{icon} <b>车位 {sno}</b>｜{html_lib.escape(pname)}{html_lib.escape(pin_txt)}\n"
                    f"   用户：{who_html}{extra_name}（{uid_flag}）｜到期：<code>{html_lib.escape(s['expire_date'])}</code>（{day_str}）"
                )
            blocks.append("\n".join(lines))
        blocks.append(
            "💡 多车操作示例：<code>/sendqr 2 group</code>、<code>/renew 2:3</code>、<code>/setexpire 2:4 2027-03-31</code>、<code>/remind</code>"
        )
        return "\n\n──────────────\n\n".join(blocks)
