"""SQLite storage for a points-only football prediction and dice game."""
from __future__ import annotations

import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


# No 0/O/1/I/L, so an ID can be read aloud or retyped without mistakes.
ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


class GameError(ValueError):
    """An error shown to the player; `key` is translated by i18n."""

    def __init__(self, key: str, **kwargs):
        super().__init__(key)
        self.key = key
        self.kwargs = kwargs


class DB:
    def __init__(self, path: str = "bot.sqlite3"):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def conn(self):
        """One transaction: commit on success, roll back on error, always close."""
        c = self._open()
        try:
            with c:
                yield c
        finally:
            c.close()

    def _open(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=30000")
        return c

    def _init_schema(self):
        with self.conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT NOT NULL DEFAULT '',
                first_name TEXT NOT NULL DEFAULT '',
                balance INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                last_daily_bonus TEXT
            );
            CREATE TABLE IF NOT EXISTS matches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                external_id INTEGER UNIQUE,
                league_name TEXT NOT NULL DEFAULT '',
                country TEXT NOT NULL DEFAULT '',
                home TEXT NOT NULL,
                away TEXT NOT NULL,
                kickoff TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                status_short TEXT NOT NULL DEFAULT 'NS',
                home_goals INTEGER,
                away_goals INTEGER,
                odds_1 REAL, odds_x REAL, odds_2 REAL,
                odds_o REAL, odds_u REAL,
                odds_by REAL, odds_bn REAL,
                odds_source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                match_id INTEGER NOT NULL,
                selection TEXT NOT NULL,
                stake INTEGER NOT NULL,
                odds REAL NOT NULL,
                potential INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'OPEN',
                created_at TEXT NOT NULL,
                payout INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(user_id) REFERENCES users(user_id),
                FOREIGN KEY(match_id) REFERENCES matches(id)
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                reason TEXT NOT NULL,
                reference TEXT NOT NULL DEFAULT '',
                balance_after INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            );
            CREATE TABLE IF NOT EXISTS dice_games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                stake INTEGER NOT NULL,
                roll INTEGER NOT NULL,
                percent INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_bets_user ON bets(user_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_bets_match ON bets(match_id, status);
            CREATE INDEX IF NOT EXISTS idx_matches_kickoff ON matches(kickoff);
            CREATE INDEX IF NOT EXISTS idx_transactions_user ON transactions(user_id, id DESC);
            """)
            # Lightweight migration from the user's earlier project database.
            self._add_column_if_missing(c, "users", "last_daily_bonus", "TEXT")
            for name, definition in [
                ("external_id", "INTEGER"), ("league_name", "TEXT NOT NULL DEFAULT ''"),
                ("country", "TEXT NOT NULL DEFAULT ''"), ("status_short", "TEXT NOT NULL DEFAULT 'NS'"),
                ("odds_source", "TEXT NOT NULL DEFAULT ''"), ("updated_at", "TEXT NOT NULL DEFAULT ''"),
            ]:
                self._add_column_if_missing(c, "matches", name, definition)
            self._add_column_if_missing(c, "users", "lang", "TEXT NOT NULL DEFAULT ''")
            self._add_column_if_missing(c, "users", "public_id", "TEXT")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_public_id ON users(public_id)")
            c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS gift_codes (code TEXT PRIMARY KEY, amount INTEGER NOT NULL, active INTEGER NOT NULL)")
            c.execute("""CREATE TABLE IF NOT EXISTS code_redemptions (
                code TEXT NOT NULL, user_id INTEGER NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(code, user_id))""")
            for row in c.execute("SELECT user_id FROM users WHERE public_id IS NULL").fetchall():
                c.execute("UPDATE users SET public_id=? WHERE user_id=?", (self._new_public_id(c), row["user_id"]))
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_matches_external_id ON matches(external_id) WHERE external_id IS NOT NULL")

    @staticmethod
    def _add_column_if_missing(c, table: str, column: str, definition: str):
        columns = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
        if column not in columns:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    @staticmethod
    def _new_public_id(c) -> str:
        while True:
            pid = "FC-" + "".join(secrets.choice(ID_ALPHABET) for _ in range(6))
            if not c.execute("SELECT 1 FROM users WHERE public_id=?", (pid,)).fetchone():
                return pid

    def get_user(self, uid: int):
        with self.conn() as c:
            row = c.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
            return dict(row) if row else None

    def resolve_user_id(self, text: str):
        """Accept either the Telegram numeric id or the bot's own FC-XXXXXX id."""
        with self.conn() as c:
            if text.isdigit():
                row = c.execute("SELECT user_id FROM users WHERE user_id=?", (int(text),)).fetchone()
            else:
                row = c.execute("SELECT user_id FROM users WHERE public_id=?", (text.upper(),)).fetchone()
            return row["user_id"] if row else None

    def set_lang(self, uid: int, lang: str):
        with self.conn() as c:
            c.execute("UPDATE users SET lang=? WHERE user_id=?", (lang, uid))

    def get_meta(self, key: str, default: str = "") -> str:
        with self.conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def set_meta(self, key: str, value: str):
        with self.conn() as c:
            c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))

    def set_gift_code(self, code: str, amount: int):
        """Activate one code; any earlier code stops working."""
        with self.conn() as c:
            c.execute("UPDATE gift_codes SET active=0")
            c.execute("INSERT OR REPLACE INTO gift_codes(code,amount,active) VALUES(?,?,1)", (code.upper(), amount))

    def redeem_code(self, uid: int, code: str):
        code = code.upper()
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            gift = c.execute("SELECT amount FROM gift_codes WHERE code=? AND active=1", (code,)).fetchone()
            if not gift:
                raise GameError("code_bad")
            if c.execute("SELECT 1 FROM code_redemptions WHERE code=? AND user_id=?", (code, uid)).fetchone():
                raise GameError("code_used")
            user = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            if not user:
                raise GameError("need_start")
            amount = int(gift["amount"])
            after = int(user["balance"]) + amount
            c.execute("UPDATE users SET balance=? WHERE user_id=?", (after, uid))
            c.execute("INSERT INTO code_redemptions(code,user_id,created_at) VALUES(?,?,?)", (code, uid, self.now()))
            c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, amount, "gift", code, after, self.now()))
            return amount, after

    def matches_needing_result(self, limit: int = 5):
        """External ids of matches with open bets that should already have finished."""
        with self.conn() as c:
            return [r[0] for r in c.execute("""SELECT DISTINCT m.external_id FROM matches m JOIN bets b ON b.match_id=m.id
                WHERE b.status='OPEN' AND m.external_id IS NOT NULL AND m.status NOT IN ('SETTLED','VOID')
                AND datetime(m.kickoff) < datetime('now','-105 minutes') ORDER BY datetime(m.kickoff) LIMIT ?""", (limit,))]

    def stale_postponed(self):
        """Postponed matches with open bets, more than 48 hours after their kickoff."""
        with self.conn() as c:
            return [r[0] for r in c.execute("""SELECT DISTINCT m.id FROM matches m JOIN bets b ON b.match_id=m.id
                WHERE b.status='OPEN' AND m.status NOT IN ('SETTLED','VOID') AND m.status_short='PST'
                AND datetime(m.kickoff) < datetime('now','-48 hours')""")]

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def register(self, uid: int, username: str, first_name: str, gift: int) -> bool:
        now = self.now()
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT user_id FROM users WHERE user_id=?", (uid,)).fetchone()
            if row:
                c.execute("UPDATE users SET username=?, first_name=? WHERE user_id=?", (username, first_name, uid))
                return False
            c.execute("INSERT INTO users(user_id,username,first_name,balance,created_at,public_id) VALUES(?,?,?,?,?,?)",
                      (uid, username, first_name, gift, now, self._new_public_id(c)))
            c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, gift, "signup", "signup", gift, now))
            return True

    def ensure_user(self, user, gift: int = 2_000_000):
        return self.register(user.id, user.username or "", user.first_name or "", gift)

    def balance(self, uid: int) -> int:
        with self.conn() as c:
            row = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            return int(row["balance"]) if row else 0

    def claim_daily_bonus(self, uid: int, day_key: str, amount: int):
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT balance,last_daily_bonus FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row:
                raise GameError("need_start")
            if row["last_daily_bonus"] == day_key:
                raise GameError("daily_done")
            new_balance = int(row["balance"]) + amount
            c.execute("UPDATE users SET balance=?,last_daily_bonus=? WHERE user_id=?", (new_balance, day_key, uid))
            c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, amount, "daily", day_key, new_balance, self.now()))
            return new_balance

    def add_points(self, uid: int, amount: int, reason: str = "admin"):
        if amount == 0:
            raise GameError("amount_zero")
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row:
                raise GameError("user_missing")
            new_balance = int(row["balance"]) + amount
            if new_balance < 0:
                raise GameError("not_enough")
            c.execute("UPDATE users SET balance=? WHERE user_id=?", (new_balance, uid))
            c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, amount, reason, "admin", new_balance, self.now()))
            return new_balance

    def add_or_update_fixture(self, fixture: dict, odds: Optional[dict] = None, odds_source: str = "") -> int:
        odds = odds or {}
        now = self.now()
        values = [odds.get(k) for k in ("1", "X", "2", "O", "U", "BTTS_Y", "BTTS_N")]
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT id,status FROM matches WHERE external_id=?", (fixture["external_id"],)).fetchone()
            api_status = fixture.get("status_short", "NS")
            app_status = "LIVE" if api_status in {"1H", "HT", "2H", "ET", "BT", "P", "LIVE", "INT"} else "OPEN"
            if row:
                c.execute("""UPDATE matches SET league_name=?,country=?,home=?,away=?,kickoff=?,
                    status=CASE WHEN status IN ('SETTLED','VOID') THEN status ELSE ? END,
                    status_short=?,home_goals=?,away_goals=?,
                    odds_1=COALESCE(?,odds_1),odds_x=COALESCE(?,odds_x),odds_2=COALESCE(?,odds_2),
                    odds_o=COALESCE(?,odds_o),odds_u=COALESCE(?,odds_u),odds_by=COALESCE(?,odds_by),odds_bn=COALESCE(?,odds_bn),
                    odds_source=CASE WHEN ?<>'' THEN ? ELSE odds_source END,updated_at=? WHERE external_id=?""",
                    (fixture.get("league_name", ""), fixture.get("country", ""), fixture["home"], fixture["away"],
                     fixture["kickoff"], app_status, api_status, fixture.get("home_goals"), fixture.get("away_goals"),
                     *values, odds_source, odds_source, now, fixture["external_id"]))
                return int(row["id"])
            cur = c.execute("""INSERT INTO matches(external_id,league_name,country,home,away,kickoff,status,status_short,
                home_goals,away_goals,odds_1,odds_x,odds_2,odds_o,odds_u,odds_by,odds_bn,odds_source,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (fixture["external_id"], fixture.get("league_name", ""), fixture.get("country", ""),
                 fixture["home"], fixture["away"], fixture["kickoff"], app_status, api_status,
                 fixture.get("home_goals"), fixture.get("away_goals"), *values, odds_source, now))
            return int(cur.lastrowid)

    def add_manual_match(self, home: str, away: str, kickoff: str, odds: list[float]):
        now = self.now()
        with self.conn() as c:
            cur = c.execute("""INSERT INTO matches(home,away,kickoff,odds_1,odds_x,odds_2,odds_o,odds_u,odds_by,odds_bn,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (home, away, kickoff, *odds, now))
            return int(cur.lastrowid)

    def find_external_match(self, external_id: int):
        with self.conn() as c:
            row = c.execute("SELECT id,status FROM matches WHERE external_id=?", (external_id,)).fetchone()
            return dict(row) if row else None

    def get_match(self, match_id: int):
        with self.conn() as c:
            row = c.execute("SELECT * FROM matches WHERE id=?", (match_id,)).fetchone()
            return dict(row) if row else None

    def list_matches(self, mode: str = "upcoming", limit: int = 30, day_start: str = "", day_end: str = ""):
        live = "(status='LIVE' AND datetime(kickoff)>datetime('now','-4 hours'))"
        upcoming = "(status='OPEN' AND status_short IN ('NS','TBD') AND datetime(kickoff)>datetime('now'))"
        args: list = []
        if mode == "live":
            where = live
        else:
            where = f"({live} OR {upcoming})"
            if mode == "today":
                where += " AND datetime(kickoff)>=datetime(?) AND datetime(kickoff)<datetime(?)"
                args = [day_start, day_end]
        with self.conn() as c:
            # Matches that can be predicted (they have odds) come first.
            rows = [dict(r) for r in c.execute(
                f"SELECT * FROM matches WHERE {where} ORDER BY (odds_1 IS NULL), datetime(kickoff) LIMIT ?",
                (*args, limit))]
        return sorted(rows, key=lambda m: datetime.fromisoformat(m["kickoff"]))

    def place_bet(self, uid: int, mid: int, selection: str, stake: int):
        if stake <= 0:
            raise GameError("amount_positive")
        odds_col = {"1":"odds_1", "X":"odds_x", "2":"odds_2", "O":"odds_o", "U":"odds_u", "BTTS_Y":"odds_by", "BTTS_N":"odds_bn"}.get(selection)
        if not odds_col:
            raise GameError("market_invalid")
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            user = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            match = c.execute("SELECT * FROM matches WHERE id=?", (mid,)).fetchone()
            if not user or not match:
                raise GameError("not_found")
            if match["status"] != "OPEN":
                raise GameError("bet_closed")
            if match["status_short"] not in ("NS", "TBD"):
                raise GameError("bet_closed")
            try:
                kickoff = datetime.fromisoformat(match["kickoff"])
            except (TypeError, ValueError):
                raise GameError("bet_closed")
            if kickoff.tzinfo is None or datetime.now(timezone.utc) >= kickoff:
                raise GameError("bet_closed")
            odds = match[odds_col]
            if odds is None or float(odds) <= 1:
                raise GameError("no_odds")
            if stake > int(user["balance"]):
                raise GameError("not_enough")
            new_balance = int(user["balance"]) - stake
            c.execute("UPDATE users SET balance=? WHERE user_id=?", (new_balance, uid))
            cur = c.execute("""INSERT INTO bets(user_id,match_id,selection,stake,odds,potential,status,created_at)
                VALUES(?,?,?,?,?,?,?,?)""", (uid, mid, selection, stake, float(odds), int(stake * float(odds)), "OPEN", self.now()))
            c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, -stake, "bet", f"bet:{cur.lastrowid}", new_balance, self.now()))
            return int(cur.lastrowid), new_balance, int(stake * float(odds))

    @staticmethod
    def _wins(selection: str, hg: int, ag: int) -> bool:
        total = hg + ag
        return {
            "1": hg > ag, "X": hg == ag, "2": ag > hg,
            "O": total >= 3, "U": total <= 2,
            "BTTS_Y": hg > 0 and ag > 0, "BTTS_N": hg == 0 or ag == 0,
        }[selection]

    def settle(self, mid: int, hg: int, ag: int):
        if hg < 0 or ag < 0:
            raise GameError("bad_result")
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            match = c.execute("SELECT status FROM matches WHERE id=?", (mid,)).fetchone()
            if not match or match["status"] in ("SETTLED", "VOID"):
                raise GameError("match_done")
            bets = c.execute("SELECT * FROM bets WHERE match_id=? AND status='OPEN'", (mid,)).fetchall()
            won = lost = 0
            for bet in bets:
                if self._wins(bet["selection"], hg, ag):
                    payout = int(bet["stake"] * bet["odds"])
                    c.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (payout, bet["user_id"]))
                    bal = c.execute("SELECT balance FROM users WHERE user_id=?", (bet["user_id"],)).fetchone()[0]
                    c.execute("UPDATE bets SET status='WON',payout=? WHERE id=?", (payout, bet["id"]))
                    c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                              (bet["user_id"], payout, "win", f"bet:{bet['id']}", bal, self.now()))
                    won += 1
                else:
                    c.execute("UPDATE bets SET status='LOST' WHERE id=?", (bet["id"],))
                    lost += 1
            c.execute("UPDATE matches SET status='SETTLED',status_short='FT',home_goals=?,away_goals=?,updated_at=? WHERE id=?",
                      (hg, ag, self.now(), mid))
            return {"won": won, "lost": lost, "void": 0}

    def settle_external(self, external_id: int, hg: int, ag: int):
        with self.conn() as c:
            row = c.execute("SELECT id,status FROM matches WHERE external_id=?", (external_id,)).fetchone()
        if not row or row["status"] in ("SETTLED", "VOID"):
            return None
        return self.settle(int(row["id"]), hg, ag)

    def void(self, mid: int):
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            match = c.execute("SELECT status FROM matches WHERE id=?", (mid,)).fetchone()
            if not match or match["status"] in ("SETTLED", "VOID"):
                raise GameError("match_done")
            bets = c.execute("SELECT * FROM bets WHERE match_id=? AND status='OPEN'", (mid,)).fetchall()
            for bet in bets:
                c.execute("UPDATE users SET balance=balance+? WHERE user_id=?", (bet["stake"], bet["user_id"]))
                bal = c.execute("SELECT balance FROM users WHERE user_id=?", (bet["user_id"],)).fetchone()[0]
                c.execute("UPDATE bets SET status='VOID',payout=? WHERE id=?", (bet["stake"], bet["id"]))
                c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                          (bet["user_id"], bet["stake"], "refund", f"bet:{bet['id']}", bal, self.now()))
            c.execute("UPDATE matches SET status='VOID',updated_at=? WHERE id=?", (self.now(), mid))
            return len(bets)

    def void_external(self, external_id: int):
        with self.conn() as c:
            row = c.execute("SELECT id,status FROM matches WHERE external_id=?", (external_id,)).fetchone()
        if not row or row["status"] in ("SETTLED", "VOID"):
            return None
        return self.void(int(row["id"]))

    def play_game(self, uid: int, game: str, stake: int, percent: int):
        """Apply a game's net change (percent of the stake) atomically."""
        if stake <= 0:
            raise GameError("amount_positive")
        delta = int(stake * percent / 100)
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT balance FROM users WHERE user_id=?", (uid,)).fetchone()
            if not row:
                raise GameError("need_start")
            if stake > int(row["balance"]):
                raise GameError("not_enough")
            after = max(0, int(row["balance"]) + delta)
            delta = after - int(row["balance"])
            c.execute("UPDATE users SET balance=? WHERE user_id=?", (after, uid))
            c.execute("INSERT INTO transactions(user_id,delta,reason,reference,balance_after,created_at) VALUES(?,?,?,?,?,?)",
                      (uid, delta, f"game:{game}", game, after, self.now()))
            return {"delta": delta, "balance": after}

    def match_settlement_notices(self, mid: int):
        with self.conn() as c:
            return [dict(r) for r in c.execute("""SELECT b.user_id,b.id AS bet_id,b.selection,b.stake,b.status,b.payout,
                m.home,m.away,m.home_goals,m.away_goals FROM bets b JOIN matches m ON m.id=b.match_id
                WHERE b.match_id=? AND b.status IN ('WON','LOST','VOID') ORDER BY b.user_id,b.id""", (mid,))]

    def user_bets(self, uid: int, limit: int = 15):
        with self.conn() as c:
            return [dict(r) for r in c.execute("""SELECT b.*,m.home,m.away,m.kickoff,m.home_goals,m.away_goals
                FROM bets b JOIN matches m ON m.id=b.match_id WHERE b.user_id=? ORDER BY b.id DESC LIMIT ?""", (uid, limit))]

    def transactions_for_user(self, uid: int, limit: int = 15):
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM transactions WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit))]

    def dice_history(self, uid: int, limit: int = 10):
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM dice_games WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit))]

    def profile(self, uid: int) -> dict:
        """Prediction counts and balance rank for the profile card."""
        with self.conn() as c:
            row = c.execute("""SELECT COUNT(*) AS total,
                COALESCE(SUM(status='WON'),0) AS won, COALESCE(SUM(status='LOST'),0) AS lost,
                COALESCE(SUM(status='OPEN'),0) AS open FROM bets WHERE user_id=?""", (uid,)).fetchone()
            rank = c.execute("SELECT 1+COUNT(*) FROM users WHERE balance > "
                             "(SELECT balance FROM users WHERE user_id=?)", (uid,)).fetchone()[0]
            players = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        return {**dict(row), "rank": rank, "players": players}

    def leaderboard(self, limit: int = 10):
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT user_id,public_id,username,first_name,balance FROM users ORDER BY balance DESC LIMIT ?", (limit,))]

    def stats(self):
        with self.conn() as c:
            return {
                "users": c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                "matches": c.execute("SELECT COUNT(*) FROM matches").fetchone()[0],
                "bets": c.execute("SELECT COUNT(*) FROM bets").fetchone()[0],
                "open_bets": c.execute("SELECT COUNT(*) FROM bets WHERE status='OPEN'").fetchone()[0],
                "points": c.execute("SELECT COALESCE(SUM(balance),0) FROM users").fetchone()[0],
            }

    def users(self, limit: int = 50):
        with self.conn() as c:
            return [dict(r) for r in c.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT ?", (limit,))]
