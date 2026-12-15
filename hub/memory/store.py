"""Pamięć SQLite.

Tryby:
- session_chronicle: Kronika Sesji per (game_id, session_id) + czysta historia bieżącej
  rozmowy per turn_id. Nowy turn_id = nowa rozmowa (nowy NPC), widzi tylko Kronikę.
- npc_private: prywatna historia (game_id, session_id, npc_id), limit N wymian,
  opcjonalne summary i world_context.
- none: bez pamięci.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Literal, Optional

import aiosqlite

MemoryMode = Literal["session_chronicle", "npc_private", "none"]

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS chronicle (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id TEXT NOT NULL, session_id TEXT NOT NULL,
  text TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'game',
  npc_id TEXT, turn_id TEXT, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_chronicle ON chronicle(game_id, session_id, id);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id TEXT NOT NULL, session_id TEXT NOT NULL,
  scope TEXT NOT NULL, scope_id TEXT NOT NULL,
  role TEXT NOT NULL, content TEXT NOT NULL, created_at REAL NOT NULL,
  summarized INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_messages ON messages(game_id, session_id, scope, scope_id, id);
CREATE TABLE IF NOT EXISTS npc_state (
  game_id TEXT NOT NULL, session_id TEXT NOT NULL, npc_id TEXT NOT NULL,
  summary TEXT, world_context TEXT, updated_at REAL NOT NULL,
  PRIMARY KEY (game_id, session_id, npc_id)
);
CREATE TABLE IF NOT EXISTS players (
  game_id TEXT NOT NULL, session_id TEXT NOT NULL, player_id TEXT NOT NULL,
  name TEXT, score INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
  PRIMARY KEY (game_id, session_id, player_id)
);
CREATE TABLE IF NOT EXISTS score_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game_id TEXT NOT NULL, session_id TEXT NOT NULL, player_id TEXT NOT NULL,
  delta INTEGER NOT NULL, total INTEGER NOT NULL, reason TEXT, source TEXT NOT NULL,
  npc_id TEXT, turn_id TEXT, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_score_events ON score_events(game_id, session_id, id);
CREATE TABLE IF NOT EXISTS npc_mood (
  game_id TEXT NOT NULL, session_id TEXT NOT NULL, npc_id TEXT NOT NULL, player_id TEXT NOT NULL,
  data TEXT NOT NULL, updated_at REAL NOT NULL,
  PRIMARY KEY (game_id, session_id, npc_id, player_id)
);
"""


class MemoryStore:
    def __init__(self, db_file: Path, chronicle_limit: int = 30, npc_history_limit: int = 12, turn_history_limit: int = 12):
        self.db_file = db_file
        self.chronicle_limit = chronicle_limit
        self.npc_history_limit = npc_history_limit
        self.turn_history_limit = turn_history_limit
        self.db: Optional[aiosqlite.Connection] = None
        self._write_lock = asyncio.Lock()

    async def open(self) -> None:
        self.db_file.parent.mkdir(parents=True, exist_ok=True)
        self.db = await aiosqlite.connect(self.db_file)
        self.db.row_factory = aiosqlite.Row
        await self.db.execute("PRAGMA busy_timeout=5000;")
        await self.db.executescript(SCHEMA)
        cols = [r[1] for r in await self.db.execute_fetchall("PRAGMA table_info(messages)")]
        if "summarized" not in cols:  # migracja starszej bazy
            await self.db.execute("ALTER TABLE messages ADD COLUMN summarized INTEGER NOT NULL DEFAULT 0")
        await self.db.commit()

    async def close(self) -> None:
        if self.db:
            await self.db.close()

    # ---------- kronika ----------
    async def _add_chronicle_unlocked(self, game_id: str, session_id: str, text: str, source: str = "game",
                                      npc_id: Optional[str] = None, turn_id: Optional[str] = None) -> int:
        cur = await self.db.execute(
            "INSERT INTO chronicle(game_id, session_id, text, source, npc_id, turn_id, created_at) VALUES (?,?,?,?,?,?,?)",
            (game_id, session_id, text.strip(), source, npc_id, turn_id, time.time()))
        await self.db.commit()
        return cur.lastrowid

    async def add_chronicle(self, game_id: str, session_id: str, text: str, source: str = "game",
                            npc_id: Optional[str] = None, turn_id: Optional[str] = None) -> int:
        async with self._write_lock:
            return await self._add_chronicle_unlocked(game_id, session_id, text, source, npc_id, turn_id)

    async def get_chronicle(self, game_id: str, session_id: str, limit: Optional[int] = None) -> list[dict]:
        lim = limit or self.chronicle_limit
        rows = await self.db.execute_fetchall(
            "SELECT * FROM (SELECT * FROM chronicle WHERE game_id=? AND session_id=? ORDER BY id DESC LIMIT ?) ORDER BY id",
            (game_id, session_id, lim))
        return [dict(r) for r in rows]

    # ---------- historia ----------
    async def _history(self, game_id: str, session_id: str, scope: str, scope_id: str, exchanges: int) -> list[dict]:
        rows = await self.db.execute_fetchall(
            "SELECT role, content FROM (SELECT * FROM messages WHERE game_id=? AND session_id=? AND scope=? AND scope_id=? "
            "AND summarized=0 ORDER BY id DESC LIMIT ?) ORDER BY id",
            (game_id, session_id, scope, scope_id, exchanges * 2))
        return [{"role": r["role"], "content": r["content"]} for r in rows]

    async def _add_exchange_unlocked(self, game_id: str, session_id: str, scope: str, scope_id: str, user: str, assistant: str) -> None:
        now = time.time()
        await self.db.executemany(
            "INSERT INTO messages(game_id, session_id, scope, scope_id, role, content, created_at) VALUES (?,?,?,?,?,?,?)",
            [(game_id, session_id, scope, scope_id, "user", user, now),
             (game_id, session_id, scope, scope_id, "assistant", assistant, now + 1e-6)])
        await self.db.commit()

    async def add_exchange(self, game_id: str, session_id: str, scope: str, scope_id: str, user: str, assistant: str) -> None:
        async with self._write_lock:
            await self._add_exchange_unlocked(game_id, session_id, scope, scope_id, user, assistant)

    async def get_npc_state(self, game_id: str, session_id: str, npc_id: str) -> dict:
        rows = await self.db.execute_fetchall(
            "SELECT summary, world_context FROM npc_state WHERE game_id=? AND session_id=? AND npc_id=?",
            (game_id, session_id, npc_id))
        return dict(rows[0]) if rows else {"summary": None, "world_context": None}

    async def set_npc_state(self, game_id: str, session_id: str, npc_id: str,
                            summary: Optional[str] = None, world_context: Optional[str] = None) -> dict:
        async with self._write_lock:
            cur = await self.get_npc_state(game_id, session_id, npc_id)
            summary = summary if summary is not None else cur["summary"]
            world_context = world_context if world_context is not None else cur["world_context"]
            await self.db.execute(
                "INSERT INTO npc_state(game_id, session_id, npc_id, summary, world_context, updated_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(game_id, session_id, npc_id) DO UPDATE SET summary=excluded.summary, "
                "world_context=excluded.world_context, updated_at=excluded.updated_at",
                (game_id, session_id, npc_id, summary, world_context, time.time()))
            await self.db.commit()
            return {"summary": summary, "world_context": world_context}

    # ---------- auto-podsumowanie (npc_private) ----------
    async def pending_for_summary(self, game_id: str, session_id: str, npc_id: str, keep_exchanges: int,
                                  batch_exchanges: int) -> list[dict]:
        """Najstarsze niepodsumowane wiadomości poza oknem ostatnich keep_exchanges wymian.
        Zwraca je dopiero, gdy uzbiera się co najmniej batch_exchanges wymian."""
        rows = await self.db.execute_fetchall(
            "SELECT id, role, content FROM messages WHERE game_id=? AND session_id=? AND scope='npc' AND scope_id=? "
            "AND summarized=0 ORDER BY id", (game_id, session_id, npc_id))
        rows = [dict(r) for r in rows]
        excess = len(rows) - keep_exchanges * 2
        if excess < batch_exchanges * 2:
            return []
        return rows[: excess - excess % 2]

    async def mark_summarized(self, ids: list[int]) -> None:
        if ids:
            async with self._write_lock:
                await self.db.executemany("UPDATE messages SET summarized=1 WHERE id=?", [(i,) for i in ids])
                await self.db.commit()

    # ---------- stan NPC wobec gracza (emocje, relacja...) ----------
    async def get_mood(self, game_id: str, session_id: str, npc_id: str, player_id: str = "") -> dict:
        rows = await self.db.execute_fetchall(
            "SELECT data FROM npc_mood WHERE game_id=? AND session_id=? AND npc_id=? AND player_id=?",
            (game_id, session_id, npc_id, player_id or ""))
        return json.loads(rows[0]["data"]) if rows else {}

    async def set_mood(self, game_id: str, session_id: str, npc_id: str, player_id: str, values: dict,
                       replace: bool = False) -> dict:
        async with self._write_lock:
            data = values if replace else {**await self.get_mood(game_id, session_id, npc_id, player_id), **values}
            await self.db.execute(
                "INSERT INTO npc_mood(game_id, session_id, npc_id, player_id, data, updated_at) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(game_id, session_id, npc_id, player_id) DO UPDATE SET data=excluded.data, updated_at=excluded.updated_at",
                (game_id, session_id, npc_id, player_id or "", json.dumps(data, ensure_ascii=False), time.time()))
            await self.db.commit()
            return data

    async def all_moods(self, game_id: str, session_id: str) -> dict:
        rows = await self.db.execute_fetchall(
            "SELECT npc_id, player_id, data FROM npc_mood WHERE game_id=? AND session_id=?", (game_id, session_id))
        out: dict = {}
        for r in rows:
            out.setdefault(r["npc_id"], {})[r["player_id"] or "*"] = json.loads(r["data"])
        return out

    # ---------- gracze i punkty ----------
    async def get_players(self, game_id: str, session_id: str) -> list[dict]:
        rows = await self.db.execute_fetchall(
            "SELECT player_id, name, score FROM players WHERE game_id=? AND session_id=? ORDER BY score DESC, player_id",
            (game_id, session_id))
        return [dict(r) for r in rows]

    async def _ensure_player_unlocked(self, game_id: str, session_id: str, player_id: str, name: Optional[str] = None) -> None:
        await self.db.execute(
            "INSERT INTO players(game_id, session_id, player_id, name, score, updated_at) VALUES (?,?,?,?,0,?) "
            "ON CONFLICT(game_id, session_id, player_id) DO UPDATE SET name=COALESCE(excluded.name, players.name)",
            (game_id, session_id, player_id, name, time.time()))
        await self.db.commit()

    async def ensure_player(self, game_id: str, session_id: str, player_id: str, name: Optional[str] = None) -> None:
        async with self._write_lock:
            await self._ensure_player_unlocked(game_id, session_id, player_id, name)

    async def set_player(self, game_id: str, session_id: str, player_id: str, score: Optional[int] = None,
                         name: Optional[str] = None, reason: Optional[str] = None) -> dict:
        async with self._write_lock:
            await self._ensure_player_unlocked(game_id, session_id, player_id, name)
            if score is not None:
                rows = await self.db.execute_fetchall(
                    "SELECT score FROM players WHERE game_id=? AND session_id=? AND player_id=?", (game_id, session_id, player_id))
                old = rows[0]["score"]
                if score != old:
                    await self._apply_one(game_id, session_id, player_id, score - old, reason or "ustawione przez grę", "game", None, None)
                    await self.db.commit()
            return next(p for p in await self.get_players(game_id, session_id) if p["player_id"] == player_id)

    async def _apply_one(self, game_id, session_id, player_id, delta, reason, source, npc_id, turn_id) -> int:
        now = time.time()
        await self.db.execute(
            "INSERT INTO players(game_id, session_id, player_id, score, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(game_id, session_id, player_id) DO UPDATE SET score=players.score+excluded.score, updated_at=excluded.updated_at",
            (game_id, session_id, player_id, delta, now))
        rows = await self.db.execute_fetchall(
            "SELECT score FROM players WHERE game_id=? AND session_id=? AND player_id=?", (game_id, session_id, player_id))
        total = rows[0]["score"]
        await self.db.execute(
            "INSERT INTO score_events(game_id, session_id, player_id, delta, total, reason, source, npc_id, turn_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)", (game_id, session_id, player_id, delta, total, reason, source, npc_id, turn_id, now))
        return total

    async def apply_score_changes(self, game_id: str, session_id: str, changes: list[dict], source: str,
                                  npc_id: Optional[str] = None, turn_id: Optional[str] = None) -> list[dict]:
        """changes: [{player_id, delta, reason}] -> te same wpisy z polem total (wynik po zmianie)."""
        async with self._write_lock:
            out = []
            for c in changes:
                total = await self._apply_one(game_id, session_id, c["player_id"], int(c["delta"]), c.get("reason"),
                                              source, npc_id, turn_id)
                out.append({**c, "total": total})
            await self.db.commit()
            return out

    async def score_history(self, game_id: str, session_id: str, limit: int = 100) -> list[dict]:
        rows = await self.db.execute_fetchall(
            "SELECT * FROM (SELECT player_id, delta, total, reason, source, npc_id, turn_id, created_at FROM score_events "
            "WHERE game_id=? AND session_id=? ORDER BY id DESC LIMIT ?) ORDER BY created_at", (game_id, session_id, limit))
        return [dict(r) for r in rows]

    async def dialog(self, game_id: str, session_id: str, scope: str, scope_id: str, limit: int = 60) -> list[dict]:
        """Cała rozmowa (także streszczona) - dla sędziego oceniającego dialog."""
        rows = await self.db.execute_fetchall(
            "SELECT role, content FROM (SELECT * FROM messages WHERE game_id=? AND session_id=? AND scope=? AND scope_id=? "
            "ORDER BY id DESC LIMIT ?) ORDER BY id", (game_id, session_id, scope, scope_id, limit))
        return [dict(r) for r in rows]

    # ---------- składanie kontekstu ----------
    async def build_messages(self, *, mode: MemoryMode, game_id: str, session_id: str, system_prompt: str,
                             user_text: str, npc_id: Optional[str], turn_id: Optional[str],
                             world_context: Optional[str]) -> list[dict]:
        system_parts = [system_prompt.strip()] if system_prompt else []
        history: list[dict] = []
        if mode == "session_chronicle":
            if world_context:
                system_parts.append(f"KONTEKST ŚWIATA:\n{world_context.strip()}")
            chron = await self.get_chronicle(game_id, session_id)
            if chron:
                system_parts.append("KRONIKA SESJI (co się wydarzyło wcześniej):\n" + "\n".join(f"- {c['text']}" for c in chron))
            if turn_id:
                history = await self._history(game_id, session_id, "turn", turn_id, self.turn_history_limit)
        elif mode == "npc_private":
            if not npc_id:
                raise ValueError("Tryb npc_private wymaga npc_id.")
            state = await self.get_npc_state(game_id, session_id, npc_id)
            wc = world_context or state.get("world_context")
            if world_context and world_context != state.get("world_context"):
                await self.set_npc_state(game_id, session_id, npc_id, world_context=world_context)
            if wc:
                system_parts.append(f"KONTEKST ŚWIATA:\n{wc.strip()}")
            chron = await self.get_chronicle(game_id, session_id)
            if chron:
                system_parts.append("CO WIADOMO W ŚWIECIE (wspólne zdarzenia, znane wszystkim):\n"
                                    + "\n".join(f"- {c['text']}" for c in chron))
            if state.get("summary"):
                system_parts.append(f"CO PAMIĘTASZ Z WCZEŚNIEJSZYCH ROZMÓW Z GRACZEM:\n{state['summary']}")
            history = await self._history(game_id, session_id, "npc", npc_id, self.npc_history_limit)
        else:
            if world_context:
                system_parts.append(f"KONTEKST ŚWIATA:\n{world_context.strip()}")
        msgs: list[dict] = []
        if system_parts:
            msgs.append({"role": "system", "content": "\n\n".join(system_parts)})
        msgs.extend(history)
        msgs.append({"role": "user", "content": user_text})
        return msgs

    async def save_turn(self, *, mode: MemoryMode, game_id: str, session_id: str, npc_id: Optional[str],
                        turn_id: Optional[str], user_text: str, assistant_raw: str,
                        chronicle_note: Optional[str]) -> Optional[int]:
        async with self._write_lock:
            if mode == "session_chronicle":
                if turn_id:
                    await self._add_exchange_unlocked(game_id, session_id, "turn", turn_id, user_text, assistant_raw)
                if chronicle_note and chronicle_note.strip():
                    return await self._add_chronicle_unlocked(game_id, session_id, chronicle_note, "llm", npc_id, turn_id)
            elif mode == "npc_private" and npc_id:
                await self._add_exchange_unlocked(game_id, session_id, "npc", npc_id, user_text, assistant_raw)
                if chronicle_note and chronicle_note.strip():  # NPC może ogłosić zdarzenie całemu światu
                    return await self._add_chronicle_unlocked(game_id, session_id, chronicle_note, "llm", npc_id, turn_id)
            return None

    # ---------- podgląd / reset ----------
    async def dump(self, game_id: str, session_id: str) -> dict:
        chron = await self.db.execute_fetchall(
            "SELECT * FROM chronicle WHERE game_id=? AND session_id=? ORDER BY id", (game_id, session_id))
        msgs = await self.db.execute_fetchall(
            "SELECT scope, scope_id, role, content, created_at, summarized FROM messages WHERE game_id=? AND session_id=? ORDER BY id",
            (game_id, session_id))
        npcs = await self.db.execute_fetchall(
            "SELECT npc_id, summary, world_context, updated_at FROM npc_state WHERE game_id=? AND session_id=?",
            (game_id, session_id))
        turns: dict[str, list] = {}
        npc_hist: dict[str, list] = {}
        for m in msgs:
            target = turns if m["scope"] == "turn" else npc_hist
            target.setdefault(m["scope_id"], []).append({"role": m["role"], "content": m["content"], "at": m["created_at"],
                                                         "summarized": bool(m["summarized"])})
        return {
            "game_id": game_id, "session_id": session_id,
            "chronicle": [dict(c) for c in chron],
            "players": await self.get_players(game_id, session_id),
            "moods": await self.all_moods(game_id, session_id),
            "turns": turns,
            "npcs": {n["npc_id"]: {"summary": n["summary"], "world_context": n["world_context"],
                                   "history": npc_hist.get(n["npc_id"], [])} for n in npcs}
                    | {k: {"summary": None, "world_context": None, "history": v} for k, v in npc_hist.items()
                       if k not in {n["npc_id"] for n in npcs}},
        }

    async def reset(self, game_id: str, session_id: str, npc_id: Optional[str] = None, turn_id: Optional[str] = None) -> dict:
        async with self._write_lock:
            counts = {}
            if npc_id:
                c = await self.db.execute("DELETE FROM messages WHERE game_id=? AND session_id=? AND scope='npc' AND scope_id=?", (game_id, session_id, npc_id))
                counts["messages"] = c.rowcount
                c = await self.db.execute("DELETE FROM npc_state WHERE game_id=? AND session_id=? AND npc_id=?", (game_id, session_id, npc_id))
                counts["npc_state"] = c.rowcount
            elif turn_id:
                c = await self.db.execute("DELETE FROM messages WHERE game_id=? AND session_id=? AND scope='turn' AND scope_id=?", (game_id, session_id, turn_id))
                counts["messages"] = c.rowcount
            else:
                for table in ("chronicle", "messages", "npc_state", "players", "score_events", "npc_mood"):
                    c = await self.db.execute(f"DELETE FROM {table} WHERE game_id=? AND session_id=?", (game_id, session_id))
                    counts[table] = c.rowcount
            await self.db.commit()
            return counts
