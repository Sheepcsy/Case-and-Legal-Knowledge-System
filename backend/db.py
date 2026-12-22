import hashlib
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "backend/data/pilot.sqlite3"


def connect(path=DB):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS docs(
      id TEXT PRIMARY KEY, case_number TEXT, date TEXT, original_text TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS sources(
      file TEXT, batch INTEGER, pos INTEGER, doc TEXT, title TEXT,
      citations TEXT, raw_date TEXT, error TEXT, PRIMARY KEY(file,batch,pos));
    CREATE TABLE IF NOT EXISTS jobs(
      doc TEXT, version TEXT, stage TEXT, status TEXT, result TEXT,
      PRIMARY KEY(doc,version,stage));
    CREATE TABLE IF NOT EXISTS calls(
      doc TEXT, version TEXT, stage TEXT, status TEXT, input INTEGER, output INTEGER,
      created TEXT DEFAULT CURRENT_TIMESTAMP);
    CREATE VIEW IF NOT EXISTS cases AS
      SELECT id,json_extract(result,'$.title') title,case_number,date,original_text,
      json_extract(result,'$.category') category,json_extract(result,'$.summary') summary,
      json_extract(result,'$.mo_description') mo_description,
      json_extract(result,'$.mo_tags') mo_tags,json_extract(result,'$.evidence') evidence
      FROM docs JOIN jobs ON docs.id=jobs.doc
      WHERE stage='extract' AND status='ok' AND jobs.rowid=(
        SELECT max(j.rowid) FROM jobs j WHERE j.doc=docs.id AND j.stage='extract' AND j.status='ok');
    """)
    return con


def parse_date(value):
    try:
        month, day, year = value.replace(".", "").replace(",", "").split()
        index = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split().index(
            month[:3]
        )
        return date(int(year), index + 1, int(day)).isoformat()
    except ValueError:
        return None


def ingest(con, path=ROOT / "CourtListener_data.json"):
    raw = path.read_text(encoding="utf-8-sig")
    decoder = json.JSONDecoder()
    offset = batch = total = rejected = 0
    seen = set()
    with con:
        while offset < len(raw):
            if raw[offset].isspace():
                offset += 1
                continue
            rows, offset = decoder.raw_decode(raw, offset)
            if not isinstance(rows, list):
                raise ValueError("顶层必须是数组")
            batch += 1
            for pos, row in enumerate(rows, 1):
                total += 1
                if not isinstance(row, dict):
                    row = {}
                title, cite, when, body = [
                    row[k] if isinstance(row.get(k), str) else ""
                    for k in ("title", "citations", "time", "content")
                ]
                doc = None
                day = parse_date(when)
                errors = [
                    k
                    for k, v in zip(
                        ("title", "citations", "time", "content"),
                        (title.strip(), cite.strip(), day, body.strip()),
                    )
                    if not v
                ]
                if body.strip():
                    doc = hashlib.sha256(body.encode()).hexdigest()
                    seen.add(doc)
                    m = re.search(r"Docket Number:\s*([^\r\n]+)", cite)
                    con.execute(
                        "INSERT OR IGNORE INTO docs VALUES(?,?,?,?)",
                        (doc, m[1].strip() if m else None, day, body),
                    )
                else:
                    rejected += 1
                con.execute(
                    "INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?,?,?)",
                    (path.name, batch, pos, doc, title, cite, when, ",".join(errors)),
                )
    return dict(
        arrays=batch,
        raw=total,
        unique=len(seen),
        rejected=rejected,
        duplicates=total - rejected - len(seen),
    )


# Fixed docket prefixes, ordered for a three-document smoke test.
SAMPLE = [
    "25-4029",
    "2:23-cv-00250",
    "Ind No. 01363/21",
    "1-24-0931",
    "B346372",
    "1574 WDA 2025",
    "375773",
    "375583",
    "366046",
    "369703",
    "1-25-1999",
    "369 MDA 2026",
    "A174214",
    "Ind No. 01418/21",
    "Ind No. 71093/21",
    "DA 25-0303",
    "H053713",
    "26-3223",
    "60201-6",
    "61174-1",
    "278 MDA 2026",
    "645 EDA 2025",
    "2:22-cv-00642",
    "3:26-cv-03474",
    "3:26-cv-03384",
    "CVA26-001",
    "Ind No. 71608/23",
    "Ind No. 1481/21",
    "Ind No. 73970/23",
    "Ind No. 72584/24",
]


def sample(con, limit):
    for prefix in SAMPLE[:limit]:
        rows = con.execute(
            "SELECT * FROM docs WHERE case_number LIKE ?", (prefix + "%",)
        ).fetchall()
        if len(rows) != 1:
            raise ValueError(f"样本匹配数量异常 {prefix}: {len(rows)}")
        yield rows[0]
