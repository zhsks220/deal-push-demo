-- 행 단위 보안(RLS): 앱에서 직접 읽을 때 본인 데이터만 보이게 합니다.
-- Supabase에서는 app.uid() 대신 auth.uid()를 쓰면 됩니다.
alter table coupons enable row level security;
alter table consents enable row level security;
alter table customer_locations enable row level security;

drop policy if exists coupons_own on coupons;
create policy coupons_own on coupons for select
  using (user_id = app.uid()
         or exists (select 1 from deals d join stores s on s.id = d.store_id
                    where d.id = coupons.deal_id and s.owner_id = app.uid()));

drop policy if exists consents_own on consents;
create policy consents_own on consents for all
  using (user_id = app.uid()) with check (user_id = app.uid());

drop policy if exists locations_own on customer_locations;
create policy locations_own on customer_locations for all
  using (user_id = app.uid()) with check (user_id = app.uid());

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'app_user') then
    create role app_user nologin;
  end if;
end $$;
grant usage on schema public, app to app_user;
grant select on coupons, consents, customer_locations, deals, stores to app_user;  -- 딜·가게는 공개 목록
grant insert, update, delete on consents, customer_locations to app_user;
