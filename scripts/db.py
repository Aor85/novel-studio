"""High-speed SQLite + FTS5 (Thai Trigram) storage engine for Novel Studio v2.

Zero external dependencies (Python stdlib sqlite3 only).
- Single-chapter auto-save in < 1 ms (updates only the edited row).
- Lazy-loaded chapters and version snapshots (supports 300+ chapters smoothly).
- Instant Thai substring full-text search via SQLite FTS5 trigram tokenizer.
- Automatic migration/import of legacy novels/*.json files + 1-click JSON backup.
"""

import json
import re
import sqlite3
import time
from pathlib import Path

STUDIO_DIR = Path(__file__).resolve().parent.parent
DB_PATH = STUDIO_DIR / "novel_studio.db"
NOVELS_DIR = STUDIO_DIR / "novels"
MAX_VERSIONS_PER_CHAPTER = 15


def get_conn(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", text or "")
    s = re.sub(r"\s+", "_", s.strip())
    s = re.sub(r"_+", "_", s).strip("._-")
    if len(s) > max_len:
        s = s[:max_len].rstrip("._-")
    return s or f"novel_{int(time.time())}"


DEFAULT_FORBIDDEN_WORDS = (
    "ไม่ใช่แค่...แต่คือ...\n"
    "ท่ามกลางความเงียบงันที่แผ่ซ่าน\n"
    "หัวใจเต้นรัวราวกับจะหลุดออกจากอก\n"
    "รอยยิ้มบาง ๆ ที่ยากจะคาดเดา\n"
    "ราวกับเวลาหยุดหมุน\n"
    "ในที่สุดเขาก็เข้าใจแล้วว่า"
)


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, ddl: str) -> None:
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def init_db(db_path: Path = DB_PATH) -> None:
    conn = get_conn(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS novels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL DEFAULT 'นิยายเรื่องใหม่',
                subtitle TEXT NOT NULL DEFAULT '',
                genre TEXT NOT NULL DEFAULT 'นิยายร่วมสมัย / ดราม่า',
                pov TEXT NOT NULL DEFAULT 'บุรุษที่ 3 (จำกัดมุมมองตัวเอก)',
                tone TEXT NOT NULL DEFAULT 'ละเมียดละไม อ่านลื่น ชวนติดตาม',
                synopsis TEXT NOT NULL DEFAULT '',
                world_notes TEXT NOT NULL DEFAULT '',
                style_notes TEXT NOT NULL DEFAULT '',
                story_memory TEXT NOT NULL DEFAULT '',
                open_threads_json TEXT NOT NULL DEFAULT '[]',
                premise TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                name TEXT NOT NULL DEFAULT '',
                role TEXT NOT NULL DEFAULT 'ตัวละครรอง',
                tier TEXT NOT NULL DEFAULT 'supporting',
                status TEXT NOT NULL DEFAULT 'active',
                traits TEXT NOT NULL DEFAULT '',
                speech_style TEXT NOT NULL DEFAULT '',
                current_state TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_characters_novel ON characters(novel_id, sort_order);

            CREATE TABLE IF NOT EXISTS chapters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                number INTEGER NOT NULL DEFAULT 1,
                volume INTEGER NOT NULL DEFAULT 1,
                arc TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                setting TEXT NOT NULL DEFAULT '',
                mood TEXT NOT NULL DEFAULT '',
                beat TEXT NOT NULL DEFAULT '',
                summary TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                char_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'outline',
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_chapters_novel ON chapters(novel_id, number);

            CREATE TABLE IF NOT EXISTS chapter_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chapter_id INTEGER NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                label TEXT NOT NULL DEFAULT 'Auto Snapshot',
                content TEXT NOT NULL DEFAULT '',
                char_count INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_versions_chapter ON chapter_versions(chapter_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS lorebook (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                category TEXT NOT NULL DEFAULT 'สถานที่',
                name TEXT NOT NULL DEFAULT '',
                keywords TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_lorebook_novel ON lorebook(novel_id, sort_order);

            CREATE TABLE IF NOT EXISTS relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                source_name TEXT NOT NULL DEFAULT '',
                target_name TEXT NOT NULL DEFAULT '',
                rel_type TEXT NOT NULL DEFAULT 'พันธมิตร',
                description TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_rel_novel ON relationships(novel_id);

            CREATE TABLE IF NOT EXISTS timeline_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                chapter_number INTEGER NOT NULL DEFAULT 1,
                date_label TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_timeline_novel ON timeline_events(novel_id, sort_order, chapter_number);

            CREATE VIRTUAL TABLE IF NOT EXISTS chapters_fts USING fts5(
                title,
                beat,
                content,
                summary,
                content='chapters',
                content_rowid='id',
                tokenize='trigram'
            );

            CREATE TRIGGER IF NOT EXISTS chapters_ai AFTER INSERT ON chapters BEGIN
                INSERT INTO chapters_fts(rowid, title, beat, content, summary)
                VALUES (new.id, new.title, new.beat, new.content, new.summary);
            END;
            CREATE TRIGGER IF NOT EXISTS chapters_ad AFTER DELETE ON chapters BEGIN
                INSERT INTO chapters_fts(chapters_fts, rowid, title, beat, content, summary)
                VALUES ('delete', old.id, old.title, old.beat, old.content, old.summary);
            END;
            CREATE TRIGGER IF NOT EXISTS chapters_au AFTER UPDATE OF title, beat, content, summary ON chapters BEGIN
                INSERT INTO chapters_fts(chapters_fts, rowid, title, beat, content, summary)
                VALUES ('delete', old.id, old.title, old.beat, old.content, old.summary);
                INSERT INTO chapters_fts(rowid, title, beat, content, summary)
                VALUES (new.id, new.title, new.beat, new.content, new.summary);
            END;
            """
        )
        # Safe v3 schema migrations for existing databases
        _ensure_column(conn, "novels", "style_sample", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "novels", "forbidden_words", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "novels", "title_style", "TEXT NOT NULL DEFAULT 'สั้นคม ชวนสงสัย (2-6 คำ)'")
        _ensure_column(conn, "novels", "llm_temperature", "REAL NOT NULL DEFAULT 0.76")
        _ensure_column(conn, "novels", "llm_num_ctx", "INTEGER NOT NULL DEFAULT 16384")
        _ensure_column(conn, "novels", "auto_polish", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "novels", "reference_files_json", "TEXT NOT NULL DEFAULT '[]'")
        conn.commit()
    finally:
        conn.close()

    # Auto-import legacy JSON novels on first launch if DB is empty
    if NOVELS_DIR.exists():
        conn = get_conn(db_path)
        try:
            count = conn.execute("SELECT COUNT(*) FROM novels").fetchone()[0]
        finally:
            conn.close()
        if count == 0:
            for p in sorted(NOVELS_DIR.glob("*.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    import_novel_dict(data, slug=p.stem, db_path=db_path)
                except Exception:
                    pass


def _unique_slug(conn: sqlite3.Connection, base: str) -> str:
    cand = slugify(base)
    if not conn.execute("SELECT 1 FROM novels WHERE slug=?", (cand,)).fetchone():
        return cand
    i = 2
    while conn.execute("SELECT 1 FROM novels WHERE slug=?", (f"{cand}_{i}",)).fetchone():
        i += 1
    return f"{cand}_{i}"


def list_novels(db_path: Path = DB_PATH) -> list[dict]:
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            """
            SELECT n.id, n.slug, n.title, n.genre, n.updated_at,
                   COUNT(c.id) AS chapters,
                   COALESCE(SUM(CASE WHEN c.char_count > 0 THEN 1 ELSE 0 END), 0) AS written_chapters,
                   COALESCE(SUM(c.char_count), 0) AS total_chars
            FROM novels n
            LEFT JOIN chapters c ON c.novel_id = n.id
            GROUP BY n.id
            ORDER BY n.updated_at DESC, n.id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_novel(data: dict | None = None, slug: str = "", db_path: Path = DB_PATH) -> int:
    d = data or {}
    now = int(time.time())
    conn = get_conn(db_path)
    try:
        use_slug = _unique_slug(conn, slug or d.get("title") or "my_novel")
        cur = conn.execute(
            """
            INSERT INTO novels(slug, title, subtitle, genre, pov, tone, synopsis, world_notes, style_notes,
                               story_memory, open_threads_json, premise, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                use_slug,
                (d.get("title") or "นิยายเรื่องใหม่").strip(),
                (d.get("subtitle") or "").strip(),
                (d.get("genre") or "นิยายร่วมสมัย / ดราม่า").strip(),
                (d.get("pov") or "บุรุษที่ 3 (จำกัดมุมมองตัวเอก)").strip(),
                (d.get("tone") or "ละเมียดละไม อ่านลื่น ชวนติดตาม").strip(),
                d.get("synopsis") or "",
                d.get("world_notes") or "",
                d.get("style_notes") or "",
                d.get("story_memory") or "",
                json.dumps(d.get("open_threads") or [], ensure_ascii=False),
                d.get("premise") or "",
                now,
                now,
            ),
        )
        novel_id = int(cur.lastrowid)
        # Default 1 starter chapter if none provided
        if not d.get("chapters"):
            conn.execute(
                """
                INSERT INTO chapters(novel_id, number, volume, arc, title, setting, mood, beat, summary, content, char_count, status, updated_at)
                VALUES (?, 1, 1, '', 'บทนำ', '', '', '', '', '', 0, 'outline', ?)
                """,
                (novel_id, now),
            )
        conn.commit()
        return novel_id
    finally:
        conn.close()


def delete_novel(novel_id: int, db_path: Path = DB_PATH) -> None:
    conn = get_conn(db_path)
    try:
        conn.execute("DELETE FROM novels WHERE id=?", (novel_id,))
        conn.commit()
    finally:
        conn.close()


def get_novel_meta(novel_id: int, db_path: Path = DB_PATH) -> dict | None:
    """Fast load: metadata + characters + chapter list WITHOUT chapter prose or version blobs."""
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT * FROM novels WHERE id=?", (novel_id,)).fetchone()
        if not row:
            return None
        novel = dict(row)
        try:
            novel["open_threads"] = json.loads(novel.pop("open_threads_json", "[]") or "[]")
        except Exception:
            novel["open_threads"] = []
        try:
            novel["reference_files"] = json.loads(novel.pop("reference_files_json", "[]") or "[]")
        except Exception:
            novel["reference_files"] = []

        chars = conn.execute(
            "SELECT * FROM characters WHERE novel_id=? ORDER BY sort_order ASC, id ASC",
            (novel_id,),
        ).fetchall()
        novel["characters"] = [dict(c) for c in chars]

        chapters = conn.execute(
            """
            SELECT id, novel_id, number, volume, arc, title, setting, mood, char_count, status, updated_at
            FROM chapters WHERE novel_id=? ORDER BY number ASC, id ASC
            """,
            (novel_id,),
        ).fetchall()
        novel["chapters"] = [dict(c) for c in chapters]

        lore = conn.execute(
            "SELECT * FROM lorebook WHERE novel_id=? ORDER BY sort_order ASC, id ASC",
            (novel_id,),
        ).fetchall()
        novel["lorebook"] = [dict(l) for l in lore]

        rels = conn.execute(
            "SELECT * FROM relationships WHERE novel_id=? ORDER BY id ASC",
            (novel_id,),
        ).fetchall()
        novel["relationships"] = [dict(r) for r in rels]

        tl = conn.execute(
            "SELECT * FROM timeline_events WHERE novel_id=? ORDER BY sort_order ASC, chapter_number ASC, id ASC",
            (novel_id,),
        ).fetchall()
        novel["timeline"] = [dict(t) for t in tl]
        return novel
    finally:
        conn.close()


def update_novel_meta(novel_id: int, data: dict, db_path: Path = DB_PATH) -> None:
    now = int(time.time())
    conn = get_conn(db_path)
    try:
        conn.execute(
            """
            UPDATE novels
            SET title=?, subtitle=?, genre=?, pov=?, tone=?, synopsis=?, world_notes=?, style_notes=?,
                story_memory=?, open_threads_json=?, style_sample=?, forbidden_words=?, title_style=?,
                llm_temperature=?, llm_num_ctx=?, auto_polish=?, reference_files_json=?, updated_at=?
            WHERE id=?
            """,
            (
                (data.get("title") or "").strip(),
                (data.get("subtitle") or "").strip(),
                (data.get("genre") or "").strip(),
                (data.get("pov") or "").strip(),
                (data.get("tone") or "").strip(),
                data.get("synopsis") or "",
                data.get("world_notes") or "",
                data.get("style_notes") or "",
                data.get("story_memory") or "",
                json.dumps(data.get("open_threads") or [], ensure_ascii=False),
                data.get("style_sample") or "",
                data.get("forbidden_words") or "",
                (data.get("title_style") or "สั้นคม ชวนสงสัย (2-6 คำ)").strip(),
                float(data.get("llm_temperature") if data.get("llm_temperature") is not None else 0.76),
                int(data.get("llm_num_ctx") or 16384),
                1 if data.get("auto_polish") else 0,
                json.dumps(data.get("reference_files") or [], ensure_ascii=False),
                now,
                novel_id,
            ),
        )
        if "characters" in data and isinstance(data["characters"], list):
            conn.execute("DELETE FROM characters WHERE novel_id=?", (novel_id,))
            for idx, c in enumerate(data["characters"]):
                conn.execute(
                    """
                    INSERT INTO characters(novel_id, name, role, tier, status, traits, speech_style, current_state, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        (c.get("name") or "").strip(),
                        (c.get("role") or "ตัวละครรอง").strip(),
                        (c.get("tier") or "supporting").strip(),
                        (c.get("status") or "active").strip(),
                        (c.get("traits") or "").strip(),
                        (c.get("speech_style") or "").strip(),
                        (c.get("current_state") or "").strip(),
                        idx,
                    ),
                )
        if "lorebook" in data and isinstance(data["lorebook"], list):
            conn.execute("DELETE FROM lorebook WHERE novel_id=?", (novel_id,))
            for idx, l in enumerate(data["lorebook"]):
                conn.execute(
                    """
                    INSERT INTO lorebook(novel_id, category, name, keywords, content, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        (l.get("category") or "สถานที่").strip(),
                        (l.get("name") or "").strip(),
                        (l.get("keywords") or "").strip(),
                        (l.get("content") or "").strip(),
                        idx,
                    ),
                )
        if "relationships" in data and isinstance(data["relationships"], list):
            conn.execute("DELETE FROM relationships WHERE novel_id=?", (novel_id,))
            for r in data["relationships"]:
                conn.execute(
                    """
                    INSERT INTO relationships(novel_id, source_name, target_name, rel_type, description)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        (r.get("source_name") or "").strip(),
                        (r.get("target_name") or "").strip(),
                        (r.get("rel_type") or "พันธมิตร").strip(),
                        (r.get("description") or "").strip(),
                    ),
                )
        if "timeline" in data and isinstance(data["timeline"], list):
            conn.execute("DELETE FROM timeline_events WHERE novel_id=?", (novel_id,))
            for idx, t in enumerate(data["timeline"]):
                conn.execute(
                    """
                    INSERT INTO timeline_events(novel_id, chapter_number, date_label, title, description, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        int(t.get("chapter_number") or 1),
                        (t.get("date_label") or "").strip(),
                        (t.get("title") or "").strip(),
                        (t.get("description") or "").strip(),
                        idx,
                    ),
                )
        conn.commit()
    finally:
        conn.close()


def get_chapter(chapter_id: int, db_path: Path = DB_PATH) -> dict | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_chapter(novel_id: int, data: dict | None = None, db_path: Path = DB_PATH) -> dict:
    d = data or {}
    now = int(time.time())
    conn = get_conn(db_path)
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(number), 0) AS max_n, COALESCE(MAX(volume), 1) AS max_v FROM chapters WHERE novel_id=?",
            (novel_id,),
        ).fetchone()
        next_num = int(row["max_n"]) + 1
        vol = int(d.get("volume") or row["max_v"] or 1)
        content = d.get("content") or ""
        char_count = len(content.strip())
        status = d.get("status") or ("draft" if char_count > 0 else "outline")
        cur = conn.execute(
            """
            INSERT INTO chapters(novel_id, number, volume, arc, title, setting, mood, beat, summary, content, char_count, status, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                novel_id,
                next_num,
                vol,
                (d.get("arc") or "").strip(),
                (d.get("title") or f"ตอนที่ {next_num}").strip(),
                (d.get("setting") or "").strip(),
                (d.get("mood") or "").strip(),
                d.get("beat") or "",
                d.get("summary") or "",
                content,
                char_count,
                status,
                now,
            ),
        )
        conn.execute("UPDATE novels SET updated_at=? WHERE id=?", (now, novel_id))
        conn.commit()
        ch_id = int(cur.lastrowid)
        return dict(conn.execute("SELECT * FROM chapters WHERE id=?", (ch_id,)).fetchone())
    finally:
        conn.close()


def add_chapter_snapshot(conn: sqlite3.Connection, chapter_id: int, novel_id: int, content: str, label: str) -> None:
    trimmed = (content or "").strip()
    if not trimmed:
        return
    # Avoid duplicate consecutive snapshots with identical content
    last = conn.execute(
        "SELECT content FROM chapter_versions WHERE chapter_id=? ORDER BY id DESC LIMIT 1",
        (chapter_id,),
    ).fetchone()
    if last and last["content"] == content:
        return
    conn.execute(
        """
        INSERT INTO chapter_versions(chapter_id, novel_id, label, content, char_count, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (chapter_id, novel_id, label, content, len(trimmed), int(time.time())),
    )
    # Prune old versions beyond MAX_VERSIONS_PER_CHAPTER
    conn.execute(
        """
        DELETE FROM chapter_versions
        WHERE chapter_id=? AND id NOT IN (
            SELECT id FROM chapter_versions WHERE chapter_id=? ORDER BY id DESC LIMIT ?
        )
        """,
        (chapter_id, chapter_id, MAX_VERSIONS_PER_CHAPTER),
    )


def save_chapter(
    chapter_id: int,
    fields: dict,
    *,
    snapshot_label: str | None = None,
    db_path: Path = DB_PATH,
) -> dict | None:
    """Instant < 1 ms single-chapter update."""
    now = int(time.time())
    conn = get_conn(db_path)
    try:
        cur = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if not cur:
            return None
        if snapshot_label:
            add_chapter_snapshot(conn, chapter_id, int(cur["novel_id"]), cur["content"], snapshot_label)

        title = fields.get("title", cur["title"])
        volume = int(fields.get("volume", cur["volume"]) or 1)
        arc = fields.get("arc", cur["arc"])
        setting = fields.get("setting", cur["setting"])
        mood = fields.get("mood", cur["mood"])
        beat = fields.get("beat", cur["beat"])
        summary = fields.get("summary", cur["summary"])
        content = fields.get("content", cur["content"])
        char_count = len((content or "").strip())
        status = fields.get("status") or cur["status"]
        if char_count > 0 and status == "outline":
            status = "draft"

        conn.execute(
            """
            UPDATE chapters
            SET volume=?, arc=?, title=?, setting=?, mood=?, beat=?, summary=?, content=?, char_count=?, status=?, updated_at=?
            WHERE id=?
            """,
            (volume, arc, title, setting, mood, beat, summary, content, char_count, status, now, chapter_id),
        )
        conn.execute("UPDATE novels SET updated_at=? WHERE id=?", (now, cur["novel_id"]))
        conn.commit()
        return dict(conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone())
    finally:
        conn.close()


def _renumber_chapters(conn: sqlite3.Connection, novel_id: int) -> None:
    rows = conn.execute("SELECT id FROM chapters WHERE novel_id=? ORDER BY number ASC, id ASC", (novel_id,)).fetchall()
    for idx, r in enumerate(rows, start=1):
        conn.execute("UPDATE chapters SET number=? WHERE id=?", (idx, r["id"]))


def delete_chapter(chapter_id: int, db_path: Path = DB_PATH) -> int | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT novel_id FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if not row:
            return None
        novel_id = int(row["novel_id"])
        conn.execute("DELETE FROM chapters WHERE id=?", (chapter_id,))
        _renumber_chapters(conn, novel_id)
        conn.execute("UPDATE novels SET updated_at=? WHERE id=?", (int(time.time()), novel_id))
        conn.commit()
        return novel_id
    finally:
        conn.close()


def move_chapter(chapter_id: int, direction: int, db_path: Path = DB_PATH) -> int | None:
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT id, novel_id, number FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if not row:
            return None
        novel_id = int(row["novel_id"])
        rows = conn.execute("SELECT id FROM chapters WHERE novel_id=? ORDER BY number ASC, id ASC", (novel_id,)).fetchall()
        ids = [r["id"] for r in rows]
        idx = ids.index(chapter_id)
        target = idx + (-1 if direction < 0 else 1)
        if 0 <= target < len(ids):
            ids[idx], ids[target] = ids[target], ids[idx]
            for new_num, cid in enumerate(ids, start=1):
                conn.execute("UPDATE chapters SET number=? WHERE id=?", (new_num, cid))
            conn.commit()
        return novel_id
    finally:
        conn.close()


def list_chapter_versions(chapter_id: int, db_path: Path = DB_PATH) -> list[dict]:
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            "SELECT id, chapter_id, label, char_count, created_at, substr(content, 1, 180) AS preview FROM chapter_versions WHERE chapter_id=? ORDER BY id DESC",
            (chapter_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def restore_chapter_version(chapter_id: int, version_id: int, db_path: Path = DB_PATH) -> dict | None:
    conn = get_conn(db_path)
    try:
        ver = conn.execute(
            "SELECT * FROM chapter_versions WHERE id=? AND chapter_id=?",
            (version_id, chapter_id),
        ).fetchone()
        cur = conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone()
        if not ver or not cur:
            return None
        # Save current content as a safety snapshot before restoring
        add_chapter_snapshot(conn, chapter_id, int(cur["novel_id"]), cur["content"], "ก่อนกู้คืนเวอร์ชั่น")
        content = ver["content"]
        conn.execute(
            "UPDATE chapters SET content=?, char_count=?, updated_at=? WHERE id=?",
            (content, len(content.strip()), int(time.time()), chapter_id),
        )
        conn.commit()
        return dict(conn.execute("SELECT * FROM chapters WHERE id=?", (chapter_id,)).fetchone())
    finally:
        conn.close()


def search_novel(novel_id: int, query: str, limit: int = 30, db_path: Path = DB_PATH) -> dict:
    """Instant full-text Thai search across chapters (FTS5 trigram + short-query fallback) and characters."""
    q = (query or "").strip()
    if not q:
        return {"chapters": [], "characters": []}

    conn = get_conn(db_path)
    try:
        ch_results = []
        # FTS5 trigram needs >= 3 chars; for 1-2 char queries use fast INSTR
        if len(q) >= 3:
            fts_q = '"' + q.replace('"', '""') + '"'
            try:
                rows = conn.execute(
                    """
                    SELECT c.id, c.number, c.volume, c.title,
                           snippet(chapters_fts, 2, '【', '】', '...', 24) AS snippet_content,
                           snippet(chapters_fts, 1, '【', '】', '...', 18) AS snippet_beat
                    FROM chapters_fts
                    JOIN chapters c ON c.id = chapters_fts.rowid
                    WHERE c.novel_id = ? AND chapters_fts MATCH ?
                    ORDER BY c.number ASC
                    LIMIT ?
                    """,
                    (novel_id, fts_q, limit),
                ).fetchall()
                for r in rows:
                    snip = r["snippet_content"] or r["snippet_beat"] or ""
                    ch_results.append({
                        "id": r["id"],
                        "number": r["number"],
                        "volume": r["volume"],
                        "title": r["title"],
                        "snippet": snip,
                    })
            except sqlite3.OperationalError:
                pass

        if not ch_results:
            like = f"%{q}%"
            rows = conn.execute(
                """
                SELECT id, number, volume, title, content, beat
                FROM chapters
                WHERE novel_id=? AND (title LIKE ? OR beat LIKE ? OR content LIKE ? OR summary LIKE ?)
                ORDER BY number ASC
                LIMIT ?
                """,
                (novel_id, like, like, like, like, limit),
            ).fetchall()
            ql = q.lower()
            for r in rows:
                hay = r["content"] or r["beat"] or ""
                idx = hay.lower().find(ql)
                if idx >= 0:
                    s = max(0, idx - 45)
                    e = min(len(hay), idx + len(q) + 65)
                    snip = ("..." if s > 0 else "") + hay[s:idx] + f"【{hay[idx:idx+len(q)]}】" + hay[idx+len(q):e] + ("..." if e < len(hay) else "")
                else:
                    snip = hay[:110]
                ch_results.append({
                    "id": r["id"],
                    "number": r["number"],
                    "volume": r["volume"],
                    "title": r["title"],
                    "snippet": snip,
                })

        like = f"%{q}%"
        char_rows = conn.execute(
            """
            SELECT id, name, role, tier, traits, current_state
            FROM characters
            WHERE novel_id=? AND (name LIKE ? OR role LIKE ? OR traits LIKE ? OR current_state LIKE ?)
            ORDER BY sort_order ASC
            LIMIT 20
            """,
            (novel_id, like, like, like, like),
        ).fetchall()
        return {"chapters": ch_results, "characters": [dict(r) for r in char_rows]}
    finally:
        conn.close()


def export_novel_dict(novel_id: int, db_path: Path = DB_PATH) -> dict | None:
    """Exports full novel JSON dict (for novel_writer.py, exporter.py, or JSON backup)."""
    conn = get_conn(db_path)
    try:
        row = conn.execute("SELECT * FROM novels WHERE id=?", (novel_id,)).fetchone()
        if not row:
            return None
        try:
            open_threads = json.loads(row["open_threads_json"] or "[]")
        except Exception:
            open_threads = []
        try:
            reference_files = json.loads(row["reference_files_json"] or "[]")
        except Exception:
            reference_files = []
        chars = [
            {
                "name": c["name"],
                "role": c["role"],
                "tier": c["tier"],
                "status": c["status"],
                "traits": c["traits"],
                "speech_style": c["speech_style"],
                "current_state": c["current_state"],
            }
            for c in conn.execute("SELECT * FROM characters WHERE novel_id=? ORDER BY sort_order ASC, id ASC", (novel_id,)).fetchall()
        ]
        chapters = [
            {
                "id": c["id"],
                "number": c["number"],
                "volume": c["volume"],
                "arc": c["arc"],
                "title": c["title"],
                "setting": c["setting"],
                "mood": c["mood"],
                "beat": c["beat"],
                "summary": c["summary"],
                "content": c["content"],
                "char_count": c["char_count"],
                "status": c["status"],
            }
            for c in conn.execute("SELECT * FROM chapters WHERE novel_id=? ORDER BY number ASC, id ASC", (novel_id,)).fetchall()
        ]
        lorebook = [
            {"category": l["category"], "name": l["name"], "keywords": l["keywords"], "content": l["content"]}
            for l in conn.execute("SELECT * FROM lorebook WHERE novel_id=? ORDER BY sort_order ASC, id ASC", (novel_id,)).fetchall()
        ]
        relationships = [
            {"source_name": r["source_name"], "target_name": r["target_name"], "rel_type": r["rel_type"], "description": r["description"]}
            for r in conn.execute("SELECT * FROM relationships WHERE novel_id=? ORDER BY id ASC", (novel_id,)).fetchall()
        ]
        timeline = [
            {"chapter_number": t["chapter_number"], "date_label": t["date_label"], "title": t["title"], "description": t["description"]}
            for t in conn.execute("SELECT * FROM timeline_events WHERE novel_id=? ORDER BY sort_order ASC, chapter_number ASC, id ASC", (novel_id,)).fetchall()
        ]
        return {
            "id": row["id"],
            "slug": row["slug"],
            "title": row["title"],
            "subtitle": row["subtitle"],
            "genre": row["genre"],
            "pov": row["pov"],
            "tone": row["tone"],
            "synopsis": row["synopsis"],
            "world_notes": row["world_notes"],
            "style_notes": row["style_notes"],
            "story_memory": row["story_memory"],
            "open_threads": open_threads,
            "reference_files": reference_files,
            "style_sample": row["style_sample"],
            "forbidden_words": row["forbidden_words"],
            "title_style": row["title_style"],
            "llm_temperature": row["llm_temperature"],
            "llm_num_ctx": row["llm_num_ctx"],
            "auto_polish": bool(row["auto_polish"]),
            "premise": row["premise"],
            "characters": chars,
            "lorebook": lorebook,
            "relationships": relationships,
            "timeline": timeline,
            "chapters": chapters,
        }
    finally:
        conn.close()


def import_novel_dict(data: dict, *, novel_id: int | None = None, slug: str = "", snapshot_label: str | None = None, db_path: Path = DB_PATH) -> int:
    """Creates or updates a novel in SQLite from a novel JSON dict (used after AI runs or JSON import)."""
    now = int(time.time())
    conn = get_conn(db_path)
    try:
        if novel_id is None:
            use_slug = _unique_slug(conn, slug or data.get("slug") or data.get("title") or "novel")
            cur = conn.execute(
                """
                INSERT INTO novels(slug, title, subtitle, genre, pov, tone, synopsis, world_notes, style_notes,
                                   story_memory, open_threads_json, premise, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    use_slug,
                    (data.get("title") or "นิยายเรื่องใหม่").strip(),
                    (data.get("subtitle") or "").strip(),
                    (data.get("genre") or "นิยายร่วมสมัย / ดราม่า").strip(),
                    (data.get("pov") or "บุรุษที่ 3 (จำกัดมุมมองตัวเอก)").strip(),
                    (data.get("tone") or "ละเมียดละไม อ่านลื่น ชวนติดตาม").strip(),
                    data.get("synopsis") or "",
                    data.get("world_notes") or "",
                    data.get("style_notes") or "",
                    data.get("story_memory") or "",
                    json.dumps(data.get("open_threads") or [], ensure_ascii=False),
                    data.get("premise") or "",
                    now,
                    now,
                ),
            )
            novel_id = int(cur.lastrowid)
        else:
            conn.execute(
                """
                UPDATE novels
                SET title=?, subtitle=?, genre=?, pov=?, tone=?, synopsis=?, world_notes=?, style_notes=?,
                    story_memory=?, open_threads_json=?, updated_at=?
                WHERE id=?
                """,
                (
                    (data.get("title") or "นิยายเรื่องใหม่").strip(),
                    (data.get("subtitle") or "").strip(),
                    (data.get("genre") or "").strip(),
                    (data.get("pov") or "").strip(),
                    (data.get("tone") or "").strip(),
                    data.get("synopsis") or "",
                    data.get("world_notes") or "",
                    data.get("style_notes") or "",
                    data.get("story_memory") or "",
                    json.dumps(data.get("open_threads") or [], ensure_ascii=False),
                    now,
                    novel_id,
                ),
            )

        # Sync characters
        conn.execute("DELETE FROM characters WHERE novel_id=?", (novel_id,))
        for idx, c in enumerate(data.get("characters") or []):
            conn.execute(
                """
                INSERT INTO characters(novel_id, name, role, tier, status, traits, speech_style, current_state, sort_order)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    novel_id,
                    (c.get("name") or "").strip(),
                    (c.get("role") or "ตัวละครรอง").strip(),
                    (c.get("tier") or ("main" if idx < 4 else "supporting")).strip(),
                    (c.get("status") or "active").strip(),
                    (c.get("traits") or "").strip(),
                    (c.get("speech_style") or "").strip(),
                    (c.get("current_state") or "").strip(),
                    idx,
                ),
            )

        # Sync lorebook, relationships, timeline if provided in imported dict
        if isinstance(data.get("lorebook"), list):
            conn.execute("DELETE FROM lorebook WHERE novel_id=?", (novel_id,))
            for idx, l in enumerate(data["lorebook"]):
                conn.execute(
                    "INSERT INTO lorebook(novel_id, category, name, keywords, content, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
                    (novel_id, (l.get("category") or "สถานที่").strip(), (l.get("name") or "").strip(), (l.get("keywords") or "").strip(), (l.get("content") or "").strip(), idx),
                )
        if isinstance(data.get("relationships"), list):
            conn.execute("DELETE FROM relationships WHERE novel_id=?", (novel_id,))
            for r in data["relationships"]:
                conn.execute(
                    "INSERT INTO relationships(novel_id, source_name, target_name, rel_type, description) VALUES (?, ?, ?, ?, ?)",
                    (novel_id, (r.get("source_name") or "").strip(), (r.get("target_name") or "").strip(), (r.get("rel_type") or "พันธมิตร").strip(), (r.get("description") or "").strip()),
                )
        if isinstance(data.get("timeline"), list):
            conn.execute("DELETE FROM timeline_events WHERE novel_id=?", (novel_id,))
            for idx, t in enumerate(data["timeline"]):
                conn.execute(
                    "INSERT INTO timeline_events(novel_id, chapter_number, date_label, title, description, sort_order) VALUES (?, ?, ?, ?, ?, ?)",
                    (novel_id, int(t.get("chapter_number") or 1), (t.get("date_label") or "").strip(), (t.get("title") or "").strip(), (t.get("description") or "").strip(), idx),
                )
        # Update v3 prose/LLM fields if present
        conn.execute(
            """
            UPDATE novels
            SET style_sample=?, forbidden_words=?, title_style=?, llm_temperature=?, llm_num_ctx=?, auto_polish=?, reference_files_json=?
            WHERE id=?
            """,
            (
                data.get("style_sample") or "",
                DEFAULT_FORBIDDEN_WORDS if "forbidden_words" not in data else (data["forbidden_words"] or ""),
                (data.get("title_style") or "สั้นคม ชวนสงสัย (2-6 คำ)").strip(),
                float(data.get("llm_temperature") if data.get("llm_temperature") is not None else 0.76),
                int(data.get("llm_num_ctx") or 16384),
                1 if data.get("auto_polish") else 0,
                json.dumps(data.get("reference_files") or [], ensure_ascii=False),
                novel_id,
            ),
        )

        # Sync chapters in-place by id or number so version history stays attached!
        existing_rows = conn.execute("SELECT id, number, content FROM chapters WHERE novel_id=?", (novel_id,)).fetchall()
        by_id = {r["id"]: r for r in existing_rows}
        by_num = {r["number"]: r for r in existing_rows}

        for idx, ch in enumerate(data.get("chapters") or [], start=1):
            content = ch.get("content") or ""
            char_count = len(content.strip())
            status = ch.get("status") or ("draft" if char_count > 0 else "outline")
            match = by_id.get(ch.get("id")) or by_num.get(idx)
            if match:
                if snapshot_label and match["content"] != content and (match["content"] or "").strip():
                    add_chapter_snapshot(conn, int(match["id"]), novel_id, match["content"], snapshot_label)
                conn.execute(
                    """
                    UPDATE chapters
                    SET number=?, volume=?, arc=?, title=?, setting=?, mood=?, beat=?, summary=?, content=?, char_count=?, status=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        idx,
                        int(ch.get("volume") or 1),
                        (ch.get("arc") or "").strip(),
                        (ch.get("title") or f"ตอนที่ {idx}").strip(),
                        (ch.get("setting") or "").strip(),
                        (ch.get("mood") or "").strip(),
                        ch.get("beat") or "",
                        ch.get("summary") or "",
                        content,
                        char_count,
                        status,
                        now,
                        match["id"],
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO chapters(novel_id, number, volume, arc, title, setting, mood, beat, summary, content, char_count, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        idx,
                        int(ch.get("volume") or 1),
                        (ch.get("arc") or "").strip(),
                        (ch.get("title") or f"ตอนที่ {idx}").strip(),
                        (ch.get("setting") or "").strip(),
                        (ch.get("mood") or "").strip(),
                        ch.get("beat") or "",
                        ch.get("summary") or "",
                        content,
                        char_count,
                        status,
                        now,
                    ),
                )

        conn.commit()
        return novel_id
    finally:
        conn.close()


def sync_job_result(
    novel_id: int,
    updated: dict,
    baseline: dict,
    *,
    snapshot_label: str | None = None,
    db_path: Path = DB_PATH,
) -> int:
    """Merges only AI-changed fields (memory, new/updated chars, changed/new chapters) so concurrent user edits stay intact."""
    now = int(time.time())
    conn = get_conn(db_path)
    try:
        mem = updated.get("story_memory") or ""
        threads = updated.get("open_threads") or []
        if mem != (baseline.get("story_memory") or "") or threads != (baseline.get("open_threads") or []):
            conn.execute(
                "UPDATE novels SET story_memory=?, open_threads_json=?, updated_at=? WHERE id=?",
                (mem, json.dumps(threads, ensure_ascii=False), now, novel_id),
            )

        base_chars = {(c.get("name") or "").strip().lower(): c for c in (baseline.get("characters") or [])}
        existing_chars = {
            (r["name"] or "").strip().lower(): r["id"]
            for r in conn.execute("SELECT id, name FROM characters WHERE novel_id=?", (novel_id,)).fetchall()
        }
        next_sort = len(existing_chars)
        for c in updated.get("characters") or []:
            key = (c.get("name") or "").strip().lower()
            if not key:
                continue
            if key not in existing_chars:
                conn.execute(
                    """
                    INSERT INTO characters(novel_id, name, role, tier, status, traits, speech_style, current_state, sort_order)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        (c.get("name") or "").strip(),
                        (c.get("role") or "ตัวละครรอง").strip(),
                        (c.get("tier") or "supporting").strip(),
                        (c.get("status") or "active").strip(),
                        (c.get("traits") or "").strip(),
                        (c.get("speech_style") or "").strip(),
                        (c.get("current_state") or "").strip(),
                        next_sort,
                    ),
                )
                existing_chars[key] = -1
                next_sort += 1
            else:
                new_state = (c.get("current_state") or "").strip()
                old_state = (base_chars.get(key, {}).get("current_state") or "").strip()
                if new_state and new_state != old_state and existing_chars[key] > 0:
                    conn.execute("UPDATE characters SET current_state=? WHERE id=?", (new_state, existing_chars[key]))

        base_by_id = {c.get("id"): c for c in (baseline.get("chapters") or []) if c.get("id") is not None}
        base_by_num = {idx: c for idx, c in enumerate(baseline.get("chapters") or [], start=1)}
        existing_rows = conn.execute("SELECT id, number, content FROM chapters WHERE novel_id=?", (novel_id,)).fetchall()
        by_id = {r["id"]: r for r in existing_rows}
        by_num = {r["number"]: r for r in existing_rows}

        for idx, ch in enumerate(updated.get("chapters") or [], start=1):
            base_ch = base_by_id.get(ch.get("id")) or base_by_num.get(idx)
            content = ch.get("content") or ""
            summary = ch.get("summary") or ""
            if base_ch is not None and content == (base_ch.get("content") or "") and summary == (base_ch.get("summary") or ""):
                continue
            char_count = len(content.strip())
            status = ch.get("status") or ("draft" if char_count > 0 else "outline")
            match = by_id.get(ch.get("id")) or by_num.get(idx)
            if match:
                if snapshot_label and match["content"] != content and (match["content"] or "").strip():
                    add_chapter_snapshot(conn, int(match["id"]), novel_id, match["content"], snapshot_label)
                conn.execute(
                    "UPDATE chapters SET summary=?, content=?, char_count=?, status=?, updated_at=? WHERE id=?",
                    (summary, content, char_count, status, now, match["id"]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO chapters(novel_id, number, volume, arc, title, setting, mood, beat, summary, content, char_count, status, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        novel_id,
                        idx,
                        int(ch.get("volume") or 1),
                        (ch.get("arc") or "").strip(),
                        (ch.get("title") or f"ตอนที่ {idx}").strip(),
                        (ch.get("setting") or "").strip(),
                        (ch.get("mood") or "").strip(),
                        ch.get("beat") or "",
                        summary,
                        content,
                        char_count,
                        status,
                        now,
                    ),
                )
            conn.execute("UPDATE novels SET updated_at=? WHERE id=?", (now, novel_id))

        conn.commit()
        return novel_id
    finally:
        conn.close()
