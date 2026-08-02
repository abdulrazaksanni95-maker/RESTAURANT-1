# Restaurant Ordering Site — Setup

This is built for **one restaurant per deployment**. To sell it to another
restaurant, repeat these steps with a fresh Supabase project so their data
is separate from everyone else's.

## What changed recently
- **Fixed:** order tracking codes weren't being generated — `schema.sql` was
  missing the `tracking_token` column, so every checkout silently fell back
  to a version without one. This is now in the schema (see step 2 below —
  just re-run it).
- **Fixed:** the app was missing `.streamlit/config.toml`. Without it,
  Streamlit paints its default *light* theme for a split second before the
  app's own CSS takes over — that's what caused buttons to flash white and
  text to look dim/blurry on load. A dark-themed config now ships with the
  app so the correct look is there from the first paint.
- Manual 🔄 refresh buttons removed from the customer page and admin
  dashboard. The admin **Live orders** tab now genuinely auto-refreshes
  every 15 seconds in the background instead (the customer page still uses
  one gentle 10-minute auto-refresh, kept deliberately infrequent so it
  never interrupts someone mid-checkout).
- The tiny secret staff-access dot (tap 5×) is now a 10px, borderless,
  low-opacity dot — effectively invisible unless you know it's there.
- The "System Velocity" gauge on the customer menu page no longer loads a
  full Plotly chart (Plotly's JS bundle is heavy for a single number on a
  page every customer visits) — it's now a lightweight CSS gauge with the
  same live numbers.
- Added a radar/spider chart to the staff Dashboard tab showing the shape
  of the day's performance (revenue vs target, order volume, payment
  approval, average order value, orders completed) at a glance.
- Added database indexes (`orders.status`, `orders.created_at`,
  `menu.category`, `menu.available`) so the dashboard and menu queries stay
  fast as order history grows — see `schema.sql`.
- Staff PIN entry now locks out for 60 seconds after 4 wrong attempts, then
  allows 2 more tries before locking again — repeating until the right PIN
  is entered.
- Admins can now add a contact phone number in Settings, shown to customers
  at checkout alongside bank transfer details.

## 1. Create a Supabase project
Go to supabase.com → New project. Free tier is enough for one restaurant.

## 2. Create the tables + storage bucket
In your Supabase project: **SQL Editor → New query** → paste the entire
contents of `schema.sql` → **Run**. This creates:
- `settings`, `menu`, `photos`, `orders` tables
- a public `menu-photos` storage bucket for food images
- open access policies (see the comment in `schema.sql` for why — it's a
  fine trade-off for a single small restaurant site, not for anything
  handling sensitive data)

**Already have a project running this app?** You don't need to delete
anything — `schema.sql` is written so it's always safe to paste the whole
file in again and hit Run. It only creates what's missing (new columns,
tables, policies) and leaves your existing data alone. Do this any time
you update `app.py` to a version that mentions new columns.

## 3. Get your API keys
In Supabase: **Project Settings → API**. Copy:
- **Project URL**
- **anon public** key (not the `service_role` key — never expose that one)

## 4. Add them to secrets
Open `.streamlit/secrets.toml` in this folder and replace the placeholders:

```toml
SUPABASE_URL = "https://your-project-ref.supabase.co"
SUPABASE_KEY = "your-anon-public-key"
```

If you deploy to Streamlit Community Cloud, paste the same two lines into
the app's **Settings → Secrets** box instead of shipping the file.

## 5. Run it
```bash
pip install -r requirements.txt
streamlit run app.py
```

## 6. First visit = claiming the restaurant
The first person to open the site and tap the small 🔒 in the top right
gets a one-time setup form (restaurant name, their name, a PIN they choose).
After that, the 🔒 always asks for that PIN. Everything staff does —
restaurant name, tagline, currency symbol, menu items, photos, PIN — is
editable later from the dashboard's Settings page.

## Selling this to multiple restaurants
Since this is one restaurant per Supabase project, for each new customer:
repeat steps 1–4 with a new Supabase project and deploy a separate instance
(e.g. a separate Streamlit Cloud app) pointed at it. If you outgrow that —
say, you're managing 10+ restaurants — that's the point where a real
multi-tenant rebuild (one shared database, restaurants isolated by an
account ID) starts to pay off instead of adding overhead.
"# restaurant" 
