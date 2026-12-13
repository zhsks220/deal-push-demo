"""부하 측정: 가맹점 100곳, 손님 1만 명 기준으로 게릴라딜 1건 발송 시간.

FCM 호출은 FakeSender로 대신하고, 1건당 응답 시간을 --latency 초로 가정합니다.
실제 FCM 응답 시간과 할당량은 운영 환경에서 다시 재야 합니다.
"""
import argparse
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.db import connect, migrate  # noqa: E402
from app.push import FakeSender  # noqa: E402
from app.service import send_guerrilla_deal  # noqa: E402

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 14, 14, 0, tzinfo=KST)
LAT, LNG = 35.1856, 129.0815


def seed(conn, customers: int, stores: int, spread_m: float):
    conn.execute("drop schema if exists public cascade; create schema public; drop schema if exists app cascade;")
    migrate(conn)
    rnd = random.Random(42)
    conn.execute("""
      insert into profiles (role, nickname, radius_m)
      select 'customer', 'c' || g, (array[300,500,1000])[1 + (g %% 3)] from generate_series(1, %s) g
    """, (customers,))
    conn.execute("""
      insert into consents (user_id, kind)
      select id, k from profiles, unnest(array['terms','privacy','location','marketing_push']) k
    """)
    conn.execute("insert into devices (token, user_id, platform) select 'tok-' || id, id, 'android' from profiles")
    # 손님: 캠퍼스 중심에서 가로·세로 ±spread_m 안에 무작위 배치
    ids = [r[0] for r in conn.execute("select id from profiles")]
    with conn.cursor().copy("copy customer_locations (user_id, geog, updated_at) from stdin") as cp:
        for uid in ids:
            dlat = rnd.uniform(-spread_m, spread_m) / 111_320
            dlng = rnd.uniform(-spread_m, spread_m) / 91_000
            cp.write_row((uid, f"SRID=4326;POINT({LNG + dlng} {LAT + dlat})", NOW))
    conn.execute("insert into profiles (role, nickname) select 'owner', 'o' || g from generate_series(1, %s) g", (stores,))
    conn.execute(f"""
      insert into stores (owner_id, name, category, geog, status)
      select id, '가게 ' || nickname, '음식', st_point({LNG} + (random() - 0.5) * 0.02, {LAT} + (random() - 0.5) * 0.02)::geography, 'approved'
      from profiles where role = 'owner'
    """)
    conn.execute("analyze")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--customers", type=int, default=10_000)
    ap.add_argument("--stores", type=int, default=100)
    ap.add_argument("--latency", type=float, default=0.05)
    ap.add_argument("--concurrency", type=int, default=200)
    ap.add_argument("--spread", type=float, default=2000, help="손님 분포 범위(m). 500이면 거의 전원이 반경 안")
    a = ap.parse_args()
    conn = connect()
    seed(conn, a.customers, a.stores, a.spread)
    store = conn.execute("select id from stores order by st_distance(geog, st_point(%s,%s)::geography) limit 1", (LNG, LAT)).fetchone()[0]
    deal = conn.execute("""
      insert into deals (store_id, kind, title, list_price, sale_price, quantity, remaining, radius_m, starts_at, ends_at)
      values (%s, 'guerrilla', '점심 세트', 9000, 6000, 50, 50, 1000, %s, %s) returning id
    """, (store, NOW - timedelta(minutes=1), NOW + timedelta(hours=1))).fetchone()[0]
    r = send_guerrilla_deal(conn, FakeSender(latency_s=a.latency), deal, now=NOW, concurrency=a.concurrency)
    total = r["select_s"] + r["send_s"]
    print(f"손님 {a.customers:,}명(±{a.spread:.0f}m 분포) · 가맹점 {a.stores}곳 · 반경 1km 딜 1건")
    print(f"발송 대상 {r['targets']:,}명 선정: {r['select_s']*1000:.0f}ms")
    print(f"발송 {r['sent']:,}건 (가정: 1건 {a.latency*1000:.0f}ms, 동시 {a.concurrency}): {r['send_s']:.2f}s")
    print(f"합계 {total:.2f}s (요건 60s)")


if __name__ == "__main__":
    main()
