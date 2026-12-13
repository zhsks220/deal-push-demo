import threading

import psycopg
import pytest

from app.db import connect
from tests.conftest import DAY


def claim(conn, deal, user, now=DAY):
    return conn.execute("select app.claim_coupon(%s,%s,%s)", (deal, user, now)).fetchone()[0]


def test_claim_once_per_user_and_quantity(conn, f):
    sid, _ = f.store()
    a, b = f.user(), f.user()
    deal = f.deal(sid, quantity=1)
    claim(conn, deal, a)
    with pytest.raises(psycopg.errors.RaiseException, match="already_claimed"):
        claim(conn, deal, a)
    with pytest.raises(psycopg.errors.RaiseException, match="sold_out"):
        claim(conn, deal, b)


def test_concurrent_claims_never_exceed_quantity(conn, f):
    sid, _ = f.store()
    deal = f.deal(sid, quantity=5)
    users = [f.user(token=False) for _ in range(30)]
    ok, errors = [], []

    def worker(u):
        c = connect()
        try:
            c.execute("select app.claim_coupon(%s,%s,%s)", (deal, u, DAY))
            ok.append(u)
        except psycopg.errors.RaiseException as e:
            errors.append(str(e))
        finally:
            c.close()

    threads = [threading.Thread(target=worker, args=(u,)) for u in users]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(ok) == 5
    assert conn.execute("select remaining from deals where id = %s", (deal,)).fetchone()[0] == 0
    assert conn.execute("select count(*) from coupons where deal_id = %s", (deal,)).fetchone()[0] == 5


def test_redeem_needs_owner_confirmation_and_happens_once(conn, f):
    sid, owner = f.store()
    other_sid, other_owner = f.store()
    u = f.user()
    coupon = claim(conn, f.deal(sid), u)
    conn.execute("select app.request_redeem(%s,%s,%s)", (coupon, u, DAY))
    with pytest.raises(psycopg.errors.RaiseException, match="not_store_owner"):
        conn.execute("select app.confirm_redeem(%s,%s,%s)", (coupon, other_owner, DAY))
    conn.execute("select app.confirm_redeem(%s,%s,%s)", (coupon, owner, DAY))
    with pytest.raises(psycopg.errors.RaiseException, match="invalid_status"):
        conn.execute("select app.confirm_redeem(%s,%s,%s)", (coupon, owner, DAY))
    stats = conn.execute("select claimed, redeemed from deal_stats where deal_id = (select deal_id from coupons where id = %s)", (coupon,)).fetchone()
    assert stats == (1, 1)


def test_rls_customer_sees_only_own_coupons(conn, f):
    sid, owner = f.store()
    a, b = f.user(), f.user()
    deal = f.deal(sid)
    claim(conn, deal, a); claim(conn, deal, b)
    with conn.transaction():
        conn.execute("set local role app_user")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (str(a),))
        seen = {r[0] for r in conn.execute("select user_id from coupons")}
        assert seen == {a}
    with conn.transaction():
        conn.execute("set local role app_user")
        conn.execute("select set_config('request.jwt.claim.sub', %s, true)", (str(owner),))
        assert conn.execute("select count(*) from coupons").fetchone()[0] == 2  # 자기 가게 쿠폰


def test_delete_account_removes_personal_data_keeps_access_log(conn, f):
    sid, _ = f.store()
    u = f.user(); f.locate(u, 100)
    deal = f.deal(sid)
    with conn.transaction():
        conn.execute("select * from app.select_push_targets(%s,%s)", (deal, DAY)).fetchall()
    claim(conn, deal, u)
    conn.execute("select app.delete_account(%s)", (u,))
    for table in ("consents", "devices", "customer_locations", "coupons", "push_log"):
        assert conn.execute(f"select count(*) from {table} where user_id = %s", (u,)).fetchone()[0] == 0, table
    assert conn.execute("select count(*) from location_access_log where user_id = %s", (u,)).fetchone()[0] == 1
