import os
import json
from typing import Optional, Dict, Any, List, Tuple

try:
    import psycopg
except Exception:  # psycopg may be unavailable in some local dev contexts
    psycopg = None  # type: ignore


class AccountsStore:
    """Factory and common interface for accounts/ownership persistence."""

    @staticmethod
    def from_env(accounts_path: str) -> "BaseStore":
        use_db = os.getenv("USE_DB_ACCOUNTS", "false").lower() in ("1", "true", "yes")
        db_url = os.getenv("DATABASE_URL")
        if use_db:
            if psycopg is None:
                raise RuntimeError("USE_DB_ACCOUNTS=true but psycopg is not installed")
            if not db_url:
                raise RuntimeError("USE_DB_ACCOUNTS=true but DATABASE_URL is not set")
            return PgStore(db_url)
        return JSONStore(accounts_path)


class BaseStore:
    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        raise NotImplementedError

    def create_user(self, user: Dict[str, Any]) -> None:
        raise NotImplementedError

    def update_user_fields(self, email: str, fields: Dict[str, Any]) -> None:
        raise NotImplementedError

    def append_owned_game(self, email: str, game_id: str) -> None:
        raise NotImplementedError

    def get_owned_games(self, email: str) -> Optional[List[str]]:
        raise NotImplementedError

    def list_users(self) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def list_developers(self) -> List[Dict[str, Any]]:
        raise NotImplementedError


class JSONStore(BaseStore):
    def __init__(self, accounts_path: str) -> None:
        self.accounts_path = accounts_path

    def _load(self) -> Dict[str, Any]:
        if not os.path.exists(self.accounts_path):
            return {"users": []}
        try:
            with open(self.accounts_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"users": []}

    def _save(self, data: Dict[str, Any]) -> None:
        os.makedirs(os.path.dirname(self.accounts_path), exist_ok=True)
        with open(self.accounts_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)

    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        data = self._load()
        users = data.get("users", [])
        return next((u for u in users if (u.get("email") or "").lower() == email.lower()), None)

    def create_user(self, user: Dict[str, Any]) -> None:
        data = self._load()
        data.setdefault("users", [])
        data["users"].append(user)
        self._save(data)

    def update_user_fields(self, email: str, fields: Dict[str, Any]) -> None:
        data = self._load()
        users = data.get("users", [])
        for u in users:
            if (u.get("email") or "").lower() == email.lower():
                u.update(fields)
                break
        self._save(data)

    def append_owned_game(self, email: str, game_id: str) -> None:
        data = self._load()
        users = data.get("users", [])
        for u in users:
            if (u.get("email") or "").lower() == email.lower():
                if not isinstance(u.get("owned_games"), list):
                    u["owned_games"] = []
                if game_id not in u["owned_games"]:
                    u["owned_games"].append(game_id)
                break
        self._save(data)

    def get_owned_games(self, email: str) -> Optional[List[str]]:
        u = self.get_user(email)
        if not u:
            return None
        og = u.get("owned_games")
        return og if isinstance(og, list) else []

    def list_users(self) -> List[Dict[str, Any]]:
        data = self._load()
        return list(data.get("users", []))

    def list_developers(self) -> List[Dict[str, Any]]:
        return [
            {
                "email": u.get("email"),
                "gamertag": u.get("gamertag"),
                "company": u.get("company", "Unknown"),
                "role": u.get("role", "player"),
            }
            for u in self.list_users()
            if (u.get("role") == "developer")
        ]


class PgStore(BaseStore):
    def __init__(self, db_url: str) -> None:
        self.db_url = db_url
        self._ensure_schema()

    def _conn(self):
        return psycopg.connect(self.db_url, connect_timeout=10)

    def _ensure_schema(self) -> None:
        if psycopg is None:
            return
        ddl_users = (
            """
            CREATE TABLE IF NOT EXISTS users (
                email TEXT PRIMARY KEY,
                password TEXT,
                password_hash TEXT,
                role TEXT NOT NULL DEFAULT 'player',
                gamertag TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                company TEXT,
                stripe_account_id TEXT
            );
            """
        )
        ddl_uniq_gamertag = (
            """
            CREATE UNIQUE INDEX IF NOT EXISTS users_gamertag_unique
            ON users (LOWER(gamertag));
            """
        )
        ddl_owned = (
            """
            CREATE TABLE IF NOT EXISTS user_owned_games (
                email TEXT REFERENCES users(email) ON DELETE CASCADE,
                game_id TEXT NOT NULL,
                PRIMARY KEY (email, game_id)
            );
            """
        )
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(ddl_users)
                cur.execute(ddl_uniq_gamertag)
                cur.execute(ddl_owned)
            conn.commit()

    def get_user(self, email: str) -> Optional[Dict[str, Any]]:
        q = "SELECT email,password,password_hash,role,gamertag,status,company,stripe_account_id FROM users WHERE LOWER(email)=LOWER(%s)"
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(q, (email,))
                row = cur.fetchone()
                if not row:
                    return None
                keys = ["email","password","password_hash","role","gamertag","status","company","stripe_account_id"]
                user = dict(zip(keys, row))
                # Load owned games
                cur.execute("SELECT game_id FROM user_owned_games WHERE LOWER(email)=LOWER(%s)", (email,))
                user["owned_games"] = [r[0] for r in cur.fetchall()]
                return user

    def create_user(self, user: Dict[str, Any]) -> None:
        q = (
            "INSERT INTO users (email,password,password_hash,role,gamertag,status,company,stripe_account_id) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
        )
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(q, (
                    user.get("email"), user.get("password"), user.get("password_hash"),
                    user.get("role","player"), user.get("gamertag"), user.get("status","active"),
                    user.get("company"), user.get("stripe_account_id")
                ))
            conn.commit()

    def update_user_fields(self, email: str, fields: Dict[str, Any]) -> None:
        if not fields:
            return
        cols = []
        vals: List[Any] = []
        for k, v in fields.items():
            if k in ("email",):
                continue
            cols.append(f"{k}=%s")
            vals.append(v)
        if not cols:
            return
        vals.append(email)
        q = f"UPDATE users SET {', '.join(cols)} WHERE LOWER(email)=LOWER(%s)"
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(q, tuple(vals))
            conn.commit()

    def append_owned_game(self, email: str, game_id: str) -> None:
        q = "INSERT INTO user_owned_games (email,game_id) VALUES (%s,%s) ON CONFLICT DO NOTHING"
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(q, (email, game_id))
            conn.commit()

    def get_owned_games(self, email: str) -> Optional[List[str]]:
        u = self.get_user(email)
        if not u:
            return None
        return u.get("owned_games", [])

    def list_users(self) -> List[Dict[str, Any]]:
        q = "SELECT email,role,gamertag,status,company,stripe_account_id FROM users"
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(q)
                rows = cur.fetchall()
                out = []
                for r in rows:
                    out.append({
                        "email": r[0],
                        "role": r[1],
                        "gamertag": r[2],
                        "status": r[3],
                        "company": r[4],
                        "stripe_account_id": r[5],
                    })
                return out

    def list_developers(self) -> List[Dict[str, Any]]:
        q = "SELECT email,gamertag,COALESCE(company,'Unknown') FROM users WHERE role='developer'"
        with self._conn() as conn:
            with conn.cursor() as cur:
                cur.execute(q)
                return [
                    {"email": r[0], "gamertag": r[1], "company": r[2]} for r in cur.fetchall()
                ]
