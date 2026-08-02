import streamlit as st
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
import qrcode
from qrcode.image.styledpil import StyledPilImage
from qrcode.image.styles.moduledrawers import RoundedModuleDrawer
from qrcode.image.styles.colormasks import SolidFillColorMask
import uuid
import time
import datetime
import hashlib
import secrets
import html as html_lib
from io import BytesIO
from pathlib import Path
from supabase import create_client, Client
from fpdf import FPDF
import streamlit.components.v1 as components
from streamlit_autorefresh import st_autorefresh

# ==========================================================
# SUPABASE CONNECTION
# ==========================================================
@st.cache_resource
def init_supabase():
    return create_client(st.secrets["SUPABASE_URL"], st.secrets["SUPABASE_KEY"])

try:
    supabase: Client = init_supabase()
except Exception:
    st.set_page_config(page_title="Setup needed", page_icon="⚠️")
    st.error(
        "This site isn't connected to its database yet.\n\n"
        "Add `SUPABASE_URL` and `SUPABASE_KEY` to `.streamlit/secrets.toml` "
        "(or your host's Secrets settings), then reload."
    )
    st.stop()

BUCKET = "menu-photos"
PROOF_BUCKET = "payment-proofs"
DEFAULT_PIN = "1234"
IDLE_LIMIT_SECONDS = 600
PIN_LOCKOUT_SECONDS = 60
PIN_FIRST_ATTEMPT_LIMIT = 4   # attempts allowed before the first lockout
PIN_EXTRA_ATTEMPT_LIMIT = 2   # attempts allowed after each lockout expires

THEMES = {
    "Cyan & Purple": {"neon1": "#00E5FF", "neon2": "#7C4DFF"},
    "Neon Green":    {"neon1": "#39FF88", "neon2": "#00C2A8"},
    "Neon Blue":     {"neon1": "#00BFFF", "neon2": "#2979FF"},
    "Hot Pink":      {"neon1": "#FF2E9A", "neon2": "#FF6EC7"},
    "Amber Glow":    {"neon1": "#FFB300", "neon2": "#FF6D00"},
}

def get_current_url():
    try:
        headers = st.context.headers
        host = headers.get("host") or headers.get("Host")
        if not host:
            return None
        scheme = "http" if host.startswith("localhost") or host.startswith("127.0.0.1") else "https"
        return f"{scheme}://{host}"
    except Exception:
        return None

def _pdf_safe(text) -> str:
    text = str(text).replace("₦", "NGN ").replace("€", "EUR ").replace("£", "GBP ")
    return text.encode("latin-1", errors="replace").decode("latin-1")

def generate_receipt_pdf(order: dict) -> bytes:
    PAGE_W = 80
    MARGIN = 5
    USABLE_W = PAGE_W - (MARGIN * 2)

    pdf = FPDF(unit="mm", format=(PAGE_W, 160))
    pdf.set_margins(left=MARGIN, top=MARGIN, right=MARGIN)
    pdf.set_auto_page_break(auto=True, margin=MARGIN)
    pdf.add_page()

    pdf.set_font("Courier", "B", 12)
    pdf.multi_cell(USABLE_W, 6, _pdf_safe(S["restaurant_name"]), align="C")
    pdf.set_font("Courier", "", 8)
    if S.get("tagline"):
        pdf.multi_cell(USABLE_W, 4, _pdf_safe(S["tagline"]), align="C")
    pdf.ln(1)

    currency = _pdf_safe(S["currency"]).strip() or "NGN"

    pdf.set_font("Courier", "", 8)
    pdf.cell(USABLE_W, 4, "-" * 38, ln=1, align="C")
    pdf.cell(USABLE_W, 5, _pdf_safe(f"Order #{order['id']}"), ln=1)
    pdf.cell(USABLE_W, 5, _pdf_safe(f"Date: {str(order.get('created_at', ''))[:16].replace('T', ' ')}"), ln=1)
    pdf.cell(USABLE_W, 5, _pdf_safe(f"Customer: {order['customer_name']}"), ln=1)
    if order.get("phone_number"):
        pdf.cell(USABLE_W, 5, _pdf_safe(f"Phone: {order['phone_number']}"), ln=1)
    pdf.cell(USABLE_W, 5, _pdf_safe(f"Table/Address: {order['table_or_address']}"), ln=1)
    method = "Pay on delivery" if order.get("payment_method") == "delivery" else "Paid by transfer"
    pdf.cell(USABLE_W, 5, _pdf_safe(f"Payment: {method}"), ln=1)
    pdf.cell(USABLE_W, 5, _pdf_safe(f"Status: {order['status']}"), ln=1)
    pdf.cell(USABLE_W, 4, "-" * 38, ln=1, align="C")

    for li in order.get("line_items", []):
        left = _pdf_safe(f"{li['qty']}x {li['name']}")[:24]
        right = _pdf_safe(f"{currency}{li['qty']*li['price']:,.0f}")
        pdf.cell(USABLE_W, 5, f"{left:<24}{right:>12}", ln=1)

    pdf.cell(USABLE_W, 4, "-" * 38, ln=1, align="C")
    subtotal = order.get("subtotal", order["total"])
    pdf.cell(USABLE_W, 5, f"{'Subtotal':<24}{_pdf_safe(currency+format(subtotal, ',.0f')):>12}", ln=1)
    if order.get("delivery_fee"):
        pdf.cell(USABLE_W, 5,
                  f"{'Delivery surcharge':<24}{_pdf_safe(currency+format(order['delivery_fee'], ',.0f')):>12}", ln=1)
    pdf.set_font("Courier", "B", 10)
    pdf.cell(USABLE_W, 6, f"{'TOTAL':<22}{_pdf_safe(currency+format(order['total'], ',.0f')):>14}", ln=1)
    pdf.set_font("Courier", "", 7)
    pdf.ln(2)
    pdf.multi_cell(USABLE_W, 4, "This receipt confirms staff reviewed and approved this order. "
                                 "Kept as proof pending delivery.", align="C")

    return bytes(pdf.output())

def esc(text) -> str:
    """Escape any user-entered text before it goes into an unsafe_allow_html block."""
    return html_lib.escape(str(text), quote=True)

def hash_pin(pin: str, salt: str = None) -> str:
    """Salted PBKDF2 hash of a staff PIN, stored as 'salt$hash'."""
    salt = salt or secrets.token_hex(8)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt.encode("utf-8"), 100_000).hex()
    return f"{salt}${digest}"

def verify_pin(pin_attempt: str, stored: str):
    """
    Checks a PIN attempt against the stored value. Returns (is_valid, rehash_to_save).
    Supports legacy plaintext PINs (from before hashing was added) — on a successful
    legacy match it returns a hash that should be saved to migrate that record.
    """
    if not stored:
        return False, None
    if "$" not in stored:
        # Legacy plaintext PIN — verify directly, then flag for migration to a hash.
        if pin_attempt == stored:
            return True, hash_pin(pin_attempt)
        return False, None
    salt, _ = stored.split("$", 1)
    candidate = hash_pin(pin_attempt, salt)
    return (candidate == stored), None

def new_tracking_token() -> str:
    return secrets.token_hex(4)  # 8 hex chars — short enough to type, hard enough to guess

def hex_to_rgb_str(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"{r},{g},{b}"

def generate_qr_bytes(url: str) -> bytes:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=3)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(
        image_factory=StyledPilImage,
        module_drawer=RoundedModuleDrawer(),
        color_mask=SolidFillColorMask(back_color=(255, 255, 255), front_color=(10, 10, 10)),
    )
    buf = BytesIO()
    img.save(buf)
    return buf.getvalue()

# ==========================================================
# DATA ACCESS & ERROR HANDLING
# ==========================================================
def load_settings():
    res = supabase.table("settings").select("*").eq("id", 1).execute()
    if res.data:
        return res.data[0]
    fresh = {"id": 1}
    supabase.table("settings").insert(fresh).execute()
    res = supabase.table("settings").select("*").eq("id", 1).execute()
    if res.data:
        return res.data[0]
    return fresh

try:
    S = load_settings()
except Exception as e:
    st.set_page_config(page_title="Connection Error", page_icon="⚠️", layout="centered")
    st.error("🔌 **Connection Timeout**")
    st.write("We couldn't connect to the database. The server might be asleep or there's a network issue.")
    if st.button("🔄 Retry Connection", type="primary"):
        st.rerun()
    st.stop()

def save_settings(fields: dict):
    supabase.table("settings").update(fields).eq("id", 1).execute()

@st.cache_data(ttl=15, show_spinner="Loading menu...")
def load_menu():
    return supabase.table("menu").select("*").order("created_at").execute().data

@st.cache_data(ttl=15, show_spinner=False)
def load_photos():
    return supabase.table("photos").select("*").order("created_at", desc=True).execute().data

@st.cache_data(ttl=10, show_spinner=False)
def load_orders():
    return supabase.table("orders").select("*").order("created_at", desc=True).execute().data

def upload_photo_file(uploaded_file):
    ext = Path(uploaded_file.name).suffix or ".png"
    storage_path = f"{uuid.uuid4().hex}{ext}"
    supabase.storage.from_(BUCKET).upload(
        storage_path, uploaded_file.getvalue(), {"content-type": uploaded_file.type or "image/png"},
    )
    url = supabase.storage.from_(BUCKET).get_public_url(storage_path)
    supabase.table("photos").insert({
        "name": uploaded_file.name, "storage_path": storage_path, "url": url
    }).execute()
    load_photos.clear()
    return url

def delete_photo(photo):
    try:
        supabase.storage.from_(BUCKET).remove([photo["storage_path"]])
    except Exception:
        pass
    supabase.table("photos").delete().eq("id", photo["id"]).execute()
    load_photos.clear()

def upload_payment_proof(uploaded_file):
    ext = Path(uploaded_file.name).suffix or ".jpg"
    storage_path = f"{uuid.uuid4().hex}{ext}"
    supabase.storage.from_(PROOF_BUCKET).upload(
        storage_path, uploaded_file.getvalue(), {"content-type": uploaded_file.type or "image/jpeg"},
    )
    return supabase.storage.from_(PROOF_BUCKET).get_public_url(storage_path)

THEME = THEMES.get(S.get("theme", "Cyan & Purple"), THEMES["Cyan & Purple"])

# ==========================================================
# PAGE CONFIG
# ==========================================================
st.set_page_config(page_title=S["restaurant_name"], page_icon="🍴", layout="wide", initial_sidebar_state="expanded")

# ==========================================================
# PREMIUM STYLE
# ==========================================================
CSS_TEMPLATE = """
<style>
@import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600;700;800&display=swap');

:root {
  --bg: #05050A; 
  --surface: rgba(255,255,255,0.035); 
  --border: rgba(255,255,255,0.08);
  --text: #F5F5FA; 
  --muted: #8A8A9E;
  --neon1: __NEON1__; 
  --neon2: __NEON2__;
}

html, body, .stApp { 
    font-family: 'JetBrains Mono', monospace !important; 
    background-color: var(--bg); 
    color: var(--text); 
    font-weight: 500;
    -webkit-font-smoothing: antialiased;
}
p, span, div, label, li { font-weight: 500 !important; }
h1, h2, h3, h4, h5, h6 { font-weight: 700 !important; }

.stApp {
    background-image: 
        radial-gradient(circle at 15% 50%, rgba(__NEON1_RGB__, 0.07), transparent 40%),
        radial-gradient(circle at 85% 30%, rgba(__NEON2_RGB__, 0.07), transparent 40%);
    background-attachment: fixed;
}

h1, h2, h3, h4, h5, h6, p, label { 
    font-family: 'JetBrains Mono', monospace !important; 
    letter-spacing: -0.01em; 
}

/* Explicitly restore material icons so 'double_arrow_right' doesn't show up */
.material-symbols-rounded, .material-icons {
    font-family: 'Material Symbols Rounded', 'Material Icons', sans-serif !important;
}

div[data-testid="stFileUploader"] *, div[data-testid="stFileUploaderDropzone"] *, div[data-testid="stCameraInput"] * {
    font-size: 0.85rem !important; 
    word-break: break-word;
}

.brand-name {
  font-size: 2.4rem; font-weight: 700; margin-bottom: 4px; word-break: break-word; line-height: 1.25;
  background: linear-gradient(135deg, var(--neon1), var(--neon2), #ffffff);
  -webkit-background-clip: text; background-clip: text; color: transparent;
  text-shadow: 0 4px 14px rgba(__NEON1_RGB__, 0.3);
}
.brand-tagline { color: var(--muted); font-size: 0.95rem; margin-top: 0; word-break: break-word; font-weight: 500; }

div[data-testid="stVerticalBlockBorderWrapper"] {
  background: var(--surface) !important; border: 1px solid var(--border) !important;
  border-radius: 24px !important; backdrop-filter: blur(16px);
  box-shadow: 0 12px 40px rgba(0,0,0,0.4);
  transition: transform 0.2s ease, box-shadow 0.2s ease;
}
div[data-testid="stVerticalBlockBorderWrapper"]:hover {
  transform: translateY(-2px);
  box-shadow: 0 16px 50px rgba(__NEON1_RGB__, 0.15);
  border-color: rgba(__NEON1_RGB__, 0.3) !important;
}
div[data-testid="stVerticalBlockBorderWrapper"] img { border-radius: 16px; }

.tag-pill {
  display: inline-block; font-size: 0.65rem; letter-spacing: 0.08em; text-transform: uppercase;
  color: #05050A; background: linear-gradient(90deg, var(--neon1), var(--neon2));
  padding: 4px 12px; border-radius: 999px; margin-bottom: 8px; font-weight: 700;
  box-shadow: 0 0 10px rgba(__NEON1_RGB__, 0.4);
}
.item-name { font-size: 1.15rem; color: var(--text); margin: 4px 0; font-weight: 600; word-break: break-word; }
.item-price { color: var(--neon1); font-size: 1.05rem; font-weight: 700; word-break: break-word; text-shadow: 0 0 8px rgba(__NEON1_RGB__, 0.3); }
.mono { color: var(--neon1); word-break: break-word; overflow-wrap: anywhere; }

.stButton>button, button[kind="secondaryFormSubmit"] {
  background: rgba(255,255,255,0.05) !important; backdrop-filter: blur(10px);
  color: var(--neon1) !important; border: 1px solid rgba(__NEON1_RGB__, 0.45) !important; border-radius: 999px !important;
  font-weight: 600 !important; padding: 0.6rem 1.2rem !important; min-height: 2.8rem;
  white-space: normal !important; word-break: break-word; line-height: 1.25;
  display: flex !important; align-items: center !important; justify-content: center !important;
  box-shadow: 0 4px 15px rgba(0,0,0,0.25); transition: all .18s cubic-bezier(0.4, 0, 0.2, 1);
}
.stButton>button *, button[kind="secondaryFormSubmit"] * { margin: 0 !important; line-height: 1.25 !important; color: var(--neon1) !important; font-family: 'JetBrains Mono', monospace !important; font-weight: 600 !important; }
.stButton>button:hover, button[kind="secondaryFormSubmit"]:hover { 
    background: rgba(__NEON1_RGB__, 0.12) !important; 
    box-shadow: 0 0 28px rgba(__NEON1_RGB__, 0.35); 
    border-color: var(--neon1) !important;
    transform: translateY(-1px) scale(1.02);
}
.stButton>button:focus-visible, button[kind="secondaryFormSubmit"]:focus-visible {
    outline: 2px solid var(--neon1) !important; outline-offset: 2px;
}
.stButton>button:active, button[kind="secondaryFormSubmit"]:active { transform: scale(0.97); }

/* Streamlit dims/fades elements it marks "stale" while a rerun is in flight — that's the
   flash/dim you see on every click. Force full opacity so nothing visibly dims. */
[data-stale="true"], [data-stale="true"] * { opacity: 1 !important; transition: none !important; }

@keyframes sci-fi-pulse {
    0% { box-shadow: 0 0 10px rgba(__NEON1_RGB__, 0.3); transform: scale(1); }
    50% { box-shadow: 0 0 35px rgba(__NEON1_RGB__, 0.8), 0 0 15px rgba(__NEON2_RGB__, 0.5); transform: scale(1.02); }
    100% { box-shadow: 0 0 10px rgba(__NEON1_RGB__, 0.3); transform: scale(1); }
}

button[kind="primary"], button[kind="primaryFormSubmit"] {
  background: linear-gradient(135deg, var(--neon1), var(--neon2)) !important;
  border: none !important; color: #05050A !important;
  animation: sci-fi-pulse 2.5s infinite;
}
button[kind="primary"] *, button[kind="primaryFormSubmit"] * { color: #05050A !important; font-weight: 700 !important; }
button[kind="primary"]:hover, button[kind="primaryFormSubmit"]:hover {
    box-shadow: 0 12px 40px rgba(__NEON1_RGB__, 0.9) !important;
    transform: scale(1.05);
}

.stDownloadButton>button {
  background: rgba(255,255,255,0.05) !important; color: var(--text) !important; border: 1px solid var(--border) !important;
  border-radius: 999px !important; display: flex !important; align-items: center !important; justify-content: center !important;
  white-space: normal !important; min-height: 2.6rem; line-height: 1.25;
}
.stDownloadButton>button p { margin: 0 !important; }
.stDownloadButton>button:hover { background: rgba(255,255,255,0.1) !important; }

button[data-baseweb="tab"] {
  background: transparent !important; border: none !important; color: var(--muted) !important;
  border-bottom: 2px solid transparent !important; border-radius: 0 !important;
  white-space: nowrap !important; font-size: 0.9rem !important; font-weight: 500 !important;
  transition: all 0.2s ease;
}
div[data-baseweb="tab-list"] { overflow-x: auto !important; flex-wrap: nowrap !important; border-bottom: 1px solid var(--border); }
button[aria-selected="true"] {
  color: var(--text) !important; border-bottom: 2px solid var(--neon1) !important; background: transparent !important;
  text-shadow: 0 0 10px rgba(__NEON1_RGB__, 0.5);
}

/* HIDE DEFAULT STREAMLIT LOADER OVERLAY SO WE CAN USE CUSTOM FAST LOADERS */
[data-testid="stAppViewContainer"] { filter: none !important; }
.st-emotion-cache-1kyxreq { display: none; }

@keyframes chart-live-glow {
    0%   { box-shadow: 0 0 0px rgba(__NEON1_RGB__, 0.0); }
    50%  { box-shadow: 0 0 22px rgba(__NEON1_RGB__, 0.18); }
    100% { box-shadow: 0 0 0px rgba(__NEON1_RGB__, 0.0); }
}
div[data-testid="stPlotlyChart"] {
    border-radius: 20px;
    border: 1px solid rgba(__NEON1_RGB__, 0.15);
    padding: 6px;
    animation: chart-live-glow 4s ease-in-out infinite;
}

.empty-state { border: 1px dashed var(--border); border-radius: 20px; padding: 50px 20px; text-align: center; color: var(--muted); background: rgba(0,0,0,0.2); }
hr { border-color: var(--border); }

section[data-testid="stSidebar"] {
    background-color: rgba(5, 5, 10, 0.6) !important;
    backdrop-filter: blur(20px);
    border-right: 1px solid var(--border);
}

/* Near-invisible staff-access dot (tap 5x to unlock staff mode). Deliberately tiny,
   borderless, and low-opacity so it reads as background texture, not a button. */
.secret-btn { display: flex; justify-content: flex-end; align-items: center; padding-top: 18px; }
.secret-btn button {
  width: 10px !important;
  height: 10px !important;
  min-height: 10px !important;
  max-width: 10px !important;
  min-width: 10px !important;
  padding: 0 !important;
  margin: 0 !important;
  border-radius: 50% !important;
  background: rgba(255,255,255,0.12) !important;
  border: none !important;
  box-shadow: none !important;
  opacity: 0.35;
  font-size: 0 !important;
  line-height: 0 !important;
  animation: none !important;
  display: flex !important;
  align-items: center !important;
  justify-content: center !important;
  transition: opacity .3s ease;
}
.secret-btn button * { font-size: 0 !important; }
.secret-btn button:hover {
  opacity: 0.55;
  background: rgba(255,255,255,0.12) !important;
  box-shadow: none !important;
  transform: none !important;
}

@media (max-width: 480px){
  .brand-name { font-size: 1.8rem; }
  .brand-tagline { font-size: 0.85rem; }
  .stButton>button { padding: 0.5rem 0.8rem !important; font-size: 0.85rem; }
  button[data-baseweb="tab"] { font-size: 0.75rem !important; padding: 0.4rem 0.5rem !important; }
  div[data-testid="stMetricValue"] { font-size: 1.2rem !important; }
  div[data-testid="stMetricLabel"] { font-size: 0.75rem !important; }
  .item-name { font-size: 1rem; }
  .item-price { font-size: 0.95rem; }
}
</style>
"""
st.markdown(CSS_TEMPLATE.replace("__NEON1__", THEME["neon1"]).replace("__NEON2__", THEME["neon2"])
            .replace("__NEON1_RGB__", hex_to_rgb_str(THEME["neon1"]))
            .replace("__NEON2_RGB__", hex_to_rgb_str(THEME["neon2"])),
            unsafe_allow_html=True)

# ==========================================================
# SESSION STATE
# ==========================================================
if "cart" not in st.session_state:
    st.session_state.cart = {}
if "admin_authenticated" not in st.session_state:
    st.session_state.admin_authenticated = False
if "last_active" not in st.session_state:
    st.session_state.last_active = time.time()
if "secret_clicks" not in st.session_state:
    st.session_state.secret_clicks = 0
if "staff_gate_open" not in st.session_state:
    st.session_state.staff_gate_open = False
if "tracked_order_id" not in st.session_state:
    st.session_state.tracked_order_id = None
if "tracked_order_token" not in st.session_state:
    st.session_state.tracked_order_token = None
if "pin_fail_count" not in st.session_state:
    st.session_state.pin_fail_count = 0
if "pin_lock_until" not in st.session_state:
    st.session_state.pin_lock_until = 0.0
if "pin_next_threshold" not in st.session_state:
    st.session_state.pin_next_threshold = PIN_FIRST_ATTEMPT_LIMIT


def cart_total_qty():
    return sum(st.session_state.cart.values())

def cart_total_price(menu_by_id):
    return sum(menu_by_id[i]["price"] * q for i, q in st.session_state.cart.items() if i in menu_by_id)

# ==========================================================
# HEADER
# ==========================================================
head_col1, head_col3 = st.columns([9.3, 0.7])
with head_col1:
    initial = (S['restaurant_name'].strip()[:1] or "R").upper()
    st.markdown(f"""
        <div style='display:flex;align-items:center;gap:14px;'>
            <div style='width:46px;height:46px;border-radius:13px;
                        background:linear-gradient(135deg, var(--neon1), var(--neon2));
                        display:flex;align-items:center;justify-content:center;
                        font-weight:700;font-size:1.35rem;color:#05050A;
                        box-shadow:0 4px 16px rgba(0,0,0,0.35);flex-shrink:0;'>{initial}</div>
            <div>
                <div class='brand-name' style='margin-bottom:0;'>{S['restaurant_name']}</div>
                <div class='brand-tagline'>{S['tagline']}</div>
            </div>
        </div>
    """, unsafe_allow_html=True)
with head_col3:
    # Deliberately unlabeled and tiny — customers shouldn't notice this is a staff entry point.
    st.markdown("<div class='secret-btn'>", unsafe_allow_html=True)
    if st.button("⏻", key="secret_staff_btn"):
        st.session_state.secret_clicks += 1
        if st.session_state.secret_clicks >= 5:
            st.session_state.staff_gate_open = True
    st.markdown("</div>", unsafe_allow_html=True)

st.markdown("<br>", unsafe_allow_html=True)

staff_mode = st.session_state.staff_gate_open or st.session_state.admin_authenticated

# Single, gentle app-wide auto-refresh so data (menu, orders, settings) stays current
# for anyone who leaves the tab open — deliberately just ONE timer, not one per section,
# so it doesn't compound into constant reruns.
st_autorefresh(interval=600000, key="app_autorefresh_10min")

if not staff_mode:
    st.session_state.admin_authenticated = False
elif st.session_state.admin_authenticated:
    if time.time() - st.session_state.last_active > IDLE_LIMIT_SECONDS:
        st.session_state.admin_authenticated = False
        st.session_state.staff_gate_open = False
        st.session_state.secret_clicks = 0
        st.rerun()
    st.session_state.last_active = time.time()

# ==========================================================
# STAFF FLOW
# ==========================================================
def render_owner_setup():
    if st.button("← Back to customer menu", key="back_from_owner_setup"):
        st.session_state.staff_gate_open = False
        st.session_state.admin_authenticated = False
        st.session_state.secret_clicks = 0
        st.rerun()
    st.subheader("👋 Welcome — set up this restaurant's dashboard")
    st.caption(f"You're the first person to open this site, so you're claiming ownership of it. "
               f"A default staff PIN ({DEFAULT_PIN}) is active until you set your own below.")
    with st.form("owner_setup"):
        name = st.text_input("Restaurant name", value=S["restaurant_name"])
        tagline = st.text_input("Tagline", value="Fresh, made to order")
        admin_name = st.text_input("Your name (shown only to staff)")
        new_pin = st.text_input("Choose a staff PIN", type="password", max_chars=12)
        confirm_pin = st.text_input("Confirm PIN", type="password", max_chars=12)

        st.markdown("---")
        st.markdown("##### 🏦 Bank details for transfers (optional)")
        st.caption("Shown to customers at checkout when they choose to pay by transfer.")
        bank_name = st.text_input("Bank name")
        bank_account_name = st.text_input("Account name")
        bank_account_number = st.text_input("Account number")
        show_bank = st.checkbox("Show these bank details to customers at checkout")

        st.markdown("---")
        st.markdown("##### 📞 Contact number (optional)")
        contact_phone = st.text_input("Phone number customers can reach you on",
                                       placeholder="e.g. 0801 234 5678")
        st.caption("Shown to customers at checkout so they can reach you with questions.")

        submitted = st.form_submit_button("Activate my dashboard", type="primary")

    if submitted:
        if not admin_name.strip():
            st.error("Enter your name.")
        elif not new_pin:
            st.error("Choose a PIN.")
        elif new_pin != confirm_pin:
            st.error("PINs don't match.")
        elif show_bank and not (bank_name.strip() and bank_account_number.strip()):
            st.error("Enter at least a bank name and account number, or leave the checkbox unticked.")
        else:
            try:
                save_settings({
                    "restaurant_name": name.strip() or S["restaurant_name"],
                    "tagline": tagline.strip() or S["tagline"],
                    "admin_name": admin_name.strip(),
                    "admin_pin": hash_pin(new_pin),
                    "owner_claimed": True,
                    "bank_name": bank_name.strip(),
                    "bank_account_name": bank_account_name.strip(),
                    "bank_account_number": bank_account_number.strip(),
                    "show_bank_details": show_bank,
                    "contact_phone": contact_phone.strip(),
                })
            except Exception:
                st.error(
                    "Couldn't save bank/contact details — your `settings` table is missing the columns "
                    "this needs. Run the latest `schema.sql` once in the Supabase SQL editor, then try again."
                )
                st.stop()
            st.session_state.admin_authenticated = True
            st.session_state.last_active = time.time()
            st.rerun()

def render_pin_gate():
    if st.button("← Back to customer menu", key="back_from_pin_gate"):
        st.session_state.staff_gate_open = False
        st.session_state.secret_clicks = 0
        st.rerun()
    st.subheader("Staff access")

    now = time.time()
    locked_remaining = st.session_state.pin_lock_until - now

    if locked_remaining > 0:
        # Live countdown while locked out — reruns once a second until it expires.
        st_autorefresh(interval=1000, limit=int(locked_remaining) + 2, key="pin_lock_countdown")
        st.error(f"⏳ Too many incorrect attempts. Try again in {int(locked_remaining) + 1} seconds.")
        st.text_input("PIN", type="password", max_chars=12, disabled=True, key="pin_locked_input")
        return

    with st.form("pin_gate"):
        pin = st.text_input("PIN", type="password", max_chars=12)
        submitted = st.form_submit_button("Unlock")
    if submitted:
        is_valid, rehash = verify_pin(pin, S["admin_pin"])
        if is_valid:
            if rehash:
                # Self-heal: migrate a legacy plaintext PIN to a hash on first successful use.
                save_settings({"admin_pin": rehash})
            st.session_state.admin_authenticated = True
            st.session_state.last_active = time.time()
            st.session_state.pin_fail_count = 0
            st.session_state.pin_lock_until = 0.0
            st.session_state.pin_next_threshold = PIN_FIRST_ATTEMPT_LIMIT
            st.rerun()
        else:
            st.session_state.pin_fail_count += 1
            if st.session_state.pin_fail_count >= st.session_state.pin_next_threshold:
                st.session_state.pin_lock_until = time.time() + PIN_LOCKOUT_SECONDS
                st.session_state.pin_fail_count = 0
                st.session_state.pin_next_threshold = PIN_EXTRA_ATTEMPT_LIMIT
                st.rerun()
            else:
                remaining = st.session_state.pin_next_threshold - st.session_state.pin_fail_count
                st.error(f"Incorrect PIN. {remaining} attempt(s) left before a 60-second wait.")

def render_dashboard_analytics():
    st.subheader("📊 Dashboard")

    with st.expander("🔁 End-of-day reset"):
        st.caption("Use this once the store closes for the day. It resets today's revenue/sales charts below. "
                    "Every 6th time you use this (6 working days), the customer-facing weekly order counter "
                    "on the menu page also resets.")
        confirm_reset = st.checkbox("I confirm the store is closed and ready to reset today's numbers",
                                     key="confirm_reset_chk")
        if st.button("🔒 End Day & Reset Dashboard", type="primary", disabled=not confirm_reset):
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            new_count = int(S.get("daily_reset_count") or 0) + 1
            reset_updates = {"daily_reset_at": now_iso, "daily_reset_count": new_count}
            if new_count % 6 == 0:
                reset_updates["weekly_reset_at"] = now_iso
            try:
                save_settings(reset_updates)
            except Exception:
                st.error(
                    "Couldn't save the reset — your `settings` table is missing the columns this needs. "
                    "Run this once in the Supabase SQL editor, then try again:\n\n"
                    "ALTER TABLE settings ADD COLUMN IF NOT EXISTS daily_reset_at timestamptz;\n"
                    "ALTER TABLE settings ADD COLUMN IF NOT EXISTS weekly_reset_at timestamptz;\n"
                    "ALTER TABLE settings ADD COLUMN IF NOT EXISTS daily_reset_count int4 DEFAULT 0;"
                )
                st.stop()
            st.success("Dashboard reset for the new day.")
            st.rerun()

    orders = load_orders()
    reset_at = S.get("daily_reset_at")
    if reset_at:
        cutoff = pd.to_datetime(reset_at, utc=True)
        orders = [o for o in orders if pd.to_datetime(o["created_at"], utc=True) > cutoff]

    if not orders:
        st.caption("No orders yet — everything below fills in automatically once customers start ordering.")

    if orders:
        df = pd.DataFrame(orders)
        df["total"] = pd.to_numeric(df["total"])
        df["created_at"] = pd.to_datetime(df["created_at"])
        delivered = df[df["status"] == "Delivered"]
        total_rev = float(delivered["total"].sum())
        active_count = int(df["status"].isin(["Pending Review", "Processing", "Out for Delivery"]).sum())
        declined_count = int((df["status"] == "Declined").sum())
        reviewed_count = int(df["status"].isin(["Processing", "Out for Delivery", "Delivered"]).sum())
        approval_rate = (reviewed_count / (reviewed_count + declined_count) * 100) if (reviewed_count + declined_count) else 100
    else:
        df = pd.DataFrame(columns=["total", "created_at", "status", "payment_method", "line_items"])
        total_rev, active_count, declined_count, approval_rate = 0.0, 0, 0, 100

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Revenue (delivered)", f"{S['currency']}{total_rev:,.0f}")
    m2.metric("Active orders", active_count)
    m3.metric("Total orders", len(df))
    m4.metric("Payment approval rate", f"{approval_rate:,.0f}%")

    target = st.number_input(f"Today's revenue target ({S['currency']})", value=100000.0, step=10000.0)

    max_range = max(target, total_rev * 1.3, 1)
    gauge = go.Figure(go.Indicator(
        mode="gauge+number+delta", value=total_rev,
        delta={"reference": target, "increasing": {"color": "#39FF88"}, "decreasing": {"color": "#FF3B6B"}},
        number={"prefix": S["currency"], "font": {"color": THEME["neon1"], "size": 40, "family": "JetBrains Mono"}},
        title={"text": "REVENUE // LIVE", "font": {"color": THEME["neon1"], "size": 16, "family": "JetBrains Mono"}},
        gauge={
            "shape": "angular",
            "axis": {"range": [0, max_range], "tickcolor": THEME["neon1"], "tickfont": {"color": "#9A9AB0"}},
            "bar": {"color": THEME["neon1"], "thickness": 0.28},
            "bgcolor": "rgba(0,0,0,0)", "borderwidth": 2, "bordercolor": THEME["neon2"],
            "steps": [
                {"range": [0, max_range * 0.5], "color": f"rgba({hex_to_rgb_str(THEME['neon1'])}, 0.1)"},
                {"range": [max_range * 0.5, max_range * 0.8], "color": f"rgba({hex_to_rgb_str(THEME['neon1'])}, 0.25)"},
                {"range": [max_range * 0.8, max_range], "color": f"rgba({hex_to_rgb_str(THEME['neon1'])}, 0.45)"},
            ],
            "threshold": {"line": {"color": "#FF3B6B", "width": 4}, "thickness": 0.9, "value": target},
        },
    ))
    gauge.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", height=320,
                         margin=dict(l=30, r=30, t=60, b=10),
                         font={"color": "#F5F5FA", "family": "JetBrains Mono"})
    st.plotly_chart(gauge, use_container_width=True)

    c1, c2 = st.columns(2)
    with c1:
        if not df.empty:
            daily = df.groupby(df["created_at"].dt.date)["total"].sum().reset_index()
        else:
            daily = pd.DataFrame({"created_at": [pd.Timestamp.now().date()], "total": [0]})
        fig = px.line(daily, x="created_at", y="total", markers=True, title="Revenue by day")
        fig.update_traces(line_color=THEME["neon1"], fill='tozeroy', fillcolor=f"rgba({hex_to_rgb_str(THEME['neon1'])}, 0.15)")
        fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                           font={"color": "#F5F5FA", "family": "JetBrains Mono"}, height=300)
        st.plotly_chart(fig, use_container_width=True)
    with c2:
        items_sold = {}
        for o in orders:
            for line in o.get("line_items", []):
                items_sold[line["name"]] = items_sold.get(line["name"], 0) + line["qty"]
        if items_sold:
            top = pd.DataFrame(sorted(items_sold.items(), key=lambda x: -x[1])[:8], columns=["Item", "Qty sold"])
        else:
            top = pd.DataFrame({"Item": ["No sales yet"], "Qty sold": [0]})
        fig2 = px.bar(top, x="Qty sold", y="Item", orientation="h", title="Top sellers")
        fig2.update_traces(marker_color=THEME["neon2"], marker_line_color=THEME["neon1"], marker_line_width=1.5)
        fig2.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                            font={"color": "#F5F5FA", "family": "JetBrains Mono"}, height=300,
                            yaxis={"categoryorder": "total ascending"})
        st.plotly_chart(fig2, use_container_width=True)

    c3, c4 = st.columns(2)
    with c3:
        if not df.empty:
            pay_mix = df["payment_method"].fillna("prepaid").value_counts().reset_index()
            pay_mix.columns = ["Method", "Orders"]
            pay_mix["Method"] = pay_mix["Method"].replace({"prepaid": "Paid by transfer", "delivery": "Pay on delivery"})
        else:
            pay_mix = pd.DataFrame({"Method": ["No orders yet"], "Orders": [1]})
        fig3 = px.pie(pay_mix, names="Method", values="Orders", title="How customers pay", hole=0.55,
                      color_discrete_sequence=[THEME["neon1"], THEME["neon2"], "#FF2E9A"])
        fig3.update_layout(paper_bgcolor="rgba(0,0,0,0)", font={"color": "#F5F5FA", "family": "JetBrains Mono"}, height=300)
        st.plotly_chart(fig3, use_container_width=True)
    with c4:
        if not df.empty:
            status_counts = df["status"].value_counts().reset_index()
            status_counts.columns = ["Status", "Orders"]
        else:
            status_counts = pd.DataFrame({"Status": ["Pending Review", "Processing", "Out for Delivery", "Delivered"],
                                           "Orders": [0, 0, 0, 0]})
        fig4 = px.bar(status_counts, x="Status", y="Orders", title="Orders by status")
        fig4.update_traces(marker_color=THEME["neon1"])
        fig4.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                            font={"color": "#F5F5FA", "family": "JetBrains Mono"}, height=300)
        st.plotly_chart(fig4, use_container_width=True)

    st.markdown("##### 🕸️ Performance shape")
    st.caption("Today's key metrics, each scaled 0–100 against its own best-case so the shape "
               "tells the story at a glance.")
    avg_order_value = float(df["total"].mean()) if not df.empty else 0.0
    revenue_score = min(100, (total_rev / target * 100)) if target else 0
    orders_score = min(100, (len(df) / max(len(df), 20)) * 100) if not df.empty else 0
    approval_score = approval_rate
    aov_score = min(100, (avg_order_value / max(avg_order_value, 1) ) * 100) if avg_order_value else 0
    throughput_score = min(100, ((len(df) - active_count) / len(df) * 100)) if len(df) else 0
    radar_categories = ["Revenue vs target", "Order volume", "Payment approval", "Avg order value", "Orders completed"]
    radar_values = [revenue_score, orders_score, approval_score, aov_score, throughput_score]
    radar = go.Figure()
    radar.add_trace(go.Scatterpolar(
        r=radar_values + [radar_values[0]],
        theta=radar_categories + [radar_categories[0]],
        fill="toself", fillcolor=f"rgba({hex_to_rgb_str(THEME['neon1'])}, 0.25)",
        line=dict(color=THEME["neon1"], width=2),
        marker=dict(color=THEME["neon2"], size=6),
    ))
    radar.update_layout(
        polar=dict(
            bgcolor="rgba(0,0,0,0)",
            radialaxis=dict(visible=True, range=[0, 100], tickfont={"color": "#8A8A9E", "size": 9},
                             gridcolor="rgba(255,255,255,0.08)"),
            angularaxis=dict(tickfont={"color": "#F5F5FA", "size": 10, "family": "JetBrains Mono"},
                              gridcolor="rgba(255,255,255,0.08)"),
        ),
        paper_bgcolor="rgba(0,0,0,0)", showlegend=False, height=380,
        margin=dict(l=50, r=50, t=30, b=30),
        font={"color": "#F5F5FA", "family": "JetBrains Mono"},
    )
    st.plotly_chart(radar, use_container_width=True)

def render_live_orders():
    st.subheader("🧾 Live orders")
    orders = load_orders()

    review = [o for o in orders if o["status"] == "Pending Review"]
    preparing = [o for o in orders if o["status"] == "Processing"]
    out_for_delivery = [o for o in orders if o["status"] == "Out for Delivery"]

    def render_staff_message_box(o):
        """Lets staff send/update a short note the customer sees on their tracking page."""
        with st.expander(f"💬 Message to customer" + (" (1 sent)" if o.get("staff_message") else "")):
            if o.get("staff_message"):
                st.caption(f"Current message: \"{o['staff_message']}\"")
            msg = st.text_input("Message", key=f"msg_input_{o['id']}", max_chars=200,
                                 placeholder="e.g. Running 10 mins late, thanks for your patience!")
            mc1, mc2 = st.columns(2)
            if mc1.button("Send", key=f"msg_send_{o['id']}", use_container_width=True, disabled=not msg.strip()):
                try:
                    supabase.table("orders").update({"staff_message": msg.strip()}).eq("id", o["id"]).execute()
                    load_orders.clear()
                    st.rerun()
                except Exception:
                    st.error(
                        "Couldn't send — the `orders` table is missing the `staff_message` column. "
                        "Run this once in the Supabase SQL editor:\n\n"
                        "ALTER TABLE orders ADD COLUMN IF NOT EXISTS staff_message text;"
                    )
            if o.get("staff_message") and mc2.button("Clear message", key=f"msg_clear_{o['id']}", use_container_width=True):
                supabase.table("orders").update({"staff_message": None}).eq("id", o["id"]).execute()
                load_orders.clear()
                st.rerun()

    st.markdown(f"#### 🔍 Awaiting payment review ({len(review)})")
    if not review:
        st.caption("Nothing waiting on a payment check.")
    for o in review:
        with st.container():
            c1, c2, c3 = st.columns([2, 3, 2])
            ph = f"  \n📞 {esc(o['phone_number'])}" if o.get("phone_number") else ""
            c1.markdown(f"**{esc(o['customer_name'])}**{ph}  \n{esc(o['table_or_address'])}")
            c2.write(", ".join(f"{li['qty']}x {li['name']}" for li in o["line_items"]))
            c3.markdown(f"<span class='mono'>{S['currency']}{o['total']:,.0f}</span>", unsafe_allow_html=True)
            if o.get("payment_proof_url"):
                url = o["payment_proof_url"]
                if url.lower().endswith(".pdf"):
                    st.markdown(f"[📄 View uploaded receipt (PDF)]({url})")
                else:
                    st.image(url, width=220, caption="Payment proof submitted by customer")
            else:
                st.warning("No payment proof was uploaded for this order.")
            b1, b2 = st.columns(2)
            if b1.button("✅ Approve & start preparing", key=f"approve_{o['id']}", use_container_width=True):
                supabase.table("orders").update({"status": "Processing"}).eq("id", o["id"]).execute()
                st.rerun()
            if b2.button("❌ Decline", key=f"decline_{o['id']}", use_container_width=True):
                supabase.table("orders").update({"status": "Declined"}).eq("id", o["id"]).execute()
                st.rerun()
            render_staff_message_box(o)
            st.divider()

    st.markdown(f"#### 👨‍🍳 Preparing ({len(preparing)})")
    if not preparing:
        st.caption("Nothing in the kitchen right now.")
    for o in preparing:
        c1, c2, c3, c4 = st.columns([2, 3, 1.5, 1.8])
        ph = f"  \n📞 {esc(o['phone_number'])}" if o.get("phone_number") else ""
        c1.markdown(f"**{esc(o['customer_name'])}**{ph}  \n{esc(o['table_or_address'])}")
        c2.write(", ".join(f"{li['qty']}x {li['name']}" for li in o["line_items"]))
        tag = "🚚 Pay on delivery" if o.get("payment_method") == "delivery" else "💳 Paid"
        c3.caption(tag)
        if c4.button("🚚 Out for delivery", key=f"out_{o['id']}", use_container_width=True):
            supabase.table("orders").update({"status": "Out for Delivery"}).eq("id", o["id"]).execute()
            st.rerun()
        st.download_button("🧾 Receipt", generate_receipt_pdf(o), file_name=f"order_{o['id']}_receipt.pdf",
                            mime="application/pdf", key=f"receipt_prep_{o['id']}")
        render_staff_message_box(o)
        st.divider()

    st.markdown(f"#### 🚚 Out for delivery ({len(out_for_delivery)})")
    if not out_for_delivery:
        st.caption("Nothing out for delivery right now.")
    for o in out_for_delivery:
        c1, c2, c3, c4 = st.columns([2, 3, 1.5, 1.5])
        ph = f"  \n📞 {esc(o['phone_number'])}" if o.get("phone_number") else ""
        c1.markdown(f"**{esc(o['customer_name'])}**{ph}  \n{esc(o['table_or_address'])}")
        c2.write(", ".join(f"{li['qty']}x {li['name']}" for li in o["line_items"]))
        c3.markdown(f"<span class='mono'>{S['currency']}{o['total']:,.0f}</span>", unsafe_allow_html=True)
        if c4.button("Mark delivered ✅", key=f"deliver_{o['id']}", use_container_width=True):
            supabase.table("orders").update({"status": "Delivered"}).eq("id", o["id"]).execute()
            st.rerun()
        st.download_button("🧾 Receipt", generate_receipt_pdf(o), file_name=f"order_{o['id']}_receipt.pdf",
                            mime="application/pdf", key=f"receipt_out_{o['id']}")
        render_staff_message_box(o)
        st.divider()

    delivered = [o for o in orders if o["status"] == "Delivered"]
    declined = [o for o in orders if o["status"] == "Declined"]
    if delivered or declined:
        with st.expander(f"History — {len(delivered)} delivered, {len(declined)} declined"):
            for o in (delivered + declined)[:30]:
                st.write(f"#{o['id']} — {o['customer_name']} — {S['currency']}{o['total']:,.0f} — {o['status']}")


def render_manage_menu():
    st.subheader("🍽️ Manage menu")
    photos = load_photos()
    photo_options = {"— none —": None}
    for p in photos:
        photo_options[p["name"]] = p["url"]

    menu = load_menu()
    existing_categories = sorted(list({m["category"] for m in menu})) if menu else []

    with st.form("add_item_form", clear_on_submit=True):
        st.markdown("**Add a new item**")
        f_name = st.text_input("Item name")
        colp, colc, colc2 = st.columns([2, 2, 2])
        f_price = colp.number_input(f"Price ({S['currency']})", min_value=0.0, step=100.0)
        existing_cat_choice = colc.selectbox("Category", ["-- New Category --"] + existing_categories)
        f_cat_new = colc2.text_input("New category name (if above is New)")
        chosen_photo = st.selectbox("Use a photo from your library", list(photo_options.keys()))
        new_upload = st.file_uploader("...or upload a new photo", type=["png", "jpg", "jpeg", "webp", "heic", "heif", "gif"])
        submitted = st.form_submit_button("Save item", type="primary")

    if submitted:
        if not f_name.strip() or f_price <= 0:
            st.error("Enter a name and a price greater than 0.")
        else:
            final_cat = f_cat_new.strip() if existing_cat_choice == "-- New Category --" else existing_cat_choice
            final_cat = final_cat or "Uncategorized"
            image_url = None
            if new_upload is not None:
                image_url = upload_photo_file(new_upload)
            elif photo_options.get(chosen_photo):
                image_url = photo_options[chosen_photo]

            supabase.table("menu").insert({
                "name": f_name.strip(), "price": f_price,
                "category": final_cat,
                "image_url": image_url, "available": True,
            }).execute()
            load_menu.clear()
            st.success(f"Added {f_name}.")
            st.rerun()

    st.divider()
    st.markdown("**Current menu**")
    if not menu:
        st.markdown("<div class='empty-state'>No items yet — add your first one above.</div>",
                     unsafe_allow_html=True)
        return

    for item in menu:
        c1, c2, c3, c4, c5 = st.columns([1, 3, 1.5, 1.3, 1.3])
        if item["image_url"]:
            c1.image(item["image_url"], use_container_width=True)
        c2.write(f"**{item['name']}**  \n{item['category']}")
        c3.markdown(f"<span class='mono'>{S['currency']}{item['price']:,.0f}</span>", unsafe_allow_html=True)
        available = c4.toggle("Available", value=item["available"], key=f"avail_{item['id']}")
        if available != item["available"]:
            supabase.table("menu").update({"available": available}).eq("id", item["id"]).execute()
            load_menu.clear()
            st.rerun()
        if c5.button("🗑️ Delete", key=f"del_{item['id']}", use_container_width=True):
            supabase.table("menu").delete().eq("id", item["id"]).execute()
            load_menu.clear()
            st.rerun()
        st.divider()

def render_photo_library():
    st.subheader("🖼️ Photo library")
    st.caption("Upload photos ahead of time, then pick them when adding menu items.")

    if "photo_uploader_key" not in st.session_state:
        st.session_state.photo_uploader_key = 0
    if "photo_select_mode" not in st.session_state:
        st.session_state.photo_select_mode = False
    if "photo_selected_ids" not in st.session_state:
        st.session_state.photo_selected_ids = set()

    # Accept everything a phone might have in its library, not just png/jpg — iPhones save
    # photos as HEIC by default, and browsers/WhatsApp downloads are often webp.
    uploads = st.file_uploader(
        "Upload photos", type=["png", "jpg", "jpeg", "webp", "heic", "heif", "gif"],
        accept_multiple_files=True,
        key=f"photo_uploader_{st.session_state.photo_uploader_key}",
    )
    if uploads:
        for u in uploads:
            upload_photo_file(u)
        st.success(f"Uploaded {len(uploads)} photo(s).")
        # Bump the key so next render gets a *new*, empty uploader widget — otherwise
        # Streamlit keeps resubmitting the same files on every later rerun (autorefresh,
        # another button elsewhere, etc.), which is what was causing photos to "multiply".
        st.session_state.photo_uploader_key += 1
        st.rerun()

    photos = load_photos()
    if not photos:
        st.markdown("<div class='empty-state'>No photos uploaded yet.</div>", unsafe_allow_html=True)
        return

    sel_col1, sel_col2 = st.columns([3, 2])
    select_mode = sel_col1.toggle("Select multiple to delete", value=st.session_state.photo_select_mode,
                                    key="photo_select_mode_toggle")
    if select_mode != st.session_state.photo_select_mode:
        st.session_state.photo_select_mode = select_mode
        st.session_state.photo_selected_ids = set()
        st.rerun()

    if select_mode:
        n_selected = len(st.session_state.photo_selected_ids)
        if sel_col2.button(f"🗑️ Delete {n_selected} selected" if n_selected else "🗑️ Delete selected",
                            disabled=n_selected == 0, use_container_width=True, type="primary"):
            for p in photos:
                if p["id"] in st.session_state.photo_selected_ids:
                    delete_photo(p)
            st.session_state.photo_selected_ids = set()
            st.success(f"Deleted {n_selected} photo(s).")
            st.rerun()

    cols = st.columns(2)  # Better mobile spacing than 4 columns
    for i, p in enumerate(photos):
        with cols[i % 2]:
            st.image(p["url"], use_container_width=True, caption=p["name"])
            if select_mode:
                checked = p["id"] in st.session_state.photo_selected_ids
                new_checked = st.checkbox("Select", value=checked, key=f"selphoto_{p['id']}")
                if new_checked and not checked:
                    st.session_state.photo_selected_ids.add(p["id"])
                elif checked and not new_checked:
                    st.session_state.photo_selected_ids.discard(p["id"])
            else:
                if st.button("🗑️ Remove", key=f"rmphoto_{p['id']}", use_container_width=True):
                    delete_photo(p)
                    st.rerun()


def render_qr_code():
    st.subheader("📲 Menu QR code")
    with st.expander("Show QR Code (For Print / Share)", expanded=False):
        auto_url = get_current_url() or S.get("site_url")
        if auto_url:
            qr_bytes = generate_qr_bytes(auto_url)
            c1, c2 = st.columns([1, 2])
            c1.image(qr_bytes, width=200)
            c2.write(f"Links to: {auto_url}")
            c2.download_button("📥 Download QR code", qr_bytes, file_name="menu_qr.png", mime="image/png")
        else:
            st.markdown("<div class='empty-state'>Couldn't detect this site's URL automatically. "
                         "Paste it below once.</div>", unsafe_allow_html=True)
            manual_url = st.text_input("Site link", value=S.get("site_url", ""))
            if manual_url.strip() and st.button("Save & generate"):
                save_settings({"site_url": manual_url.strip()})
                st.rerun()


def render_settings():
    st.subheader("⚙️ Settings")

    st.markdown("##### 🎨 Theme")
    theme_choice = st.selectbox("Color theme (applies everywhere, for staff and customers)",
                                 list(THEMES.keys()),
                                 index=list(THEMES.keys()).index(S.get("theme", "Cyan & Purple")))
    if theme_choice != S.get("theme", "Cyan & Purple"):
        save_settings({"theme": theme_choice})
        st.rerun()

    st.markdown("---")
    with st.form("settings_form"):
        name = st.text_input("Restaurant name", value=S["restaurant_name"])
        tagline = st.text_input("Tagline", value=S["tagline"])
        currency = st.text_input("Currency symbol", value=S["currency"], max_chars=3)
        admin_name = st.text_input("Your name", value=S["admin_name"])
        delivery_fee = st.number_input(f"Pay-on-delivery surcharge ({S['currency']})",
                                        value=float(S.get("delivery_fee", 0)), min_value=0.0, step=50.0,
                                        help="Added automatically when a customer chooses to pay on delivery "
                                             "instead of uploading proof of transfer.")

        st.markdown("---")
        st.markdown("##### 🏦 Bank details for transfers")
        st.caption("Shown to customers at checkout when they choose to pay by transfer.")
        bank_name = st.text_input("Bank name", value=S.get("bank_name") or "")
        bank_account_name = st.text_input("Account name", value=S.get("bank_account_name") or "")
        bank_account_number = st.text_input("Account number", value=S.get("bank_account_number") or "")
        show_bank = st.checkbox("Show these bank details to customers at checkout",
                                 value=bool(S.get("show_bank_details")))

        st.markdown("---")
        st.markdown("##### 📞 Contact number")
        st.caption("Shown to customers at checkout so they can reach you with questions.")
        contact_phone = st.text_input("Phone number customers can reach you on",
                                       value=S.get("contact_phone") or "",
                                       placeholder="e.g. 0801 234 5678")

        st.markdown("---")
        st.caption("Leave PIN fields blank to keep the current PIN.")
        current_pin = st.text_input("Current PIN", type="password")
        new_pin = st.text_input("New PIN", type="password")
        confirm_pin = st.text_input("Confirm new PIN", type="password")
        submitted = st.form_submit_button("Save settings", type="primary")

    if submitted:
        if show_bank and not (bank_name.strip() and bank_account_number.strip()):
            st.error("Enter at least a bank name and account number, or untick 'Show bank details'.")
            return

        updates = {
            "restaurant_name": name.strip() or S["restaurant_name"],
            "tagline": tagline.strip(),
            "currency": currency.strip() or S["currency"],
            "admin_name": admin_name.strip(),
            "delivery_fee": delivery_fee,
            "bank_name": bank_name.strip(),
            "bank_account_name": bank_account_name.strip(),
            "bank_account_number": bank_account_number.strip(),
            "show_bank_details": show_bank,
            "contact_phone": contact_phone.strip(),
        }
        if new_pin or confirm_pin or current_pin:
            current_ok, _ = verify_pin(current_pin, S["admin_pin"])
            if not current_ok:
                st.error("Current PIN is incorrect — PIN was not changed.")
                save_settings(updates)
                st.rerun()
                return
            elif new_pin != confirm_pin:
                st.error("New PIN and confirmation don't match — PIN was not changed.")
                save_settings(updates)
                st.rerun()
                return
            elif new_pin:
                updates["admin_pin"] = hash_pin(new_pin)

        try:
            save_settings(updates)
        except Exception:
            st.error(
                "Couldn't save — your `settings` table is missing some columns this needs. "
                "Run the latest `schema.sql` once in the Supabase SQL editor, then try again."
            )
            st.stop()
        st.success("Settings saved.")
        st.rerun()


def render_staff_help():
    st.subheader("❓ Help")
    st.markdown("""
**📊 Dashboard** — Revenue speedometer, daily trend, best sellers, payment mix, order status breakdown.
Use **End-of-day reset** here when the store closes to zero out today's numbers.

**🧾 Live orders** — *Awaiting payment review* (check proof, Approve/Decline) →
*Preparing* (kitchen queue; pay-on-delivery orders land here directly) →
*Out for delivery* → mark Delivered.

**🍽️ Manage menu** — Add items, toggle availability, delete.

**🖼️ Photo library** — Upload food photos ahead of time to reuse across items.

**📲 QR code** — Auto-generated from this site's own link — nothing to configure.

**⚙️ Settings** — Restaurant details, theme, pay-on-delivery surcharge, PIN.

Staff sessions auto-lock after 10 minutes of inactivity for security.

To re-enter staff mode after logging out, click the small dot in the top-right corner of the
customer page 5 times — it doesn't show a label on purpose.
""")


def render_admin_dashboard():
    # Staff device — safe to refresh more aggressively than the customer page so
    # new orders/payment proofs show up on their own without anyone tapping anything.
    st_autorefresh(interval=15000, key="admin_live_autorefresh")

    top1, top3 = st.columns([5.7, 1])
    top1.markdown(f"**Staff — {S['admin_name'] or 'Owner'}**")
    if top3.button("Log out", use_container_width=True):
        st.session_state.admin_authenticated = False
        st.session_state.staff_gate_open = False
        st.session_state.secret_clicks = 0
        st.rerun()

    tabs = st.tabs(["📊 Dashboard", "🧾 Live orders", "🍽️ Manage menu",
                     "🖼️ Photo library", "📲 QR code", "⚙️ Settings", "❓ Help"])
    with tabs[0]:
        render_dashboard_analytics()
    with tabs[1]:
        render_live_orders()
    with tabs[2]:
        render_manage_menu()
    with tabs[3]:
        render_photo_library()
    with tabs[4]:
        render_qr_code()
    with tabs[5]:
        render_settings()
    with tabs[6]:
        render_staff_help()


# ==========================================================
# CUSTOMER FLOW
# ==========================================================
def render_speedometer():
    orders = load_orders()

    now = datetime.datetime.now(datetime.timezone.utc)
    weekly_reset_at = S.get("weekly_reset_at")
    if weekly_reset_at:
        baseline = pd.to_datetime(weekly_reset_at, utc=True)
    else:
        baseline = now - datetime.timedelta(days=7)

    recent_orders = 0
    total_orders = len(orders)
    for o in orders:
        try:
            dt = pd.to_datetime(o['created_at'], utc=True)
            if dt > baseline:
                recent_orders += 1
        except:
            pass

    # Pure-CSS gauge instead of a Plotly chart here — this renders on every single
    # customer page load, and Plotly's JS bundle is heavy overkill for one number.
    # A conic-gradient ring gives the same "live dial" feel for near-zero cost.
    gauge_max = max(50, recent_orders * 1.5)
    pct = max(0.0, min(1.0, recent_orders / gauge_max)) if gauge_max else 0.0
    angle = pct * 270  # 270° sweep gauge
    n1, n2 = THEME["neon1"], THEME["neon2"]
    st.markdown(f"""
        <div style='display:flex;align-items:center;gap:22px;padding:18px 22px;
                    border:1px solid rgba({hex_to_rgb_str(n1)},0.2);border-radius:22px;
                    background:rgba(255,255,255,0.02);margin-bottom:14px;
                    animation:chart-live-glow 4s ease-in-out infinite;'>
            <div style='position:relative;width:96px;height:96px;flex-shrink:0;
                        border-radius:50%;
                        background:conic-gradient(from -135deg, {n1} 0deg, {n2} {angle}deg, rgba(255,255,255,0.06) {angle}deg 270deg, transparent 270deg 360deg);
                        display:flex;align-items:center;justify-content:center;'>
                <div style='width:72px;height:72px;border-radius:50%;background:var(--bg);
                            display:flex;flex-direction:column;align-items:center;justify-content:center;'>
                    <span style='font-size:1.3rem;font-weight:800;color:{n1};text-shadow:0 0 10px rgba({hex_to_rgb_str(n1)},0.5);'>{recent_orders}</span>
                    <span style='font-size:0.55rem;color:var(--muted);'>/ wk</span>
                </div>
            </div>
            <div>
                <div style='font-size:1.05rem;font-weight:700;color:var(--text);'>🔥 System Velocity</div>
                <div style='font-size:0.8rem;color:var(--muted);'>Live global order frequency</div>
                <div style='font-size:0.75rem;color:{n2};margin-top:4px;'>Total recorded: {total_orders}</div>
            </div>
        </div>
    """, unsafe_allow_html=True)

def render_menu_tab(menu):
    available_items = [m for m in menu if m.get("available", True)]
    if not available_items:
        st.markdown("<div class='empty-state'>🍽️ The menu is being prepared — check back soon.</div>",
                     unsafe_allow_html=True)
        return

    categories = ["All"] + sorted({m["category"] for m in available_items})
    search_query = st.text_input("🔍 Search menu", placeholder="Search for food or drinks...")
    selected = st.radio("Category", categories, horizontal=True, label_visibility="collapsed")

    items = available_items if selected == "All" else [m for m in available_items if m["category"] == selected]
    if search_query.strip():
        q = search_query.lower()
        items = [m for m in items if q in m["name"].lower() or q in m["category"].lower()]

    if not items:
        st.markdown("<div class='empty-state'>No items found matching your search.</div>", unsafe_allow_html=True)
        return

    cols = st.columns(3)
    for idx, item in enumerate(items):
        with cols[idx % 3]:
            with st.container(border=True):
                if item["image_url"]:
                    st.image(item["image_url"], use_container_width=True)
                else:
                    st.markdown("<div style='height:170px;background:rgba(255,255,255,0.05);border-radius:14px;'></div>",
                                 unsafe_allow_html=True)
                st.markdown(f"""
                    <span class='tag-pill'>{esc(item['category'])}</span>
                    <p class='item-name'>{esc(item['name'])}</p>
                    <p class='item-price'>{S['currency']}{item['price']:,.0f}</p>
                """, unsafe_allow_html=True)
                qc1, qc2 = st.columns([1, 1.4])
                qty = qc1.number_input("Qty", min_value=1, max_value=20, value=1, key=f"qty_{item['id']}",
                                        label_visibility="collapsed")
                if qc2.button("Add to cart", key=f"add_{item['id']}", use_container_width=True):
                    st.session_state.cart[item["id"]] = st.session_state.cart.get(item["id"], 0) + qty
                    st.toast(f"Added {qty}x {item['name']} to cart")


def render_cart_tab(menu):
    if not st.session_state.cart:
        st.markdown("<div class='empty-state'>🛒 Your cart is empty — add something from the Menu tab.</div>",
                     unsafe_allow_html=True)
        return

    menu_by_id = {m["id"]: m for m in menu}
    remove_ids = []
    for item_id, qty in list(st.session_state.cart.items()):
        item = menu_by_id.get(item_id)
        if not item:
            remove_ids.append(item_id)
            continue
        c1, c2, c3, c4 = st.columns([3, 1.2, 1.5, 1])
        c1.write(f"**{item['name']}**")
        new_qty = c2.number_input("Qty", min_value=0, max_value=20, value=qty, key=f"cartqty_{item_id}",
                                   label_visibility="collapsed")
        c3.markdown(f"<span class='mono'>{S['currency']}{item['price']*qty:,.0f}</span>", unsafe_allow_html=True)
        if new_qty != qty:
            if new_qty == 0:
                remove_ids.append(item_id)
            else:
                st.session_state.cart[item_id] = new_qty
            st.rerun()
        if c4.button("Remove", key=f"rm_{item_id}"):
            remove_ids.append(item_id)
            st.rerun()

    for rid in remove_ids:
        st.session_state.cart.pop(rid, None)
    if not st.session_state.cart:
        return

    st.divider()
    subtotal = cart_total_price(menu_by_id)
    delivery_fee_amount = float(S.get("delivery_fee", 0))

    c1, c2, c3 = st.columns([1.5, 1, 1.5])
    cust_name = c1.text_input("Your name")
    cust_phone = c2.text_input("Phone number")
    cust_addr = c3.text_input("Table number or delivery address")

    st.markdown("##### How would you like to pay?")
    pay_choice = st.radio(
        "Payment method", label_visibility="collapsed",
        options=["transfer", "delivery"],
        format_func=lambda v: "💳 I've paid by transfer — upload proof"
        if v == "transfer" else f"🚚 Pay on delivery (+{S['currency']}{delivery_fee_amount:,.0f} surcharge)",
    )

    proof_bytes, proof_name, proof_type = None, None, None
    if pay_choice == "transfer":
        if S.get("show_bank_details") and (S.get("bank_name") or S.get("bank_account_number")):
            st.markdown(f"""
                <div style='border:1px solid var(--border);border-radius:16px;padding:14px 18px;
                            background:rgba(255,255,255,0.03);margin-bottom:10px;'>
                    <div style='color:var(--muted);font-size:0.75rem;letter-spacing:0.06em;
                                text-transform:uppercase;margin-bottom:6px;'>Bank transfer details</div>
                    <div><b>Bank:</b> {esc(S.get('bank_name') or '—')}</div>
                    <div><b>Account name:</b> {esc(S.get('bank_account_name') or '—')}</div>
                    <div><b>Account number:</b> <span class='mono'>{esc(S.get('bank_account_number') or '—')}</span></div>
                </div>
            """, unsafe_allow_html=True)
        if S.get("contact_phone"):
            st.caption(f"📞 Questions about your order? Call/WhatsApp {esc(S['contact_phone'])}")
        st.caption("Send your payment, then upload a screenshot or receipt as proof — staff will confirm it "
                   "before your order starts.")
        upload_mode = st.radio("Add proof", ["Choose from my files", "Take a photo now"],
                                horizontal=True, label_visibility="collapsed")
        if upload_mode == "Choose from my files":
            proof_file = st.file_uploader("Upload screenshot or receipt", type=["png", "jpg", "jpeg", "webp", "heic", "heif", "pdf"])
            if proof_file is not None:
                proof_bytes, proof_name, proof_type = proof_file.getvalue(), proof_file.name, proof_file.type
        else:
            cam = st.camera_input("Take a photo of your receipt or screenshot")
            if cam is not None:
                proof_bytes, proof_name, proof_type = cam.getvalue(), "receipt.jpg", "image/jpeg"
        grand_total = subtotal
    else:
        grand_total = subtotal + delivery_fee_amount
        if S.get("contact_phone"):
            st.caption(f"📞 Questions about your order? Call/WhatsApp {esc(S['contact_phone'])}")

    st.markdown(f"Subtotal: <span class='mono'>{S['currency']}{subtotal:,.0f}</span>", unsafe_allow_html=True)
    if pay_choice == "delivery":
        st.markdown(f"Pay-on-delivery surcharge: <span class='mono'>{S['currency']}{delivery_fee_amount:,.0f}</span>",
                     unsafe_allow_html=True)
    st.markdown(f"### Total: <span class='mono'>{S['currency']}{grand_total:,.0f}</span>", unsafe_allow_html=True)

    if st.button("Place order", type="primary", use_container_width=True):
        if not cust_name.strip() or not cust_addr.strip() or not cust_phone.strip():
            st.error("Enter your name, phone number, and a table number or address.")
        elif pay_choice == "transfer" and proof_bytes is None:
            st.error("Upload or take a photo of your payment proof, or switch to pay on delivery.")
        else:
            line_items = [{"name": menu_by_id[i]["name"], "qty": q, "price": menu_by_id[i]["price"]}
                           for i, q in st.session_state.cart.items() if i in menu_by_id]

            proof_url = None
            if pay_choice == "transfer" and proof_bytes:
                class _Wrapped:
                    def __init__(self, data, name, ftype):
                        self._data, self.name, self.type = data, name, ftype
                    def getvalue(self):
                        return self._data
                proof_url = upload_payment_proof(_Wrapped(proof_bytes, proof_name, proof_type))

            tracking_token = new_tracking_token()
            order = {
                "customer_name": cust_name.strip(),
                "phone_number": cust_phone.strip(),
                "table_or_address": cust_addr.strip(),
                "line_items": line_items,
                "subtotal": subtotal,
                "delivery_fee": delivery_fee_amount if pay_choice == "delivery" else 0,
                "total": grand_total,
                "payment_method": "delivery" if pay_choice == "delivery" else "prepaid",
                "payment_proof_url": proof_url,
                "status": "Processing" if pay_choice == "delivery" else "Pending Review",
                "tracking_token": tracking_token,
            }
            try:
                res = supabase.table("orders").insert(order).execute()
            except Exception:
                # Fallback if the user hasn't run the SQL to add newer columns yet — retry with the
                # older shape so the order still goes through.
                order.pop("tracking_token", None)
                try:
                    res = supabase.table("orders").insert(order).execute()
                except Exception:
                    order["customer_name"] = f"{order['customer_name']} (Phone: {order['phone_number']})"
                    del order["phone_number"]
                    res = supabase.table("orders").insert(order).execute()

            load_orders.clear()

            # res.data can come back empty even on a successful insert if the `orders` table's
            # Row Level Security policy doesn't grant SELECT back to the anon role — in that case
            # fall back to reading the just-inserted row a different way instead of showing "?".
            order_row = res.data[0] if res.data else None
            if not order_row and "tracking_token" in order:
                lookup = (supabase.table("orders").select("*")
                          .eq("customer_name", order["customer_name"])
                          .eq("tracking_token", tracking_token).order("created_at", desc=True)
                          .limit(1).execute())
                order_row = lookup.data[0] if lookup.data else None

            order_id = order_row["id"] if order_row else "?"
            st.session_state.cart = {}
            st.balloons()

            if order_id == "?":
                st.warning(
                    "🎉 Your order was placed, but we couldn't confirm its order number here — this usually "
                    "means the `orders` table's Row Level Security policy doesn't allow reading back a row "
                    "you just inserted. Please contact the restaurant directly with your name and the time "
                    "you ordered. (Restaurant: in Supabase, add a SELECT policy on `orders`, e.g. "
                    "`CREATE POLICY \"anon can read orders\" ON orders FOR SELECT USING (true);`)"
                )
            else:
                base_url = get_current_url() or S.get("site_url")
                track_link = f"{base_url}/?order={order_id}&token={tracking_token}" if base_url else None
                st.success("🎉 Order placed!")
                st.markdown(f"### Your order number: `#{order_id}`")
                st.caption(f"Tracking code: `{tracking_token}` — you'll need both to look up your order.")
                if track_link:
                    st.markdown(f"📦 [Tap here to track your order]({track_link})")
                st.caption("You can also track it anytime under the **Track order** tab using your order "
                           "number and tracking code above.")


def _fetch_order_by_token(order_id: int, token: str):
    try:
        res = (supabase.table("orders").select("*")
               .eq("id", order_id).eq("tracking_token", token).execute())
        return res.data[0] if res.data else None
    except Exception:
        return None


def render_order_status_card(o):
    """Shared render for an order's status — used by both the in-app Track tab and the standalone link."""
    st.markdown(f"**Order #{o['id']}** — {esc(o['customer_name'])}, {esc(o['table_or_address'])}")
    st.write(", ".join(f"{li['qty']}x {li['name']}" for li in o["line_items"]))
    st.markdown(f"Total: <span class='mono'>{S['currency']}{o['total']:,.0f}</span>", unsafe_allow_html=True)

    if o.get("staff_message"):
        st.info(f"💬 Message from the restaurant: {esc(o['staff_message'])}")

    if o["status"] == "Declined":
        st.error("⚠️ Your payment could not be verified. Please contact the restaurant staff directly.")
        return

    step_order = ["Pending Review", "Processing", "Out for Delivery", "Delivered"]
    if o.get("payment_method") == "delivery":
        labels = ["Order confirmed", "Preparing your order", "On its way to you", "Delivered"]
    else:
        labels = ["Reviewing payment", "Preparing your order", "On its way to you", "Delivered"]
    current_idx = step_order.index(o["status"]) if o["status"] in step_order else 0

    cols = st.columns(4)
    for i, (col, label) in enumerate(zip(cols, labels)):
        done = i <= current_idx
        icon = "✅" if done else "⬜"
        color = THEME["neon1"] if i == current_idx else ("#7A9B76" if done else "#9A9AB0")
        col.markdown(f"<div style='text-align:center;color:{color};font-weight:600;'>{icon}<br>"
                     f"<span style='font-size:0.8rem;'>{label}</span></div>", unsafe_allow_html=True)


def render_track_order():
    st.subheader("📦 Track your order")
    st.caption("Enter the order number and tracking code you were given after checkout.")
    c1, c2 = st.columns(2)
    order_num = c1.text_input("Order number", placeholder="e.g. 1042")
    token = c2.text_input("Tracking code", placeholder="e.g. a1b2c3d4")
    bcol1, bcol2 = st.columns([1, 1])
    if bcol1.button("Track order", use_container_width=True):
        if not order_num.strip().isdigit() or not token.strip():
            st.error("Enter a valid order number and its tracking code.")
        else:
            found = _fetch_order_by_token(int(order_num.strip()), token.strip())
            st.session_state["tracked_order_id"] = int(order_num.strip())
            st.session_state["tracked_order_token"] = token.strip()
            if not found:
                st.session_state["tracked_order_id"] = None
                st.error("No order found for that number and tracking code.")

    if st.session_state.get("tracked_order_id") and bcol2.button("🔄 Refresh status", use_container_width=True):
        st.rerun()

    tid = st.session_state.get("tracked_order_id")
    ttoken = st.session_state.get("tracked_order_token")
    if not tid:
        return
    o = _fetch_order_by_token(tid, ttoken)
    if not o:
        st.error("No order found for that number and tracking code.")
        return

    st.divider()
    render_order_status_card(o)


def render_tracking_standalone(order_id: int, token: str):
    """A minimal, dedicated tracking page reached via a direct link (?order=..&token=..).
    Safe to auto-refresh since it has no cart/session state that a reload would wipe."""
    st.markdown(f"## {S['restaurant_name']}")
    st.caption("Order tracking")
    o = _fetch_order_by_token(order_id, token)
    if not o:
        st.error("No order found for that link — the order number or tracking code is wrong.")
        return
    render_order_status_card(o)
    if o["status"] not in ("Delivered", "Declined"):
        st.caption("This page refreshes automatically every 10 seconds.")
        components.html("<script>setTimeout(function(){ window.location.reload(); }, 10000);</script>", height=0)
    else:
        st.button("🔄 Refresh")


def render_customer_view():
    menu = load_menu()

    # Move QR Code out of Sidebar and place at the top of the Customer View
    with st.expander("📲 Scan or Share Menu (QR)"):
        st.caption("Scan or share this — it links straight to this page.")
        auto_url = get_current_url() or S.get("site_url")
        if auto_url:
            qr_bytes = generate_qr_bytes(auto_url)
            qcol1, qcol2, qcol3 = st.columns([2, 1, 2])
            with qcol2:
                st.image(qr_bytes, width=140)  # small, click-to-scan sized — was full-width before
            st.caption(auto_url)
            st.download_button("Download QR", qr_bytes, file_name="menu_qr.png", mime="image/png", use_container_width=True)
        else:
            st.markdown("<div class='empty-state' style='padding:20px;'>QR will appear here automatically.</div>", unsafe_allow_html=True)

    with st.sidebar:
        st.markdown(f"## {S['restaurant_name']}")
        st.caption(S['tagline'])
        st.markdown("### ❓ How ordering works")
        st.markdown("""
        1. Browse **Menu** and add items to your cart.
        2. In **Cart**, upload proof of a transfer, or choose pay on delivery.
        3. Place your order and note your order number.
        4. Check progress anytime in **Track order**.
        """)

    cart_qty = cart_total_qty()
    tab1, tab2, tab3 = st.tabs(["🍽️ Menu", f"🛒 Cart ({cart_qty})" if cart_qty else "🛒 Cart", "📦 Track order"])
    with tab1:
        render_speedometer()
        render_menu_tab(menu)
    with tab2:
        render_cart_tab(menu)
    with tab3:
        render_track_order()


# ==========================================================
# ROUTING
# ==========================================================
_q_order = st.query_params.get("order")
_q_token = st.query_params.get("token")
if _q_order and _q_token and str(_q_order).isdigit():
    # Direct tracking link — short-circuits everything else, safe to auto-refresh
    # since this standalone page has no cart/session state a reload could wipe.
    render_tracking_standalone(int(_q_order), str(_q_token))
    st.stop()

if staff_mode:
    if not S["owner_claimed"]:
        render_owner_setup()
    elif not st.session_state.admin_authenticated:
        render_pin_gate()
    else:
        render_admin_dashboard()
else:
    render_customer_view()