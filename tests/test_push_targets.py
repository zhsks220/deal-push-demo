from datetime import timedelta

import psycopg
import pytest

from app.push import FakeSender
from app.service import send_guerrilla_deal
from tests.conftest import DAY, NIGHT


def targets(conn, deal, now=DAY):
    with conn.transaction():
        return {r[0]: r[1] for r in conn.execute(
            "select user_id, reason from app.select_push_targets(%s, %s)", (deal, now)).fetchall()}


def test_radius_uses_smaller_of_deal_and_customer_radius(conn, f):
    sid, _ = f.store()
    near = f.user(radius_m=500); f.locate(near, 250)
    mid = f.user(radius_m=300); f.locate(mid, 400)      # 손님 반경 300m 밖
    far = f.user(radius_m=1000); f.locate(far, 1500)    # 딜 반경 1km 밖
    deal = f.deal(sid, radius_m=1000)
    assert targets(conn, deal) == {near: "radius"}


def test_stale_location_is_not_used(conn, f):
    sid, _ = f.store()
    u = f.user(); f.locate(u, 100, at=DAY - timedelta(minutes=45))
    assert targets(conn, f.deal(sid)) == {}


def test_favorite_store_ignores_distance(conn, f):
    sid, _ = f.store()
    fan = f.user(); f.locate(fan, 5000)
    conn.execute("insert into favorites values (%s,%s)", (fan, sid))
    assert targets(conn, f.deal(sid)) == {fan: "favorite"}


def test_marketing_consent_required_and_withdrawal_respected(conn, f):
    sid, _ = f.store()
    no_mkt = f.user(consents=("terms", "privacy", "location")); f.locate(no_mkt, 100)
    withdrawn = f.user(); f.locate(withdrawn, 100)
    conn.execute("update consents set withdrawn_at = now() where user_id = %s and kind = 'marketing_push'", (withdrawn,))
    assert targets(conn, f.deal(sid)) == {}


def test_night_push_needs_separate_consent(conn, f):
    sid, _ = f.store()
    day_only = f.user(); f.locate(day_only, 100, at=NIGHT)
    night_ok = f.user(consents=("terms", "privacy", "location", "marketing_push", "night_push")); f.locate(night_ok, 100, at=NIGHT)
    deal = f.deal(sid, start=NIGHT)
    assert targets(conn, deal, now=NIGHT) == {night_ok: "radius"}


def test_daily_limit_and_no_duplicate_push(conn, f):
    sid, _ = f.store()
    u = f.user(daily_limit=2); f.locate(u, 100)
    d1, d2, d3 = f.deal(sid), f.deal(sid), f.deal(sid)
    assert u in targets(conn, d1)
    assert targets(conn, d1) == {}          # 같은 딜 재발송 없음
    assert u in targets(conn, d2)
    assert targets(conn, d3) == {}          # 하루 2건 한도


def test_push_off_unapproved_store_and_sold_out(conn, f):
    sid, _ = f.store()
    off = f.user(push_enabled=False); f.locate(off, 100)
    assert targets(conn, f.deal(sid)) == {}
    pending_sid, _ = f.store(status="pending")
    on = f.user(); f.locate(on, 100)
    assert targets(conn, f.deal(pending_sid)) == {}
    sold = f.deal(sid, quantity=1)
    conn.execute("update deals set remaining = 0 where id = %s", (sold,))
    assert targets(conn, sold) == {}


def test_location_access_is_logged_without_coordinates(conn, f):
    sid, _ = f.store()
    u = f.user(); f.locate(u, 100)
    deal = f.deal(sid)
    targets(conn, deal)
    rows = conn.execute("select user_id, purpose, deal_id from location_access_log").fetchall()
    assert rows == [(u, "guerrilla_deal_radius_push", deal)]
    cols = {r[0] for r in conn.execute(
        "select column_name from information_schema.columns where table_name = 'location_access_log'")}
    assert not cols & {"geog", "lat", "lng"}


def test_send_flow_removes_invalid_tokens(conn, f):
    sid, _ = f.store()
    good = f.user(); f.locate(good, 100)
    bad = f.user(); f.locate(bad, 200)
    sender = FakeSender(invalid_tokens={f"tok-{bad}"})
    result = send_guerrilla_deal(conn, sender, f.deal(sid), now=DAY)
    assert (result["targets"], result["sent"], result["failed"]) == (2, 1, 1)
    assert conn.execute("select count(*) from devices where user_id = %s", (bad,)).fetchone()[0] == 0
