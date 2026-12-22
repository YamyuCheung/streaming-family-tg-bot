#!/usr/bin/env python3
"""Offline isolated test suite for Netflix & Disney+ Carpool Bot (v3.2)."""
import os
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HKT = timezone(timedelta(hours=8))

tmp_dir = tempfile.mkdtemp(prefix="carpool_bot_test_")
os.environ["BOT_DATA_DIR"] = tmp_dir
os.environ["BOT_STATE_PATH"] = os.path.join(tmp_dir, "state.json")

sys.path.insert(0, ROOT)
import carpool  # noqa: E402
import bot  # noqa: E402

bot.STATE_PATH = os.path.join(tmp_dir, "state.json")
bot.BOT_USERNAME = "demo_carpool_bot"
bot.OWNER_USERNAME = "demo_owner"

sent_msgs = []
pinned_msgs = []
unpinned_msgs = []
kicked_users = []
edited_msgs = []
cb_answers = []


def fake_send_tg(token, chat_id, text, buttons=None, reply_to=None):
    mid = 1000 + len(sent_msgs)
    sent_msgs.append({"chat_id": chat_id, "text": text, "buttons": buttons, "reply_to": reply_to, "mid": mid, "type": "text"})
    return {"ok": True, "result": {"message_id": mid}}


def fake_send_photo(token, chat_id, file_path, caption="", buttons=None):
    mid = 2000 + len(sent_msgs)
    sent_msgs.append({"chat_id": chat_id, "text": caption, "buttons": buttons, "mid": mid, "type": "photo"})
    return {"ok": True, "result": {"message_id": mid}}


def fake_pin(token, chat_id, msg_id, disable_notification=True):
    pinned_msgs.append((chat_id, msg_id))
    return True, "ok"


def fake_unpin(token, chat_id, msg_id):
    unpinned_msgs.append((chat_id, msg_id))
    return True, "ok"


def fake_kick(token, group_id, user_id):
    kicked_users.append((group_id, user_id))
    return True, "ok"


def fake_edit(token, chat_id, msg_id, text, buttons=None):
    edited_msgs.append((chat_id, msg_id, text, buttons))
    return {"ok": True}


def fake_answer_cb(token, cb_id, text="", show_alert=False):
    cb_answers.append((cb_id, text, show_alert))


bot.send_tg = fake_send_tg
bot.send_tg_photo_local = fake_send_photo
bot.pin_tg_message = fake_pin
bot.unpin_tg_message = fake_unpin
bot.kick_from_group = fake_kick
bot.edit_tg_text = fake_edit
bot.answer_cb = fake_answer_cb

cfg = {
    "TG_BOT_TOKEN": "TEST_TOKEN",
    "TG_OWNER_CHAT_ID": "1000001",
    "TG_DISNEY_GROUP_CHAT_ID": "-1009990003",
    "DISNEY_ALLOWED_COUNTRY": "SG",
    "ALIPAY_VERIFY_URL": "https://verify.example.invalid/query",
    "ALIPAY_VERIFY_TOKEN": "dummy_test_token",
    "ALIPAY_MAX_AGE_DAYS": "14",
}


def reset_mocks():
    sent_msgs.clear()
    pinned_msgs.clear()
    unpinned_msgs.clear()
    kicked_users.clear()
    edited_msgs.clear()
    cb_answers.clear()


try:
    # =====================================================================
    # TEST 1: Fresh DB Initialization (default + cars_init) & Idempotency
    # =====================================================================
    db_default_path = os.path.join(tmp_dir, "default.db")
    db_def = carpool.CarpoolDB(
        path=db_default_path,
        default_email="car1@example.com",
        default_group_chat_id=-1009990001,
        default_price=55.0,
        default_grace_days=3,
    )
    assert len(db_def.list_cars()) == 1
    assert len(db_def.list_seats(1)) == 5
    assert all(s["status"] == "vacant" for s in db_def.list_seats(1))
    c_new = db_def.create_car(2, "2号车 · 朋友车", quarter_price=45.0, grace_days=5, seat_count=5)
    assert c_new["car_id"] == 2 and len(db_def.list_seats(2)) == 5
    # Owner seat via set_seat_member("owner")
    own_s = db_def.set_seat_member(1, "owner", profile_name="Owner", car_id=2)
    assert own_s["status"] == "owner" and own_s["expire_date"] == "2099-12-31"
    print("[PASS] 1. Fresh DB init, create_car() & owner seat assignment")

    # =====================================================================
    # TEST 2: cars_init Multi-Car Seeding, Tiered Pricing & Grace Alignment
    # =====================================================================
    db_path = os.path.join(tmp_dir, "carpool.db")
    cars_seed = [
        {
            "car_id": 1,
            "name": "1号车 · 标准车",
            "group_title": "Netflix 1群",
            "group_chat_id": -1009990001,
            "netflix_email": "car1@example.com",
            "quarter_price": 55,
            "grace_days": 1,
            "seats": [
                {"seat_no": 1, "profile_name": "Alice", "tg_username": "alice_u", "tg_user_id": 200001, "expire_date": "2026-12-31", "status": "active"},
                {"seat_no": 2, "profile_name": "Bob", "tg_username": "bob_u", "tg_user_id": 200002, "expire_date": "2026-12-31", "status": "active"},
                {"seat_no": 3, "profile_name": "Carol", "tg_username": "carol_u", "tg_user_id": 200003, "expire_date": "2027-03-31", "status": "active"},
            ],
        },
        {
            "car_id": 2,
            "name": "2号车 · 老友车",
            "group_title": "Netflix 2群",
            "group_chat_id": -1009990002,
            "netflix_email": "car2@example.com",
            "quarter_price": 42,
            "promo_price": 39,
            "promo_cutoff_expire": "2026-12-31",
            "grace_days": 7,
            "seats": [
                {"seat_no": 1, "profile_name": "Host", "tg_user_id": 1000001, "expire_date": "2099-12-31", "status": "owner"},
                {"seat_no": 2, "profile_name": "Dave", "tg_name_hint": "Dave Display", "expire_date": "2026-12-31", "status": "active"},
                {"seat_no": 3, "profile_name": "Eve", "tg_username": "eve_u", "expire_date": "2026-12-31", "status": "active"},
                {"seat_no": 4, "profile_name": "Frank", "tg_username": "frank_u", "expire_date": "2026-12-31", "status": "active"},
            ],
        },
    ]
    db = carpool.CarpoolDB(path=db_path, cars_init=cars_seed)
    assert len(db.list_cars()) == 2
    # Idempotency check on reopen
    db_reopen = carpool.CarpoolDB(path=db_path, cars_init=cars_seed)
    assert len(db_reopen.list_cars()) == 2 and len(db_reopen.list_seats(2)) == 4

    c1, c2 = db.get_car(1), db.get_car(2)
    assert carpool.calc_renewal_amount(c1, "2026-12-31", 1, today=date(2026, 12, 21)) == 55.0
    assert carpool.calc_renewal_amount(c2, "2026-12-31", 1, today=date(2026, 12, 21)) == 39.0
    assert carpool.calc_renewal_amount(c2, "2026-12-31", 2, today=date(2026, 12, 21)) == 81.0
    assert carpool.calc_renewal_amount(c2, "2027-03-31", 1, today=date(2027, 3, 20)) == 42.0
    # Grace-period continuous alignment
    old_e, new_e, paid, _ = db.renew_seat(3, quarters=1, car_id=2, today=date(2027, 1, 4))
    assert old_e == "2026-12-31" and new_e == "2027-03-31" and paid == 39.0
    old_e2, new_e2, paid2, _ = db.renew_seat(3, quarters=1, car_id=2, today=date(2027, 3, 25))
    assert old_e2 == "2027-03-31" and new_e2 == "2027-06-30" and paid2 == 42.0
    db.set_expire(3, "2026-12-31", car_id=2)
    print("[PASS] 2. Multi-car JSON init, tiered pricing (39->42) & grace alignment")

    # =====================================================================
    # TEST 3: Alipay Auto-Verify Gates + Cross-Car Replay + Disabled Fallback
    # =====================================================================
    bot.ocr_extract_alipay_candidates = lambda b: (["2026122122001400001122334455"], [], False)

    def make_verify(amt, pay_date="2026-12-21 09:00:00", tn="2026122122001400001122334455"):
        def _v(cfg_, trade_no="", out_trade_no=""):
            return True, {
                "ok": True,
                "found": True,
                "paid": True,
                "trade_no": tn,
                "out_trade_no": "O1",
                "trade_status": "TRADE_SUCCESS",
                "total_amount": f"{amt:.2f}",
                "send_pay_date": pay_date,
            }, ""
        return _v

    seat_c2 = db.find_seat(2, car_id=2)
    now_dec21 = datetime(2026, 12, 21, 10, 0, tzinfo=HKT)
    # Disabled when ALIPAY_VERIFY_URL is blank -> manual fallback
    r_off = bot.evaluate_alipay_auto_verify({"ALIPAY_VERIFY_URL": "", "ALIPAY_VERIFY_TOKEN": ""}, db, seat_c2, b"img", now=now_dec21)
    assert r_off["action"] == "manual" and r_off["reason"] == "disabled"

    bot.verify_alipay_via_panel = make_verify(39.0)
    r1 = bot.evaluate_alipay_auto_verify(cfg, db, seat_c2, b"img", now=now_dec21)
    assert r1["action"] == "auto_approve" and r1["quarters"] == 1 and r1["amount"] == 39.0

    bot.verify_alipay_via_panel = make_verify(81.0)
    r2 = bot.evaluate_alipay_auto_verify(cfg, db, seat_c2, b"img", now=now_dec21)
    assert r2["action"] == "auto_approve" and r2["quarters"] == 2 and r2["amount"] == 81.0

    ok_claim, _ = db.claim_verified_alipay_order("2026122122001400001122334455", "O1", 2, 1, 39.0, "2026-12-21 09:00:00", car_id=2)
    assert ok_claim is True
    bot.verify_alipay_via_panel = make_verify(55.0)
    r_rep = bot.evaluate_alipay_auto_verify(cfg, db, db.find_seat(1, car_id=1), b"img", now=now_dec21)
    assert r_rep["action"] == "manual" and r_rep["reason"] == "replay"
    print("[PASS] 3. Alipay auto-verify gates, disabled manual fallback & replay block")

    # =====================================================================
    # TEST 4: No-Username Member Recognition & Owner Seat Picker Protection
    # =====================================================================
    assert db.touch_tg_user(300002, "", tg_display_name="dave display", car_id=2) == [(2, 2)]
    assert db.touch_tg_user(300003, "eve_u", tg_display_name="Eve", car_id=2) == [(2, 3)]
    assert db.touch_tg_user(300004, "frank_u", tg_display_name="Frank", car_id=2) == [(2, 4)]
    mention_html = carpool.format_seat_identity_html(db.find_seat(2, car_id=2))
    assert 'tg://user?id=300002' in mention_html and "@Dave" not in mention_html
    picker = bot.build_seat_picker_buttons(db, 2, 999999, "stranger", "Stranger")
    assert len(picker) == 3 and all(":1" not in row[0]["callback_data"] for row in picker)
    print("[PASS] 4. No-username auto-recognition & owner seat protection")

    # =====================================================================
    # TEST 5: Multi-Car Scheduler & Grace Period Isolation
    # =====================================================================
    state = bot.load_state()
    reset_mocks()
    bot.run_carpool_schedule_tick(cfg, state, db, now_override=datetime(2026, 12, 21, 10, 30, tzinfo=HKT))
    assert len(sent_msgs) == 0 and len(kicked_users) == 0

    db.set_renewal_intent(4, "leave", car_id=2)
    reset_mocks()
    bot.run_carpool_schedule_tick(cfg, state, db, now_override=datetime(2027, 1, 1, 12, 30, tzinfo=HKT))
    assert sorted(u for (g, u) in kicked_users if g == -1009990001) == [200001, 200002]
    assert [u for (g, u) in kicked_users if g == -1009990002] == [300004]
    assert db.find_seat(1, car_id=2)["status"] == "owner"

    reset_mocks()
    bot.run_carpool_schedule_tick(cfg, state, db, now_override=datetime(2027, 1, 7, 12, 30, tzinfo=HKT))
    assert sorted(u for (g, u) in kicked_users if g == -1009990002) == [300002, 300003]
    print("[PASS] 5. Multi-car scheduler, grace periods & owner immunity")

    # =====================================================================
    # TEST 6: Netflix Dual-Car Email Isolation + Dynamic Bot/Owner Mentions
    # =====================================================================
    reset_mocks()
    bot.format_and_dispatch(cfg, state, db, "login_code", {"code": "1234", "url": None}, "登入碼", "1234", "", "now", car_id=1)
    bot.format_and_dispatch(cfg, state, db, "login_code", {"code": "5678", "url": None}, "登入碼", "5678", "", "now", car_id=2)
    bot.format_and_dispatch(cfg, state, db, "security_alert", {"code": None, "url": None}, "Password changed", "", "", "now", car_id=2)
    assert sent_msgs[0]["chat_id"] == -1009990001 and "1234" in sent_msgs[0]["text"]
    assert sent_msgs[1]["chat_id"] == -1009990002 and "5678" in sent_msgs[1]["text"]
    assert sent_msgs[2]["chat_id"] == 1000001 and "2号车" in sent_msgs[2]["text"]
    cap = bot.build_qr_caption(db, c1, [db.find_seat(3, car_id=1)], "测试")
    assert "@demo_carpool_bot" in cap
    print("[PASS] 6. Dual-car Netflix email isolation & dynamic bot mentions")

    # =====================================================================
    # TEST 7: Disney+ Hard-Block, /code Claim, Risk Gate & Region Enforcement
    # =====================================================================
    k_block, _ = bot.classify_disney_email(
        "verify@my.disney.com",
        "Your one-time passcode for MyDisney",
        "Your one-time passcode for MyDisney is 123456",
        "",
    )
    assert k_block == "mydisney_otp_blocked"

    k_ok, info_ok = bot.classify_disney_email(
        "disneyplus@trx.mail2.disneyplus.com",
        "Your one-time passcode for Disney+",
        "Enter this passcode:\n654321\nValid for 15 minutes.",
        "",
    )
    assert k_ok == "passcode" and info_ok["code"] == "654321"

    # Store OTP (never auto-broadcast!) -> user claims via /code -> non-SG login triggers public warning + owner CC
    reset_mocks()
    t0 = 1766300000.0
    bot.format_and_dispatch_disney(cfg, state, db, "passcode", {"code": "654321"}, "Your one-time passcode for Disney+", "now", now_ts=t0)
    assert len(sent_msgs) == 0  # Strictly buffered, not broadcast!

    act = bot.handle_disney_code_command(cfg, state, db, -1009990003, "supergroup", 400001, "disney_u1", "User One", 99, now_ts=t0 + 5)
    assert act == "claimed" and any("654321" in m["text"] and m["chat_id"] == -1009990003 for m in sent_msgs)

    reset_mocks()
    bot.format_and_dispatch_disney(
        cfg,
        state,
        db,
        "new_login",
        {"device": "iPhone", "location": "Tokyo, JP", "country_code": "JP", "login_time": "10:05"},
        "We noticed a new login to Disney+",
        "now",
        now_ts=t0 + 30,
    )
    assert any(m["chat_id"] == -1009990003 and "非🇸🇬 新加坡节点登录警告" in m["text"] for m in sent_msgs)
    assert any(m["chat_id"] == 1000001 and "抄送管理员" in m["text"] for m in sent_msgs)

    # Custom region check (HK / ANY)
    assert bot.classify_disney_is_sg("Hong Kong, HK", "HK", allowed_cc="HK", allowed_label="🇭🇰 香港") == 1
    assert bot.classify_disney_is_sg("Tokyo, JP", "JP", allowed_cc="ANY", allowed_label="任意节点") == 1
    print("[PASS] 7. Disney+ hard-block, /code claim, attribution & configurable region check")

    # =====================================================================
    # TEST 8: Docker / Env-Var Fallback Loading (no env file required)
    # =====================================================================
    os.environ["TG_BOT_TOKEN"] = "ENV_ONLY_TOKEN"
    cfg_env_only = bot.load_env(path=os.path.join(tmp_dir, "nonexistent.env"))
    assert cfg_env_only.get("TG_BOT_TOKEN") == "ENV_ONLY_TOKEN"
    tmp_env_file = os.path.join(tmp_dir, "override.env")
    with open(tmp_env_file, "w", encoding="utf-8") as ef:
        ef.write('TG_BOT_TOKEN="FILE_OVERRIDES_ENV"\nDEFAULT_GRACE_DAYS=5\n')
    cfg_env_override = bot.load_env(path=tmp_env_file)
    assert cfg_env_override.get("TG_BOT_TOKEN") == "FILE_OVERRIDES_ENV"
    assert cfg_env_override.get("DEFAULT_GRACE_DAYS") == "5"
    os.environ.pop("TG_BOT_TOKEN", None)
    print("[PASS] 8. Docker env-var fallback & env file override loading")

    print("\nALL 8 TEST SUITES PASSED 100%!")
finally:
    shutil.rmtree(tmp_dir, ignore_errors=True)
