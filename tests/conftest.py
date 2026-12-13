import math
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.db import connect, migrate

KST = timezone(timedelta(hours=9))
DAY = datetime(2026, 12, 14, 14, 0, tzinfo=KST)    # 오후 2시
NIGHT = datetime(2026, 12, 14, 22, 0, tzinfo=KST)  # 오후 10시
STORE_LAT, STORE_LNG = 35.1856, 129.0815          # 가상의 대학가 좌표


def offset(meters_north: float, meters_east: float = 0.0):
    lat = STORE_LAT + meters_north / 111_320
    lng = STORE_LNG + meters_east / (111_320 * math.cos(math.radians(STORE_LAT)))
    return lat, lng


@pytest.fixture(scope="session")
def conn():
    c = connect()
    c.execute("drop schema if exists public cascade; create schema public; drop schema if exists app cascade;")
    migrate(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def clean(conn):
    conn.execute("truncate profiles, location_access_log restart identity cascade")
    yield


class Factory:
    def __init__(self, conn):
        self.c = conn

    def user(self, role="customer", radius_m=500, consents=("terms", "privacy", "location", "marketing_push"),
             push_enabled=True, daily_limit=5, token=True):
        uid = self.c.execute(
            "insert into profiles (role, nickname, radius_m, push_enabled, daily_push_limit) values (%s,%s,%s,%s,%s) returning id",
            (role, f"{role}-{uuid.uuid4().hex[:6]}", radius_m, push_enabled, daily_limit)).fetchone()[0]
        for k in consents:
            self.c.execute("insert into consents (user_id, kind) values (%s,%s)", (uid, k))
        if token:
            self.c.execute("insert into devices (token, user_id, platform) values (%s,%s,'android')", (f"tok-{uid}", uid))
        return uid

    def locate(self, uid, meters_north, at=DAY, meters_east=0.0):
        lat, lng = offset(meters_north, meters_east)
        self.c.execute(
            "insert into customer_locations (user_id, geog, updated_at) values (%s, st_point(%s,%s)::geography, %s) "
            "on conflict (user_id) do update set geog = excluded.geog, updated_at = excluded.updated_at",
            (uid, lng, lat, at))

    def store(self, owner=None, status="approved"):
        owner = owner or self.user(role="owner", consents=("terms", "privacy"), token=False)
        sid = self.c.execute(
            "insert into stores (owner_id, name, category, geog, status) values (%s,'테스트 분식','분식', st_point(%s,%s)::geography, %s) returning id",
            (owner, STORE_LNG, STORE_LAT, status)).fetchone()[0]
        return sid, owner

    def deal(self, store_id, radius_m=1000, quantity=10, start=DAY, minutes=60):
        return self.c.execute(
            "insert into deals (store_id, kind, title, list_price, sale_price, quantity, remaining, radius_m, starts_at, ends_at) "
            "values (%s,'guerrilla','떡볶이 1인분',5000,3000,%s,%s,%s,%s,%s) returning id",
            (store_id, quantity, quantity, radius_m, start - timedelta(minutes=1), start + timedelta(minutes=minutes))).fetchone()[0]


@pytest.fixture
def f(conn):
    return Factory(conn)
