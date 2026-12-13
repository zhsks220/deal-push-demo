-- 동네 할인 알림 데모: 스키마
-- Supabase(Postgres + PostGIS)에 그대로 올릴 수 있는 표준 SQL만 씁니다.
create extension if not exists postgis;
create extension if not exists pgcrypto;

create schema if not exists app;

-- Supabase의 auth.uid()와 같은 역할. PostgREST가 넣어 주는 JWT sub 값을 읽습니다.
create or replace function app.uid() returns uuid
language sql stable as $$
  select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid
$$;

create table if not exists profiles (
  id uuid primary key default gen_random_uuid(),
  role text not null check (role in ('customer', 'owner', 'admin')),
  nickname text not null,
  push_enabled boolean not null default true,
  radius_m int not null default 500 check (radius_m in (300, 500, 1000)),
  daily_push_limit int not null default 5 check (daily_push_limit between 1 and 20),
  created_at timestamptz not null default now()
);

-- 동의는 항목별로 한 줄씩. 철회하면 withdrawn_at을 채웁니다.
create table if not exists consents (
  user_id uuid not null references profiles(id) on delete cascade,
  kind text not null check (kind in ('terms', 'privacy', 'location', 'marketing_push', 'night_push')),
  agreed_at timestamptz not null default now(),
  withdrawn_at timestamptz,
  primary key (user_id, kind)
);

create table if not exists devices (
  token text primary key,
  user_id uuid not null references profiles(id) on delete cascade,
  platform text not null check (platform in ('android', 'ios')),
  updated_at timestamptz not null default now()
);

-- 손님 위치는 최신 1건만 덮어씁니다(이력 보관 안 함).
create table if not exists customer_locations (
  user_id uuid primary key references profiles(id) on delete cascade,
  geog geography(point, 4326) not null,
  updated_at timestamptz not null default now()
);
create index if not exists customer_locations_geog_idx on customer_locations using gist (geog);

create table if not exists stores (
  id uuid primary key default gen_random_uuid(),
  owner_id uuid not null references profiles(id) on delete cascade,
  name text not null,
  category text not null,
  geog geography(point, 4326) not null,
  status text not null default 'pending' check (status in ('pending', 'approved', 'rejected', 'suspended')),
  created_at timestamptz not null default now()
);
create index if not exists stores_geog_idx on stores using gist (geog);

create table if not exists favorites (
  user_id uuid not null references profiles(id) on delete cascade,
  store_id uuid not null references stores(id) on delete cascade,
  primary key (user_id, store_id)
);

create table if not exists deals (
  id uuid primary key default gen_random_uuid(),
  store_id uuid not null references stores(id) on delete cascade,
  kind text not null check (kind in ('guerrilla', 'regular')),
  title text not null,
  list_price int not null check (list_price > 0),
  sale_price int not null check (sale_price > 0),
  quantity int not null check (quantity > 0),
  remaining int not null,
  radius_m int not null default 1000 check (radius_m in (300, 500, 1000)),
  starts_at timestamptz not null default now(),
  ends_at timestamptz not null,
  status text not null default 'active' check (status in ('active', 'ended', 'taken_down')),
  check (sale_price < list_price),
  check (remaining between 0 and quantity),
  check (ends_at > starts_at)
);

create table if not exists coupons (
  id uuid primary key default gen_random_uuid(),
  deal_id uuid not null references deals(id) on delete cascade,
  user_id uuid not null references profiles(id) on delete cascade,
  status text not null default 'claimed' check (status in ('claimed', 'pending', 'redeemed')),
  claimed_at timestamptz not null default now(),
  redeem_requested_at timestamptz,
  redeemed_at timestamptz,
  redeemed_by uuid references profiles(id),
  unique (deal_id, user_id)
);

-- 발송 기록: 하루 알림 수 제한과 사장님 현황 집계에 씁니다.
create table if not exists push_log (
  id bigint generated always as identity primary key,
  deal_id uuid not null references deals(id) on delete cascade,
  user_id uuid not null references profiles(id) on delete cascade,
  reason text not null check (reason in ('radius', 'favorite')),
  sent_at timestamptz not null default now()
);
create index if not exists push_log_user_day_idx on push_log (user_id, sent_at);

-- 위치정보법: 개인위치정보 이용·제공 사실 확인자료.
-- 좌표는 남기지 않고 누가, 언제, 어떤 목적으로 이용했는지만 남깁니다.
create table if not exists location_access_log (
  id bigint generated always as identity primary key,
  user_id uuid,           -- 탈퇴 후에도 법정 보관 기간 동안 남도록 FK 없음
  purpose text not null,
  deal_id uuid,
  accessed_at timestamptz not null default now()
);
