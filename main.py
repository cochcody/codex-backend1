import os
import json
import time
import stripe
import jwt
import requests
from functools import wraps
from flask import Flask, request, jsonify, send_from_directory
from flask_cors import CORS
from werkzeug.utils import secure_filename
from urllib.parse import urljoin

# Accounts/Ownership data access (DB/JSON)
try:
    from .accounts_store import AccountsStore
except Exception:
    # Allow running as a script without package context
    from accounts_store import AccountsStore

# Password hashing
try:
    import bcrypt  # type: ignore
except Exception:
    bcrypt = None  # type: ignore

from typing import Optional, Tuple



# ============================================================
#  CONFIG
# ============================================================
FRONTEND_BASE_URL = "https://codexgames.com"  # adjust if needed
JWT_SECRET = "SUPER_SECRET_KEY_CHANGE_THIS"
JWT_ALGO = "HS256"

ADMIN_EMAIL = "codexgamessupport@gmail.com"
ADMIN_PASSWORD = "Codexgames1828"  # change in real use

# Load keys from Render environment variables
STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY")
STRIPE_PUBLISHABLE_KEY = os.getenv("STRIPE_PUBLISHABLE_KEY")

# You don't have this yet — leave it blank in Render until Stripe approves Connect
STRIPE_CONNECT_CLIENT_ID = os.getenv("STRIPE_CONNECT_CLIENT_ID")

# Load Stripe webhook signing secret from environment (TEST/PROD specific)
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET")

# Set Stripe API key
stripe.api_key = STRIPE_SECRET_KEY

PLATFORM_FEE_PERCENT = 20
ALLOWED_EXTENSIONS = {"zip", "exe"}


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


# ============================================================
#  FILE PATHS
# ============================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
PUBLIC_DIR = os.path.join(BASE_DIR, "public")

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(PUBLIC_DIR, exist_ok=True)
os.makedirs(os.path.join(PUBLIC_DIR, "games"), exist_ok=True)

ACCOUNTS_PATH = os.path.join(DATA_DIR, "accounts.json")
GAMES_PATH = os.path.join(DATA_DIR, "games.json")
PURCHASES_PATH = os.path.join(DATA_DIR, "purchases.json")
MESSAGES_PATH = os.path.join(DATA_DIR, "messages.json")
UPLOADS_PATH = os.path.join(DATA_DIR, "uploads.json")
DEV_APPS_PATH = os.path.join(DATA_DIR, "developer_applications.json")
PAYOUTS_PATH = os.path.join(DATA_DIR, "payouts.json")
DEFAULT_PAYOUTS = {"payouts": []}

DEFAULT_ACCOUNTS = {"users": []}
DEFAULT_GAMES = {"games": []}
DEFAULT_PURCHASES = {"purchases": []}
DEFAULT_MESSAGES = {"messages": []}
DEFAULT_UPLOADS = {"uploads": []}
DEFAULT_DEV_APPS = {"applications": []}

# ============================================================
#  JSONBIN CONFIG (DEVELOPER APPLICATIONS ONLY)
#  Now loaded from environment to allow separate PROD/TEST buckets.
#  Expected env vars (set per environment):
#    - JSONBIN_URL
#    - JSONBIN_KEY (master key)
# ============================================================

JSONBIN_URL = os.getenv("JSONBIN_URL")
JSONBIN_KEY = os.getenv("JSONBIN_KEY")


def load_dev_apps():
    headers = {"X-Master-Key": JSONBIN_KEY}
    r = requests.get(JSONBIN_URL, headers=headers)
    r.raise_for_status()
    data = r.json()
    record = data.get("record") or {}
    apps = record.get("applications")
    if not isinstance(apps, list):
        apps = []
    return apps


def save_dev_apps(apps):
    headers = {"X-Master-Key": JSONBIN_KEY}
    body = {"applications": apps}
    r = requests.put(JSONBIN_URL, json=body, headers=headers)
    r.raise_for_status()


# ============================================================
#  JSON HELPERS (LOCAL FILES FOR EVERYTHING ELSE)
# ============================================================

def load_json(path, default):
    if not os.path.exists(path):
        save_json(path, default)
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"Error saving JSON to {path}: {e}")



# ============================================================
#  AUTO‑CREATE ADMIN ACCOUNT
# ============================================================

def ensure_admin_account():
    accounts = load_json(ACCOUNTS_PATH, DEFAULT_ACCOUNTS)

    if "users" not in accounts or not isinstance(accounts["users"], list):
        accounts["users"] = []

    existing = next((u for u in accounts["users"] if u.get("email") == ADMIN_EMAIL), None)
    if not existing:
        admin_user = {
            "email": ADMIN_EMAIL,
            "password": ADMIN_PASSWORD,
            "role": "admin",
            "gamertag": "CodeXAdmin",
            "status": "active",
            "owned_games": [],
            "company": "Code‑X"
        }
        accounts["users"].append(admin_user)
        save_json(ACCOUNTS_PATH, accounts)
    else:
        changed = False
        if "status" not in existing:
            existing["status"] = "active"
            changed = True
        if "gamertag" not in existing:
            existing["gamertag"] = "CodeXAdmin"
            changed = True
        if changed:
            save_json(ACCOUNTS_PATH, accounts)


ensure_admin_account()


# ============================================================
#  JWT HELPERS
# ============================================================

def create_token(user):
    payload = {
        "email": user["email"],
        "role": user.get("role", "player"),
        "gamertag": user.get("gamertag"),
        "exp": time.time() + 60 * 60 * 24 * 7
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)


def decode_token(token):
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
    except Exception:
        return None


def get_user_from_token():
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    token = auth.split(" ")[1]
    return decode_token(token)


# ============================================================
#  ROLE DECORATORS
# ============================================================

def require_auth(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = get_user_from_token()
        if not user:
            return jsonify({"error": "Unauthorized"}), 401
        request.user = user
        return f(*args, **kwargs)
    return wrapper


def require_admin(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = get_user_from_token()
        if not user or user.get("role") != "admin":
            return jsonify({"error": "Admin only"}), 403
        request.user = user
        return f(*args, **kwargs)
    return wrapper


def require_developer(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = get_user_from_token()
        if not user or user.get("role") != "developer":
            return jsonify({"error": "Developer only"}), 403
        request.user = user
        return f(*args, **kwargs)
    return wrapper


# ============================================================
#  FLASK APP
# ============================================================

app = Flask(__name__)
CORS(app)

# Initialize accounts/ownership store (DB or JSON fallback)
# Use a function so tests that modify ACCOUNTS_PATH see the new file

def get_store():
    return AccountsStore.from_env(ACCOUNTS_PATH)

# Password hashing helpers
_DEF_ROUNDS = 12

def _hash_password(plain: str) -> str:
    if bcrypt is None:
        # Fallback (should not be used in PROD): store plaintext
        return plain
    salt = bcrypt.gensalt(rounds=_DEF_ROUNDS)
    return bcrypt.hashpw(plain.encode('utf-8'), salt).decode('utf-8')


def _verify_password(plain: str, hashed: str, legacy_plain: Optional[str] = None) -> Tuple[bool, bool]:
    """
    Returns (ok, migrated_needed). If legacy_plain is provided and matches, signals migration.
    """
    if hashed:
        if bcrypt is None:
            return (plain == hashed, False)
        try:
            ok = bcrypt.checkpw(plain.encode('utf-8'), hashed.encode('utf-8'))
            return (ok, False)
        except Exception:
            return (False, False)
    # Legacy plaintext comparison
    if legacy_plain is not None and plain == legacy_plain:
        return (True, True)
    return (False, False)


# ============================================================
#  AUTH
# ============================================================

@app.post("/api/auth/create")
def create_account():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = (data.get("email") or "").lower().strip()
    password = data.get("password")
    gamertag = (data.get("gamertag") or "").strip()
    role = "player"

    if not email or not password or not gamertag:
        return jsonify({"success": False, "message": "Email, password, and gamertag required"}), 400

    # Uniqueness checks
    store = get_store()
    existing = store.get_user(email)
    if existing:
        return jsonify({"success": False, "message": "Account exists"}), 400
    # Gamertag unique (case-insensitive)
    for u in store.list_users():
        if (u.get("gamertag") or "").lower() == gamertag.lower():
            return jsonify({"success": False, "message": "Gamertag already taken"}), 400

    if email == ADMIN_EMAIL:
        role = "admin"

    password_hash = _hash_password(password)
    user = {
        "email": email,
        "password": None,  # replace plaintext with hash only
        "password_hash": password_hash,
        "role": role,
        "gamertag": gamertag,
        "status": "active",
        "owned_games": []
    }

    store.create_user(user)

    token = create_token(user)
    return jsonify({"success": True, "token": token})


@app.post("/api/auth/login")
def login():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = (data.get("email") or "").lower().strip()
    password = data.get("password")

    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "Invalid login"}), 401

    ok, needs_migration = _verify_password(password or "", user.get("password_hash") or "", legacy_plain=user.get("password"))
    if not ok:
        return jsonify({"success": False, "message": "Invalid login"}), 401

    # Migrate legacy plaintext to hashed on successful login
    if needs_migration:
        try:
            store.update_user_fields(email, {"password_hash": _hash_password(password), "password": None})
            user = store.get_user(email) or user
        except Exception:
            pass

    # Ensure defaults
    updates = {}
    if not user.get("status"):
        updates["status"] = "active"
    if not user.get("gamertag"):
        updates["gamertag"] = email.split("@")[0]
    if updates:
        store.update_user_fields(email, updates)
        user = store.get_user(email) or user

    token = create_token(user)
    return jsonify({
        "success": True,
        "token": token,
        "user": {
            "email": user.get("email"),
            "role": user.get("role", "player"),
            "gamertag": user.get("gamertag"),
            "status": user.get("status", "active"),
            "company": user.get("company"),
            "owned_games": user.get("owned_games", [])
        }
    })


@app.get("/api/auth/me")
@require_auth
def auth_me():
    return jsonify(request.user)


# ============================================================
#  DEVELOPER VERIFICATION (NOW USING JSONBIN)
# ============================================================
@app.post("/api/dev/apply")
@require_auth
def apply_developer():
    print("HIT /api/dev/apply")

    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = request.user["email"]
    company = (data.get("company") or "").strip()
    website = (data.get("website") or "").strip()
    description = (data.get("description") or "").strip()

    if not company:
        return jsonify({"success": False, "message": "Company name required"}), 400

    apps = load_dev_apps()

    existing = next((a for a in apps if a.get("email") == email and a.get("status") == "pending"), None)
    if existing:
        return jsonify({"success": False, "message": "Application already pending"}), 400

    apps.append({
        "email": email,
        "company": company,
        "website": website,
        "description": description,
        "status": "pending",
        "timestamp": int(time.time())
    })

    save_dev_apps(apps)

    return jsonify({"success": True, "message": "Application submitted"})

@app.get("/api/admin/dev-applications")
@require_admin
def admin_dev_apps():
    apps = load_dev_apps()
    return jsonify({"applications": apps})

@app.post("/api/admin/dev-approve")
@require_admin
def admin_dev_approve():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    apps = load_dev_apps()
    accounts = load_json(ACCOUNTS_PATH, DEFAULT_ACCOUNTS)

    app_entry = next((a for a in apps if a.get("email") == email), None)
    user = next((u for u in accounts.get("users", []) if u.get("email") == email), None)

    if not app_entry or not user:
        return jsonify({"success": False, "message": "Application or user not found"}), 404

    app_entry["status"] = "approved"
    user["role"] = "developer"
    user["company"] = app_entry.get("company")

    save_dev_apps(apps)
    save_json(ACCOUNTS_PATH, accounts)

    return jsonify({"success": True})

@app.post("/api/admin/dev-reject")
@require_admin
def admin_dev_reject():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    apps = load_dev_apps()
    apps = [a for a in apps if a.get("email") != email]

    save_dev_apps(apps)

    return jsonify({"success": True})




@app.post("/api/dev/stripe/create-account-link")
@require_developer
def dev_stripe_create_account_link():
    try:
        email = request.user["email"]
        store = get_store()
        user = store.get_user(email)
        if not user:
            return jsonify({"success": False, "message": "User not found"}), 404

        acct_id = user.get("stripe_account_id")
        if not acct_id:
            acct = stripe.Account.create(
                type="express",
                email=email,
                capabilities={
                    "transfers": {"requested": True}
                }
            )
            acct_id = acct.id
            store.update_user_fields(email, {"stripe_account_id": acct_id})

        link = stripe.AccountLink.create(
            account=acct_id,
            refresh_url="https://frontend-xmfo.onrender.com/dashboard/dev.html",
            return_url="https://frontend-xmfo.onrender.com/dashboard/dev.html",
            type="account_onboarding"
        )

        return jsonify({"success": True, "url": link.url})

    except Exception as e:
        print("Stripe error:", e)
        return jsonify({"success": False, "message": str(e)}), 500





@app.get("/api/admin/developers")
@require_admin
def admin_developers():
    accounts = load_json(ACCOUNTS_PATH, DEFAULT_ACCOUNTS)
    devs = [
        {
            "email": u["email"],
            "gamertag": u.get("gamertag"),
            "company": u.get("company", "Unknown")
        }
        for u in accounts.get("users", [])
        if u.get("role") == "developer"
    ]
    return jsonify({"developers": devs})


# ============================================================
#  STORE + OWNED + PURCHASE + STORE MANAGEMENT (ADMIN)
# ============================================================

@app.get("/api/store")
def store():
    games_data = load_json(GAMES_PATH, DEFAULT_GAMES)
    base_games = games_data.get("games", [])

    # Normalize games from games.json and derive ownership from trusted backend fields
    normalized_base = []
    for g in base_games:
        # Use existing id if present; otherwise fall back to stable 'folder' (or name)
        gid = g.get("id") or g.get("folder") or g.get("name")
        ng = dict(g)
        ng["id"] = gid
        # Ensure folder is present in payload if missing
        if not ng.get("folder") and g.get("name"):
            ng["folder"] = g.get("name").replace(" ", "")
        # Determine ownership: Code-X owned if no developer fields are present
        is_codex = not (ng.get("developer_email") or ng.get("developer_stripe_account"))
        ng["owned_by_codex"] = is_codex
        normalized_base.append(ng)

    uploads_data = load_json(UPLOADS_PATH, DEFAULT_UPLOADS)
    uploads = uploads_data.get("uploads", [])

    approved_uploads = [
        u for u in uploads
        if u.get("status") == "approved"
    ]

    upload_games = []
    for u in approved_uploads:
        upload_games.append({
            "id": u["id"],
            "name": u["name"],
            "price": u["price"],
            "description": u.get("description", "No description provided."),
            "download": u["download"],
            "folder": u["folder"],
            "image": f"/public/images/{u['image']}" if u.get("image") else None
        })

    all_games = normalized_base + upload_games

    visible_games = [
        g for g in all_games
        if not g.get("hidden", False)
    ]

    return jsonify({"games": visible_games})


@app.post("/api/purchase")
def purchase():
    return jsonify({
        "success": False,
        "message": "Direct ownership grants are disabled. Complete purchases through Stripe Checkout."
    }), 403

@app.get("/api/owned/<email>")
def get_owned_games(email):
    store = get_store()
    owned = store.get_owned_games(email)
    if owned is None:
        return jsonify({"success": False, "message": "User not found"}), 404
    # Your launcher expects "owned", NOT "owned_games"
    return jsonify({"success": True, "owned": owned})



@app.get("/api/admin/store/games")
@require_admin
def admin_store_games():
    games = load_json(GAMES_PATH, DEFAULT_GAMES)
    return jsonify(games)


@app.put("/api/admin/store/update/<game_id>")
@require_admin
def admin_update_game(game_id):
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"error": "Invalid JSON"}), 400

    games = load_json(GAMES_PATH, DEFAULT_GAMES)
    game_list = games.get("games", [])

    game = next((g for g in game_list if g.get("id") == game_id), None)
    if not game:
        return jsonify({"error": "Game not found"}), 404

    if "name" in data:
        game["name"] = data["name"]

    if "price" in data:
        try:
            game["price"] = float(data["price"])
        except:
            return jsonify({"error": "Invalid price"}), 400

    if "description" in data:
        game["description"] = data["description"]

    save_json(GAMES_PATH, games)

    return jsonify({"success": True, "updated": game})


@app.post("/api/admin/store/feature/<game_id>")
@require_admin
def admin_feature_game(game_id):
    games = load_json(GAMES_PATH, DEFAULT_GAMES)
    game_list = games.get("games", [])

    game = next((g for g in game_list if g["id"] == game_id), None)
    if not game:
        return jsonify({"error": "Game not found"}), 404

    game["featured"] = not game.get("featured", False)

    save_json(GAMES_PATH, games)
    return jsonify({"success": True, "featured": game["featured"]})


@app.post("/api/admin/store/hide/<game_id>")
@require_admin
def admin_hide_game(game_id):
    games = load_json(GAMES_PATH, DEFAULT_GAMES)
    game_list = games.get("games", [])

    game = next((g for g in game_list if g["id"] == game_id), None)
    if not game:
        return jsonify({"error": "Game not found"}), 404

    game["hidden"] = not game.get("hidden", False)

    save_json(GAMES_PATH, games)
    return jsonify({"success": True, "hidden": game["hidden"]})

# ============================================================
#  STRIPE CHECKOUT + WEBHOOK
# ============================================================

@app.post("/create-checkout-session")
def create_checkout_session():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"error": "Invalid JSON"}), 400

    email = data.get("email")
    game_id = data.get("game_id")

    if not email or not game_id:
        return jsonify({"error": "email and game_id are required"}), 400

    # Build a unified game catalog with normalized IDs (covers base games and approved uploads)
    games_data = load_json(GAMES_PATH, DEFAULT_GAMES)
    base_games = games_data.get("games", [])

    normalized_base = []
    for g in base_games:
        gid = g.get("id") or g.get("folder") or g.get("name")
        ng = dict(g)
        ng["id"] = gid
        # Determine ownership: Code-X owned if no developer fields are present
        is_codex = not (ng.get("developer_email") or ng.get("developer_stripe_account"))
        ng["owned_by_codex"] = is_codex
        normalized_base.append(ng)

    uploads_data = load_json(UPLOADS_PATH, DEFAULT_UPLOADS)
    uploads = uploads_data.get("uploads", [])
    approved_uploads = [u for u in uploads if u.get("status") == "approved"]
    upload_games = [{
        "id": u["id"],
        "name": u["name"],
        "price": u["price"],
        "description": u.get("description", "No description provided."),
        "download": u["download"],
        "folder": u.get("folder"),
        "developer_stripe_account": u.get("developer_stripe_account"),
        "developer_email": u.get("developer_email")
    } for u in approved_uploads]

    all_games = normalized_base + upload_games

    # Try to find by id; also allow folder/name as legacy identifiers
    game = next((g for g in all_games if str(g.get("id")) == str(game_id) or str(g.get("folder")) == str(game_id) or str(g.get("name")) == str(game_id)), None)
    if not game:
        return jsonify({"error": "Game not found"}), 404

    try:
        price = float(game.get("price", 0))
    except:
        return jsonify({"error": "Invalid game price"}), 400

    price_cents = int(price * 100)
    platform_fee_cents = int(price_cents * (PLATFORM_FEE_PERCENT / 100.0))

    # Determine payment path based on trusted backend ownership flag
    is_codex_owned = bool(game.get("owned_by_codex"))

    try:
        if is_codex_owned:
            # Path 1: Code-X owned games — standard Checkout on platform account (no Connect transfer)
            session = stripe.checkout.Session.create(
                mode="payment",
                payment_method_types=["card"],
                line_items=[{
                    "price_data": {
                        "currency": "usd",
                        "product_data": {"name": game["name"]},
                        "unit_amount": price_cents
                    },
                    "quantity": 1
                }],
                success_url="https://codexgames.com/success",
                cancel_url="https://codexgames.com/cancel",
                metadata={
                    "email": email,
                    # Normalize to canonical ID in metadata
                    "game_id": str(game.get("id"))
                }
            )
        else:
            # Path 2: Third-party developer games — Stripe Connect with platform fee and transfer
            dev_stripe = game.get("developer_stripe_account")
            if not dev_stripe:
                return jsonify({"error": "Developer has no Stripe account connected"}), 400

            session = stripe.checkout.Session.create(
                mode="payment",
                payment_method_types=["card"],
                line_items=[{
                    "price_data": {
                        "currency": "usd",
                        "product_data": {"name": game["name"]},
                        "unit_amount": price_cents
                    },
                    "quantity": 1
                }],
                success_url="https://codexgames.com/success",
                cancel_url="https://codexgames.com/cancel",
                payment_intent_data={
                    "application_fee_amount": platform_fee_cents,
                    "transfer_data": {
                        "destination": dev_stripe
                    }
                },
                metadata={
                    "email": email,
                    # Normalize to canonical ID in metadata
                    "game_id": str(game.get("id"))
                }
            )
        return jsonify({"url": session.url})
    except Exception as e:
        print("Stripe error:", e)
        return jsonify({"error": "Stripe session failed"}), 400


@app.post("/stripe-webhook")
def stripe_webhook():
    payload = request.data
    sig_header = request.headers.get("Stripe-Signature")

    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, STRIPE_WEBHOOK_SECRET
        )
    except Exception as e:
        print("Webhook signature error:", e)
        return "Invalid signature", 400

    if event["type"] == "checkout.session.completed":
        session = event["data"]["object"]
        email = session["metadata"].get("email")
        game_id = session["metadata"].get("game_id")

        if email and game_id:
            try:
                store = get_store()
                # Only append if user exists
                if store.get_user(email):
                    store.append_owned_game(email, game_id)
            except Exception as _e:
                print("Ownership grant error:", _e)

        try:
            amount_total = session.get("amount_total") or 0
            payment_intent_id = session.get("payment_intent")

            pi = stripe.PaymentIntent.retrieve(payment_intent_id)
            app_fee = pi.get("application_fee_amount") or 0
            dev_amount = amount_total - app_fee

            # Build a unified game catalog (base + approved uploads) to resolve ownership/developer
            games_data = load_json(GAMES_PATH, DEFAULT_GAMES)
            base_games = games_data.get("games", [])
            normalized_base = []
            for g in base_games:
                gid = g.get("id") or g.get("folder") or g.get("name")
                ng = dict(g)
                ng["id"] = gid
                # Determine ownership: Code-X owned if no developer fields are present
                is_codex = not (ng.get("developer_email") or ng.get("developer_stripe_account"))
                ng["owned_by_codex"] = is_codex
                normalized_base.append(ng)

            uploads_data = load_json(UPLOADS_PATH, DEFAULT_UPLOADS)
            uploads = uploads_data.get("uploads", [])
            approved_uploads = [u for u in uploads if u.get("status") == "approved"]
            upload_games = [{
                "id": u["id"],
                "name": u["name"],
                "price": u["price"],
                "description": u.get("description", "No description provided."),
                "download": u["download"],
                "folder": u.get("folder"),
                "developer_stripe_account": u.get("developer_stripe_account"),
                "developer_email": u.get("developer_email")
            } for u in approved_uploads]

            all_games = normalized_base + upload_games
            game = next((g for g in all_games if str(g.get("id")) == str(game_id) or str(g.get("folder")) == str(game_id) or str(g.get("name")) == str(game_id)), None)

            is_codex_owned = bool(game.get("owned_by_codex")) if game else False
            dev_email = game.get("developer_email") if game else None
            dev_stripe = game.get("developer_stripe_account") if game else None

            # Only log developer payout entries for third-party developer games
            if not is_codex_owned and dev_stripe:
                payouts = load_json(PAYOUTS_PATH, DEFAULT_PAYOUTS)
                payouts.setdefault("payouts", [])

                # Idempotency check: avoid duplicate payout logs on webhook retries
                already_logged = any(
                    isinstance(p, dict) and p.get("payment_intent_id") == payment_intent_id
                    for p in payouts.get("payouts", [])
                )

                if not already_logged:
                    payouts["payouts"].append({
                        "payment_intent_id": payment_intent_id,
                        "game_id": game_id,
                        "buyer_email": email,
                        "developer_email": dev_email,
                        "amount_total_cents": amount_total,
                        "platform_fee_cents": app_fee,
                        "developer_amount_cents": dev_amount,
                        "timestamp": int(time.time())
                    })
                    save_json(PAYOUTS_PATH, payouts)
        except Exception as e:
            print("Error logging payout:", e)

    return "", 200

#--------------
# STRIPE CONNECT
#--------------

#---------------
# Stripe payout
#----------------
@app.get("/api/dev/payouts")
@require_developer
def dev_payouts():
    email = request.user["email"]
    payouts = load_json(PAYOUTS_PATH, DEFAULT_PAYOUTS)
    dev_payouts = [
        p for p in payouts.get("payouts", [])
        if p.get("developer_email") == email
    ]
    return jsonify({"success": True, "payouts": dev_payouts})


# ============================================================
#  DEVELOPER UPLOAD (REAL FILE + METADATA)
# ============================================================

@app.post("/api/dev/upload")
@require_developer
def dev_upload():
    try:
        data = request.form.to_dict()
    except Exception:
        return jsonify({
            "success": False,
            "message": "Invalid form data"
        }), 400

    file = request.files.get("build")
    image = request.files.get("image")

    required = ["id", "name", "price"]

    missing = [f for f in required if not data.get(f)]

    if missing:
        return jsonify({
            "success": False,
            "message": f"Missing fields: {', '.join(missing)}"
        }), 400

    if not file or file.filename == "":
        return jsonify({
            "success": False,
            "message": "Build file is required."
        }), 400

    if not allowed_file(file.filename):
        return jsonify({
            "success": False,
            "message": "Invalid file type. Use ZIP or EXE."
        }), 400

    filename = secure_filename(file.filename)

    folder_name = data.get("folder") or data["id"]

    game_dir = os.path.join(PUBLIC_DIR, "games", folder_name)

    try:
        os.makedirs(game_dir, exist_ok=True)
    except Exception as e:
        return jsonify({
            "success": False,
            "message": f"Could not create game folder: {e}"
        }), 500

    file_path = os.path.join(game_dir, filename)

    try:
        file.save(file_path)
    except Exception as e:
        return jsonify({
            "success": False,
            "message": f"Could not save file: {e}"
        }), 500

    image_filename = None

    if image and image.filename:
        try:
            images_dir = os.path.join(PUBLIC_DIR, "images")
            os.makedirs(images_dir, exist_ok=True)

            image_filename = secure_filename(image.filename)

            image_path = os.path.join(
                images_dir,
                image_filename
            )

            image.save(image_path)

        except Exception as e:
            return jsonify({
                "success": False,
                "message": f"Could not save cover image: {e}"
            }), 500

    download_path = f"/public/games/{folder_name}/{filename}"

    upload = {
        "id": data["id"],
        "name": data["name"],
        "price": data["price"],
        "developer_account": data.get("developer_account"),
        "folder": folder_name,
        "download": download_path,
        "image": image_filename,
        "developer_email": request.user["email"],
        "status": "pending",
        "timestamp": int(time.time())
    }

    uploads = load_json(
        UPLOADS_PATH,
        DEFAULT_UPLOADS
    )

    uploads.setdefault("uploads", [])
    uploads["uploads"].append(upload)

    save_json(
        UPLOADS_PATH,
        uploads
    )

    return jsonify({"success": True})


@app.get("/api/admin/uploads")
@require_admin
def admin_get_uploads():
    uploads = load_json(UPLOADS_PATH, DEFAULT_UPLOADS)
    # uploads.json looks like: { "uploads": [ ... ] }
    return jsonify({ "uploads": uploads.get("uploads", []) })


# ============================================================
#  ADMIN ROUTE: APPROVE UPLOAD
# ============================================================

@app.post("/api/admin/approve")
@require_admin
def admin_approve():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"error": "Invalid JSON"}), 400

    upload_id = data.get("upload_id")

    if not upload_id:
        return jsonify({"error": "upload_id required"}), 400

    uploads = load_json(UPLOADS_PATH, DEFAULT_UPLOADS)
    games = load_json(GAMES_PATH, DEFAULT_GAMES)

    upload = next(
        (
            u for u in uploads.get("uploads", [])
            if u.get("id") == upload_id
        ),
        None
    )

    if not upload:
        return jsonify({"error": "Upload not found"}), 404

    dev_email = upload.get("developer_email") or "unknown"

    accounts = load_json(
        ACCOUNTS_PATH,
        DEFAULT_ACCOUNTS
    )

    developer = next(
        (
            u for u in accounts.get("users", [])
            if u.get("email") == dev_email
        ),
        None
    )

    dev_stripe = None

    if developer:
        dev_stripe = developer.get("stripe_account_id")

    games.setdefault("games", [])

    # Prevent duplicate approvals
    existing = next(
        (
            g for g in games.get("games", [])
            if g.get("id") == upload["id"]
        ),
        None
    )

    if existing:
        return jsonify({
            "success": False,
            "message": "Game already approved."
        }), 400

    games["games"].append({
        "id": upload["id"],
        "name": upload["name"],
        "price": float(upload.get("price", 0)),
        "developer_email": dev_email,
        "developer_stripe_account": dev_stripe,
        "folder": upload["folder"],
        "download": upload["download"],
        "image": upload.get("image"),
        "hidden": False,
        "featured": False
    })

    # Remove game from approval queue
    uploads["uploads"] = [
        u for u in uploads["uploads"]
        if u.get("id") != upload_id
    ]

    save_json(GAMES_PATH, games)
    save_json(UPLOADS_PATH, uploads)

    return jsonify({
        "success": True,
        "message": "Game approved successfully."
    })

# ============================================================
#  ADMIN ROUTE: REJECT UPLOAD
# ============================================================

@app.post("/api/admin/reject")
@require_admin
def admin_reject():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"error": "Invalid JSON"}), 400

    upload_id = data.get("upload_id")
    if not upload_id:
        return jsonify({"error": "upload_id required"}), 400

    uploads = load_json(UPLOADS_PATH, DEFAULT_UPLOADS)

    upload_list = uploads.get("uploads", [])
    upload = next((u for u in upload_list if u.get("id") == upload_id), None)

    if not upload:
        return jsonify({"error": "Upload not found"}), 404

    # Mark as rejected
    upload["status"] = "rejected"

    save_json(UPLOADS_PATH, uploads)

    return jsonify({"success": True})




@app.get("/api/admin/analytics")
@require_admin
def admin_analytics():
    accounts = load_json(ACCOUNTS_PATH, DEFAULT_ACCOUNTS)
    games = load_json(GAMES_PATH, DEFAULT_GAMES)
    purchases = load_json(PURCHASES_PATH, DEFAULT_PURCHASES)
    payouts = load_json(PAYOUTS_PATH, DEFAULT_PAYOUTS)

    users = accounts.get("users", [])
    total_users = len(users)
    total_devs = len([u for u in users if u.get("role") == "developer"])
    total_games = len(games.get("games", []))
    total_sales = len(payouts.get("payouts", []))

    total_revenue = sum(p.get("amount_total_cents", 0) for p in payouts.get("payouts", []))

    return jsonify({
        "total_users": total_users,
        "total_developers": total_devs,
        "total_games": total_games,
        "total_sales": total_sales,
        "total_revenue_cents": total_revenue
    })


# ============================================================
#  ADMIN USER MANAGEMENT
# ============================================================

@app.get("/api/admin/users")
@require_admin
def admin_get_users():
    store = get_store()
    users = store.list_users()
    # Ensure defaults without mutating on read
    result = []
    for u in users:
        result.append({
            "email": u.get("email"),
            "gamertag": u.get("gamertag") or (u.get("email") or "").split("@")[0],
            "role": u.get("role", "player"),
            "status": u.get("status", "active"),
            "company": u.get("company"),
            "owned_games": (u.get("owned_games") or [])
        })
    return jsonify({"users": result})


@app.get("/api/admin/user/<email>")
@require_admin
def admin_get_user(email):
    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404
    result = {
        "email": user.get("email"),
        "gamertag": user.get("gamertag") or (user.get("email") or "").split("@")[0],
        "role": user.get("role", "player"),
        "status": user.get("status", "active"),
        "company": user.get("company"),
        "owned_games": user.get("owned_games", [])
    }
    return jsonify(result)


def _find_user_by_email(email):
    store = get_store()
    user = store.get_user(email)
    return None, None, user


@app.post("/api/admin/user/promote")
@require_admin
def admin_user_promote():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404

    role = user.get("role", "player")
    new_role = role
    if role == "player":
        new_role = "developer"
    elif role == "developer":
        new_role = "admin"

    if new_role != role:
        store.update_user_fields(email, {"role": new_role})

    return jsonify({"success": True})


@app.post("/api/admin/user/demote")
@require_admin
def admin_user_demote():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404

    role = user.get("role", "player")
    new_role = role
    if role == "admin":
        new_role = "developer"
    elif role == "developer":
        new_role = "player"

    if new_role != role:
        store.update_user_fields(email, {"role": new_role})
    return jsonify({"success": True})


@app.post("/api/admin/user/suspend")
@require_admin
def admin_user_suspend():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404

    store.update_user_fields(email, {"status": "suspended"})
    return jsonify({"success": True})


@app.post("/api/admin/user/unsuspend")
@require_admin
def admin_user_unsuspend():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404

    store.update_user_fields(email, {"status": "active"})
    return jsonify({"success": True})


@app.post("/api/admin/user/ban")
@require_admin
def admin_user_ban():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    store = get_store()
    user = store.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404

    store.update_user_fields(email, {"status": "banned"})
    return jsonify({"success": True})


@app.post("/api/admin/user/unban")
@require_admin
def admin_user_unban():
    try:
        data = request.get_json(force=True)
    except Exception:
        return jsonify({"success": False, "message": "Invalid JSON"}), 400

    email = data.get("email")
    if not email:
        return jsonify({"success": False, "message": "email required"}), 400

    accounts, users, user = _find_user_by_email(email)
    if not user:
        return jsonify({"success": False, "message": "User not found"}), 404

    user["status"] = "active"
    save_json(ACCOUNTS_PATH, accounts)
    return jsonify({"success": True})
#----------------------
# Developer Analytics
#-----------------------
@app.get("/api/admin/revenue-by-game")
@require_admin
def admin_revenue_by_game():
    payouts = load_json(PAYOUTS_PATH, DEFAULT_PAYOUTS)
    by_game = {}
    for p in payouts.get("payouts", []):
        gid = p.get("game_id")
        if not gid:
            continue
        if gid not in by_game:
            by_game[gid] = {
                "game_id": gid,
                "total_amount_cents": 0,
                "platform_fee_cents": 0,
                "developer_amount_cents": 0,
                "sales": 0
            }
        by_game[gid]["total_amount_cents"] += p.get("amount_total_cents", 0)
        by_game[gid]["platform_fee_cents"] += p.get("platform_fee_cents", 0)
        by_game[gid]["developer_amount_cents"] += p.get("developer_amount_cents", 0)
        by_game[gid]["sales"] += 1
    return jsonify({"games": list(by_game.values())})




# ============================================================
#  STATIC FILES
# ============================================================

@app.get("/public/<path:filename>")
def public_files(filename):
    return send_from_directory(PUBLIC_DIR, filename)


# ============================================================
#  RUN
# ============================================================

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=3000)


# ============================================================
#  DB HEALTH CHECK (PROD-ONLY UTILITY)
#  Reports storage type (json/postgres) and a safe connectivity probe.
#  Does NOT expose credentials or modify data.
#  This uses the same store selection as auth/ownership via get_store().
# ============================================================

@app.get("/api/db/health")
def db_health():
    try:
        store = get_store()
        storage_type = "postgres" if store.__class__.__name__ == "PgStore" else "json"
        database_connected = False

        if storage_type == "postgres":
            try:
                # Prefer a lightweight, read-only probe
                import psycopg  # type: ignore
                db_url = os.getenv("DATABASE_URL")
                if db_url:
                    with psycopg.connect(db_url, connect_timeout=5) as conn:
                        with conn.cursor() as cur:
                            cur.execute("SELECT 1;")
                            _ = cur.fetchone()
                    database_connected = True
            except Exception:
                database_connected = False

        return jsonify({
            "storage_type": storage_type,
            "database_connected": database_connected
        })
    except Exception:
        # If anything unexpected happens, fail closed without leaking details
        return jsonify({
            "storage_type": "unknown",
            "database_connected": False
        }), 500
