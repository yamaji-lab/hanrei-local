# -*- coding: utf-8 -*-
"""DB の形と、判決1件を入れる関数。標準の SQLite と FTS5 だけを使う。"""
import datetime
import json
import os
import re
import sqlite3
import statistics
import urllib.parse
import zlib

from . import norm

SCHEMA_VERSION = 2  # 表の版。列を変えたら上げる（古い DB は build で作り直す）
COURT_HOST = "www.courts.go.jp"
HOME_ENV = "HANREI_LOCAL_HOME"  # 置き場（既定は ~/.hanrei-local）
DB_ENV = "HANREI_DB"            # DB だけ別の場所に置く時に指定する
CHUNK = 150_000   # 本文の1分割（元の文字数）。索引の語の列が大きくなりすぎない大きさ
OVERLAP = 1_000   # 分割の重なり。検索語の上限 norm.MAX_TERM より十分長く
KINDS = ("gist", "holding", "law", "name", "body")

SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE cases(
  case_id INTEGER PRIMARY KEY,      -- 裁判所サイトの ID
  decided_on TEXT,                  -- 西暦 YYYY-MM-DD
  decided_label TEXT,               -- 昭和38年9月26日
  court_name TEXT NOT NULL, court_level TEXT NOT NULL,
  categories TEXT NOT NULL,         -- 載っている判例集の区分（JSON 配列）
  case_number TEXT, case_number_key TEXT, case_name TEXT,
  result_type TEXT, result TEXT, citation TEXT, citation_key TEXT,
  orig_court TEXT, orig_case_number TEXT, orig_decided_on TEXT, orig_result TEXT,
  gist TEXT, holding TEXT, ref_law TEXT,
  field TEXT, right_type TEXT, lawsuit_type TEXT,
  text_status TEXT NOT NULL CHECK(text_status IN ('full','broken','none')),
  text_len INTEGER NOT NULL DEFAULT 0,
  variants TEXT,                    -- 区分ごとに値が違った欄（JSON）
  record_source TEXT NOT NULL DEFAULT 'dataset',  -- 行の出どころ（dataset・pack＝補充パック・contrib＝投稿・local＝手元）
  text_source TEXT,                 -- 本文の出どころ（読める本文が無い時は NULL）
  text_file TEXT,                   -- 本文を入れたパック・投稿・手元のファイル名
  fills TEXT,                       -- 空欄を埋めた欄ごとの出どころ（JSON。元データだけの判決は NULL）
  source_url TEXT,                  -- パック・投稿・手元の判決の URL（無ければ NULL）
  cited TEXT,                       -- 投稿者が書いた引用判例（JSON 配列。無ければ NULL）
  updated_at TEXT NOT NULL
);
CREATE INDEX ix_cases_date ON cases(decided_on);
CREATE INDEX ix_cases_number ON cases(case_number_key);
CREATE TABLE segs(seg_id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, kind TEXT NOT NULL, seq INTEGER NOT NULL);
CREATE INDEX ix_segs_case ON segs(case_id);
CREATE TABLE bodies(case_id INTEGER NOT NULL, seq INTEGER NOT NULL, z BLOB NOT NULL, PRIMARY KEY(case_id, seq)) WITHOUT ROWID;
CREATE VIRTUAL TABLE fts USING fts5(t, content='', columnsize=0, tokenize='ascii');
"""
# 判決文の中の引用（cites.py が判決から毎回作り直す）。raw＝見つけた表記（正規化の後の形）
CITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS case_cites(
  case_id INTEGER NOT NULL, cited_id INTEGER NOT NULL, how TEXT NOT NULL CHECK(how IN ('number','reporter','date')),
  raw TEXT NOT NULL, PRIMARY KEY(case_id, cited_id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_case_cites_cited ON case_cites(cited_id, case_id);
-- 判決文が引くが手元の判決と突き合わせられない物（cites --wanted の材料）。key＝番号・頁・日付のどれかの正規形
CREATE TABLE IF NOT EXISTS case_missing(
  case_id INTEGER NOT NULL, key TEXT NOT NULL, number TEXT, reporter TEXT, day TEXT, raw TEXT NOT NULL,
  PRIMARY KEY(case_id, key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_case_missing_key ON case_missing(key);
CREATE INDEX IF NOT EXISTS ix_case_missing_number ON case_missing(number);
CREATE INDEX IF NOT EXISTS ix_case_missing_reporter ON case_missing(reporter);
CREATE INDEX IF NOT EXISTS ix_case_missing_day ON case_missing(day);
"""
SCHEMA += CITE_SCHEMA

ERA = {"Meiji": ("明治", 1867), "Taisho": ("大正", 1911), "Showa": ("昭和", 1925), "Heisei": ("平成", 1988), "Reiwa": ("令和", 2018)}
ERA_JA = {v[0]: v[1] for v in ERA.values()}
ERA_SHORT = {"明": "明治", "大": "大正", "昭": "昭和", "平": "平成", "令": "令和"}
# 元号の始まり（改元の日）。decided_label を西暦から作るため
ERA_START = (("令和", "2019-05-01"), ("平成", "1989-01-08"), ("昭和", "1926-12-25"), ("大正", "1912-07-30"), ("明治", "1868-01-25"))  # 新しい順


def label_of(iso):
    """西暦の日付から「昭和38年9月26日」の形の表記を作る（元データの表記と同じ形。改元の日で切る）"""
    if not iso:
        return None
    for ja, start in ERA_START:
        if iso >= start:
            return "%s%d年%d月%d日" % (ja, int(iso[:4]) - int(start[:4]) + 1, int(iso[5:7]), int(iso[8:10]))
    return None


def court_id_of(url):
    """裁判所サイトの判例ページの URL から判決の ID を取る。形が違う・別のホストなら None。

    元データの詳細ページ（/app/hanrei_jp/detail3?id=）と PDF（/app/files/hanrei_jp/…/…_hanrei.pdf）と、
    この道具が使う形（/hanrei/<ID>/…/index.html、/assets/hanrei/hanrei-pdf-<ID>.pdf）を受ける。
    """
    try:
        u = urllib.parse.urlsplit(url or "")
    except ValueError:
        return None
    if u.scheme != "https" or u.hostname != COURT_HOST or u.port is not None:
        return None
    path = u.path
    if m := re.fullmatch(r"/hanrei/(\d+)/detail\d+/index\.html", path):
        return int(m.group(1))
    if m := re.fullmatch(r"/app/hanrei_jp/detail\d", path):
        ids = urllib.parse.parse_qs(u.query).get("id", [])
        return int(ids[0]) if len(ids) == 1 and ids[0].isdigit() else None
    if m := re.fullmatch(r"/app/files/hanrei_jp/\d+/0*(\d+)_hanrei\.pdf", path):
        return int(m.group(1))
    if m := re.fullmatch(r"/assets/hanrei/hanrei-pdf-(\d+)\.pdf", path):
        return int(m.group(1))
    return None


def home():
    """置き場。HANREI_LOCAL_HOME があればそれ、無ければ ~/.hanrei-local"""
    return os.environ.get(HOME_ENV) or os.path.join(os.path.expanduser("~"), ".hanrei-local")


def db_path():
    return os.environ.get(DB_ENV) or os.path.join(home(), "hanrei.db")


def repo_path():
    """元データの bare クローン（git clone --bare で作る）"""
    return os.path.join(home(), "data_set.git")


def date_of(d):
    if not d:
        return None, None
    ja, base = ERA[d["era"]]
    return _iso(base + d["year"], d["month"], d["day"]), "%s%d年%d月%d日" % (ja, d["year"], d["month"], d["day"])


def _iso(y, m, d):
    try:
        return datetime.date(y, m, d).isoformat()
    except ValueError:
        return None


def court_level(name):
    for key, level in (("最高", "最高裁"), ("高等", "高裁"), ("地方", "地裁"), ("家庭", "家裁"), ("簡易", "簡裁")):
        if key in name:
            return level
    return "その他"


def case_number_key(s):
    """昭和37年（オ）第1195号・昭37(オ)1195 → 昭和37(オ)1195"""
    n = norm.normalize(s or "")
    n = re.sub(r"(?<![一-龥])([明大昭平令])(?=\d)", lambda m: ERA_SHORT[m.group(1)], n)
    n = n.replace("元年", "1年").replace("元(", "1(")
    return re.sub(r"(?<=\d)年|第(?=\d)|(?<=\d)号", "", n)


def citation_key(s):
    return re.sub(r"第(?=\d)", "", norm.normalize(s or ""))


_PAGE = re.compile(r"^[ \t\u3000]*[-－―‐−–—][ \t\u3000]*([0-9０-９]{1,4})[ \t\u3000]*[-－―‐−–—][ \t\u3000]*$")
_NUM = re.compile(r"^[ \t\u3000]*([0-9０-９]{1,4})[ \t\u3000]*$")


def clean_body(t):
    """制御文字とページ番号だけの行を除く。ページ番号は語を分断するので残すと検索で漏れる。

    数字だけの行は、1から順に続き、間が1頁ぶん（15行以上）空く時だけページ番号とみなす（箇条書きの番号や表の数字を消さない）。
    外字（私用領域の文字）は、抜けたと分かるように 〓 で残す。
    """
    t = re.sub(r"[\ue000-\uf8ff]", "〓", t.replace("\r\n", "\n").replace("\r", "\n"))
    lines = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", t).split("\n")
    bare, expect = [], 1
    for i, line in enumerate(lines):
        m = _NUM.match(line)
        if m and int(m.group(1)) == expect:
            bare.append(i)
            expect += 1
    paged = len(bare) >= 3 and statistics.median(b - a for a, b in zip(bare, bare[1:])) >= 15
    drop = set(bare) if paged else set()
    return "\n".join(x for i, x in enumerate(lines) if i not in drop and not _PAGE.match(x)).strip()


_JA = re.compile(r"[ぁ-んァ-ヶ一-龥]")


def body_status(t):
    """full＝本文が読める／broken＝抽出に失敗し文字がほぼ残っていない／none＝無い"""
    solid = re.sub(r"\s+", "", t or "")
    if not solid:
        return "none"
    ja = len(_JA.findall(solid))
    if ja >= 3000 or (ja >= 100 and ja / len(solid) >= 0.4):  # 3000＝数表の多い長い判決
        return "full"
    return "full" if "主文" in solid and ja >= 40 and ja / len(solid) >= 0.6 else "broken"  # 主文だけの短い決定


def chunks(t):
    out, i = [], 0
    while True:
        out.append(t[i:i + CHUNK])
        if i + CHUNK >= len(t):
            return out
        i += CHUNK - OVERLAP


FIELDS = {"case_number": "case_number", "case_name": "case_name", "court_name": "court_name", "result_type": "result_type",
          "result": "result", "article_info": "citation", "original_court_name": "orig_court",
          "original_case_number": "orig_case_number", "original_result": "orig_result", "gist": "gist", "case_gist": "holding",
          "ref_law": "ref_law", "field": "field", "right_type": "right_type", "lawsuit_type": "lawsuit_type"}
PRIORITY = ("SupremeCourt", "HighCourt", "LowerCourt", "AdministrativeCase", "LaborCase", "IPCase")


def merge(records):
    """同じ ID の複数の収録を1件にする。値が違う欄は優先順の最初の空でない値を使い、違いは variants に残す。"""
    records = sorted(records, key=lambda r: PRIORITY.index(r["trial_type"]))
    row, variants = {}, {}
    for src, dst in FIELDS.items():
        vals = [(r["trial_type"], r[src].strip()) for r in records if (r.get(src) or "").strip()]
        row[dst] = vals[0][1] if vals else None
        if len({v for _, v in vals}) > 1:
            variants[dst] = dict(vals)
    dates = {json.dumps(r["date"], sort_keys=True) for r in records}
    if len(dates) > 1:
        variants["date"] = {r["trial_type"]: r["date"] for r in records}
    row["case_id"] = int(records[0]["lawsuit_id"])
    row["decided_on"], row["decided_label"] = date_of(records[0]["date"])
    row["orig_decided_on"] = next((date_of(r["original_date"])[0] for r in records if r.get("original_date")), None)
    row["court_name"] = row["court_name"] or ""
    row["court_level"] = court_level(row["court_name"])
    row["categories"] = json.dumps([r["trial_type"] for r in records])
    row["case_number_key"] = case_number_key(row["case_number"])
    row["citation_key"] = citation_key(row["citation"])
    row["variants"] = json.dumps(variants, ensure_ascii=False) if variants else None
    return row, next((r["contents"] for r in records if (r.get("contents") or "").strip()), "")


def meta_texts(row):
    """本文以外で索引に入れる文。(kind, seq, text)"""
    var = json.loads(row["variants"]) if row.get("variants") else {}

    def alls(col):
        vals = [row.get(col)] + [v for v in var.get(col, {}).values()]
        return list(dict.fromkeys(v for v in vals if v))
    out = []
    for kind, cols in (("gist", ("gist",)), ("holding", ("holding",)), ("law", ("ref_law",)),
                       ("name", ("case_name", "case_number", "court_name", "citation"))):
        for seq, text in enumerate(t for c in cols for t in alls(c)):
            out.append((kind, seq, text))
    return out


def body_rows(body):
    """本文の塊を圧縮した (順番, 圧縮後) の列"""
    return [(s, zlib.compress(p.encode("utf-8"), 9)) for s, p in enumerate(chunks(body) if body else [])]


def index_rows(row, body):
    """行に整形済みの本文を当てた時の、索引の語（segs）と本文の塊（bodies）。row の text_status と text_len も決める。"""
    row.update(text_status=body_status(body), text_len=len(body))
    segs = [(k, s, norm.index_tokens(norm.normalize(t))) for k, s, t in meta_texts(row)]
    if row["text_status"] == "full":
        segs += [("body", s, norm.index_tokens(norm.normalize(p))) for s, p in enumerate(chunks(body))]
    return segs, body_rows(body)


def prepare(records):
    """判決1件を、DB に入れる行・索引の語・圧縮した本文にする（CPU だけ。並列で呼ぶ）。"""
    row, raw = merge(records)
    row.update(record_source="dataset", text_source=None, text_file=None, fills=None, source_url=None, cited=None)
    segs, bodies = index_rows(row, clean_body(raw))
    if row["text_status"] == "full":
        row["text_source"] = "dataset"
    return row, segs, bodies


def insert(con, prepared):
    row, segs, bodies = prepared
    row["updated_at"] = datetime.date.today().isoformat()
    cols = list(row)
    con.execute("INSERT INTO cases(%s) VALUES(%s)" % (",".join(cols), ",".join("?" * len(cols))), [row[c] for c in cols])
    add_segs(con, row["case_id"], segs, bodies)


def add_segs(con, case_id, segs, bodies):
    for kind, seq, tokens in segs:
        if not tokens:
            continue
        cur = con.execute("INSERT INTO segs(case_id,kind,seq) VALUES(?,?,?)", (case_id, kind, seq))
        con.execute("INSERT INTO fts(rowid,t) VALUES(?,?)", (cur.lastrowid, tokens))
    con.executemany("INSERT INTO bodies(case_id,seq,z) VALUES(?,?,?)", [(case_id, s, z) for s, z in bodies])


def body_parts(con, case_id):
    return [zlib.decompress(z).decode("utf-8") for (z,) in
            con.execute("SELECT z FROM bodies WHERE case_id=? ORDER BY seq", (case_id,))]


def body_text(con, case_id):
    parts = body_parts(con, case_id)
    return "".join([parts[0]] + [p[OVERLAP:] for p in parts[1:]]) if parts else ""


def _uri(path, mode):
    return "file:" + path.replace("\\", "/").replace("?", "%3f").replace("#", "%23") + "?mode=" + mode


def open_ro(path):
    """前の DB などを読むだけで開く（書かない）"""
    return sqlite3.connect(_uri(path, "ro"), uri=True)


def connect(path=None, write=False):
    path = path or db_path()
    if not os.path.exists(path):
        raise FileNotFoundError("判例DB がありません（%s）。先に python -m hanrei_local build で作ってください" % path)
    con = sqlite3.connect(_uri(path, "rw" if write else "ro"), uri=True)
    con.row_factory = sqlite3.Row
    ver = con.execute("SELECT value FROM meta WHERE key='norm_version'").fetchone()
    if not ver or int(ver[0]) != norm.NORM_VERSION:
        raise RuntimeError("正規化の版が DB と違います。python -m hanrei_local build で作り直してください")
    sch = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
    if not sch or int(sch[0]) != SCHEMA_VERSION:
        raise RuntimeError("判例DB の形が今の版と違います（前の版で作られた DB）。python -m hanrei_local build で作り直してください")
    return con


def refresh_coverage(con):
    r = con.execute("SELECT COUNT(*),SUM(text_status='full'),SUM(text_status='broken'),MIN(decided_on),MAX(decided_on) FROM cases").fetchone()
    cov = dict(zip(("cases", "full_text", "broken_text", "oldest", "latest"), r))
    con.execute("INSERT OR REPLACE INTO meta VALUES('coverage',?)", (json.dumps(cov),))
    return cov
