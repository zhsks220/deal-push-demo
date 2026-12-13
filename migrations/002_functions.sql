-- 동네 할인 알림 데모: 핵심 로직(서버에서만 실행)

create or replace function app.has_consent(p_user uuid, p_kind text) returns boolean
language sql stable as $$
  select exists (
    select 1 from consents
    where user_id = p_user and kind = p_kind and withdrawn_at is null
  )
$$;

-- 한국 시간 21시~다음 날 8시는 야간. 광고성 푸시는 별도 야간 동의가 있어야 보냅니다.
create or replace function app.is_night(p_at timestamptz) returns boolean
language sql immutable as $$
  select extract(hour from p_at at time zone 'Asia/Seoul') >= 21
      or extract(hour from p_at at time zone 'Asia/Seoul') < 8
$$;

-- 게릴라딜 발송 대상 고르기.
-- 1) 반경: 가게와 손님 거리 <= min(딜 반경, 손님이 고른 반경), 위치가 30분 안에 갱신된 손님
-- 2) 단골: 반경과 관계없이 대상
-- 공통: 위치·광고성 푸시 동의, 야간이면 야간 동의, 알림 켜짐, 오늘 받은 알림 수 < 하루 한도
-- 같은 딜을 두 번 보내지 않습니다. 고른 결과는 push_log와 location_access_log에 남깁니다.
create or replace function app.select_push_targets(p_deal uuid, p_now timestamptz default now())
returns table (user_id uuid, reason text, token text)
language plpgsql as $$
#variable_conflict use_column
declare
  v_deal deals%rowtype;
  v_store stores%rowtype;
  v_day_start timestamptz := date_trunc('day', p_now at time zone 'Asia/Seoul') at time zone 'Asia/Seoul';
begin
  select * into v_deal from deals where id = p_deal;
  if not found or v_deal.status <> 'active' or v_deal.ends_at <= p_now or v_deal.remaining = 0 then
    return;
  end if;
  select * into v_store from stores where id = v_deal.store_id;
  if v_store.status <> 'approved' then
    return;
  end if;

  create temporary table if not exists _targets (user_id uuid primary key, reason text) on commit drop;
  truncate _targets;

  insert into _targets (user_id, reason)
  select c.user_id, 'radius'
  from customer_locations c
  join profiles p on p.id = c.user_id
  where st_dwithin(c.geog, v_store.geog, v_deal.radius_m)
    and st_distance(c.geog, v_store.geog) <= least(v_deal.radius_m, p.radius_m)
    and c.updated_at > p_now - interval '30 minutes'
  on conflict do nothing;

  insert into _targets (user_id, reason)
  select f.user_id, 'favorite' from favorites f where f.store_id = v_store.id
  on conflict (user_id) do update set reason = 'favorite';

  delete from _targets t
  using profiles p
  where p.id = t.user_id
    and (
      p.role <> 'customer'
      or not p.push_enabled
      or not app.has_consent(t.user_id, 'marketing_push')
      or (t.reason = 'radius' and not app.has_consent(t.user_id, 'location'))
      or (app.is_night(p_now) and not app.has_consent(t.user_id, 'night_push'))
      or exists (select 1 from push_log l where l.user_id = t.user_id and l.deal_id = p_deal)
      or (select count(*) from push_log l where l.user_id = t.user_id and l.sent_at >= v_day_start) >= p.daily_push_limit
    );

  insert into push_log (deal_id, user_id, reason, sent_at)
  select p_deal, t.user_id, t.reason, p_now from _targets t;

  insert into location_access_log (user_id, purpose, deal_id, accessed_at)
  select t.user_id, 'guerrilla_deal_radius_push', p_deal, p_now from _targets t where t.reason = 'radius';

  return query
  select t.user_id, t.reason, d.token
  from _targets t join devices d on d.user_id = t.user_id;
end;
$$;

-- 쿠폰 받기: 수량을 행 잠금으로 줄여 동시에 눌러도 초과 발급되지 않습니다.
create or replace function app.claim_coupon(p_deal uuid, p_user uuid, p_now timestamptz default now())
returns uuid
language plpgsql as $$
declare
  v_deal deals%rowtype;
  v_coupon uuid;
begin
  select * into v_deal from deals where id = p_deal for update;
  if not found or v_deal.status <> 'active' or v_deal.ends_at <= p_now then
    raise exception 'deal_closed';
  end if;
  if exists (select 1 from coupons where deal_id = p_deal and user_id = p_user) then
    raise exception 'already_claimed';
  end if;
  if v_deal.remaining <= 0 then
    raise exception 'sold_out';
  end if;
  update deals set remaining = remaining - 1 where id = p_deal;
  insert into coupons (deal_id, user_id, claimed_at) values (p_deal, p_user, p_now) returning id into v_coupon;
  return v_coupon;
end;
$$;

-- 손님이 매장에서 「사용」을 누름 → 확인 대기
create or replace function app.request_redeem(p_coupon uuid, p_user uuid, p_now timestamptz default now())
returns void
language plpgsql as $$
declare v_status text; v_ends timestamptz;
begin
  select c.status, d.ends_at into v_status, v_ends
  from coupons c join deals d on d.id = c.deal_id
  where c.id = p_coupon and c.user_id = p_user for update of c;
  if not found then raise exception 'not_found'; end if;
  if v_status <> 'claimed' then raise exception 'invalid_status'; end if;
  if v_ends <= p_now then raise exception 'expired'; end if;
  update coupons set status = 'pending', redeem_requested_at = p_now where id = p_coupon;
end;
$$;

-- 사장님 확인 → 사용 완료. 그 가게 사장님만 처리할 수 있고 한 번만 됩니다.
create or replace function app.confirm_redeem(p_coupon uuid, p_owner uuid, p_now timestamptz default now())
returns void
language plpgsql as $$
declare v_status text; v_owner uuid;
begin
  select c.status, s.owner_id into v_status, v_owner
  from coupons c join deals d on d.id = c.deal_id join stores s on s.id = d.store_id
  where c.id = p_coupon for update of c;
  if not found then raise exception 'not_found'; end if;
  if v_owner <> p_owner then raise exception 'not_store_owner'; end if;
  if v_status <> 'pending' then raise exception 'invalid_status'; end if;
  update coupons set status = 'redeemed', redeemed_at = p_now, redeemed_by = p_owner where id = p_coupon;
end;
$$;

-- 사장님 앱 간단 현황
create or replace view deal_stats as
select d.id as deal_id,
       (select count(*) from push_log l where l.deal_id = d.id) as pushed,
       (select count(*) from coupons c where c.deal_id = d.id) as claimed,
       (select count(*) from coupons c where c.deal_id = d.id and c.status = 'redeemed') as redeemed
from deals d;

-- 회원 탈퇴: 프로필 삭제로 동의·기기·위치·쿠폰·발송기록이 함께 지워집니다.
-- 위치정보 이용 확인자료는 법정 보관을 위해 남기고, 다른 개인정보와 연결되지 않습니다.
create or replace function app.delete_account(p_user uuid) returns void
language sql as $$
  delete from profiles where id = p_user;
$$;
