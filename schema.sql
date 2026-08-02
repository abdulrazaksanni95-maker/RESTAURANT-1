-- ============================================================
-- Run this in your Supabase project's SQL Editor.
-- Dashboard -> SQL Editor -> New query -> paste all of this -> Run.
--
-- This is the FULL, up-to-date schema for the restaurant app —
-- it includes everything from the original setup PLUS every
-- column added since (theme picker, customer phone number,
-- daily/weekly dashboard reset, bank transfer details, contact
-- phone, order tracking codes, staff messages to customers).
--
-- Safe to run on a brand-new Supabase project, and SAFE TO RE-RUN
-- on your existing one — every statement uses IF NOT EXISTS / OR
-- REPLACE / DROP-then-CREATE for policies, so nothing errors out
-- if it already exists. You do NOT need to delete anything first —
-- just paste this whole file in and run it again, it will only
-- add what's missing.
-- ============================================================

-- ---------- TABLES ----------

create table if not exists settings (
  id int primary key default 1,
  restaurant_name text not null default 'Your Restaurant',
  tagline text not null default 'Set your name and tagline in Settings',
  currency text not null default '₦',
  admin_name text not null default '',
  admin_pin text not null default '1234',
  owner_claimed boolean not null default false,
  site_url text not null default '',
  delivery_fee numeric not null default 0,
  theme text not null default 'Cyan & Purple',
  daily_reset_at timestamptz,
  weekly_reset_at timestamptz,
  daily_reset_count int4 not null default 0
);

insert into settings (id) values (1) on conflict (id) do nothing;

create table if not exists menu (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  price numeric not null,
  category text not null default 'Uncategorized',
  image_url text,
  available boolean not null default true,
  created_at timestamptz not null default now()
);

create table if not exists photos (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  storage_path text not null,
  url text not null,
  created_at timestamptz not null default now()
);

create table if not exists orders (
  id bigint generated always as identity primary key,
  customer_name text not null,
  phone_number text,
  table_or_address text not null,
  line_items jsonb not null,
  subtotal numeric not null default 0,
  delivery_fee numeric not null default 0,
  total numeric not null,
  payment_method text not null default 'prepaid',
  payment_proof_url text,
  status text not null default 'Pending Review',
  created_at timestamptz not null default now()
);

-- ---------- SAFETY NET: add columns if this ran before the ----------
-- ---------- table already existed without them ----------

alter table settings add column if not exists theme text not null default 'Cyan & Purple';
alter table settings add column if not exists daily_reset_at timestamptz;
alter table settings add column if not exists weekly_reset_at timestamptz;
alter table settings add column if not exists daily_reset_count int4 not null default 0;

-- Bank transfer details shown to customers at checkout
alter table settings add column if not exists bank_name text not null default '';
alter table settings add column if not exists bank_account_name text not null default '';
alter table settings add column if not exists bank_account_number text not null default '';
alter table settings add column if not exists show_bank_details boolean not null default false;

-- Restaurant contact phone number, shown to customers at checkout
alter table settings add column if not exists contact_phone text not null default '';

alter table orders add column if not exists phone_number text;

-- Per-order tracking code customers use (with the order number) to check
-- status on the "Track order" page without needing to log in.
alter table orders add column if not exists tracking_token text;

-- Short note staff can leave for a customer about their order (e.g. "running
-- 10 mins late"), shown on the customer's tracking page.
alter table orders add column if not exists staff_message text;

create index if not exists orders_tracking_token_idx on orders (tracking_token);

-- Speeds up: Live Orders tab filtering by status, the customer-facing weekly order
-- speedometer, dashboard revenue-by-day queries, and menu category filtering.
create index if not exists orders_status_idx on orders (status);
create index if not exists orders_created_at_idx on orders (created_at desc);
create index if not exists menu_category_idx on menu (category);
create index if not exists menu_available_idx on menu (available);

-- ---------- ROW LEVEL SECURITY ----------
-- This app is designed for ONE restaurant, and staff actions are already
-- gated behind the PIN inside the app itself. So we open up the tables
-- to the anon key the app uses. This keeps setup simple, but it does mean
-- anyone who extracts your anon key from the deployed site's network
-- requests could read/write these tables directly (not just through the
-- app's PIN screen). That's an acceptable trade-off for a single small
-- restaurant site — just don't reuse this schema/key for anything more
-- sensitive without adding real per-request auth.

alter table settings enable row level security;
alter table menu enable row level security;
alter table photos enable row level security;
alter table orders enable row level security;

drop policy if exists "public read/write settings" on settings;
drop policy if exists "public read/write menu" on menu;
drop policy if exists "public read/write photos" on photos;
drop policy if exists "public read/write orders" on orders;

create policy "public read/write settings" on settings for all using (true) with check (true);
create policy "public read/write menu" on menu for all using (true) with check (true);
create policy "public read/write photos" on photos for all using (true) with check (true);
create policy "public read/write orders" on orders for all using (true) with check (true);

-- ---------- STORAGE (for menu photos & payment proofs) ----------

insert into storage.buckets (id, name, public)
values ('menu-photos', 'menu-photos', true)
on conflict (id) do nothing;

insert into storage.buckets (id, name, public)
values ('payment-proofs', 'payment-proofs', true)
on conflict (id) do nothing;

drop policy if exists "public read menu photos" on storage.objects;
drop policy if exists "public upload menu photos" on storage.objects;
drop policy if exists "public delete menu photos" on storage.objects;
drop policy if exists "public read payment proofs" on storage.objects;
drop policy if exists "public upload payment proofs" on storage.objects;

create policy "public read menu photos"
  on storage.objects for select
  using (bucket_id = 'menu-photos');

create policy "public upload menu photos"
  on storage.objects for insert
  with check (bucket_id = 'menu-photos');

create policy "public delete menu photos"
  on storage.objects for delete
  using (bucket_id = 'menu-photos');

create policy "public read payment proofs"
  on storage.objects for select
  using (bucket_id = 'payment-proofs');

create policy "public upload payment proofs"
  on storage.objects for insert
  with check (bucket_id = 'payment-proofs');
