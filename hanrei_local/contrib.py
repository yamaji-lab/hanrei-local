# -*- coding: utf-8 -*-
"""判決の追加（投稿分と手元の分）。1判決＝1つの JSON。検査と取り込みは build と add の両方がここを通る。

投稿分は contrib/cases/<case_id>.json（リポジトリ）、手元の分は <置き場>/local/<case_id>.json に置く。
外部へは接続しない。裁判所の原本との照合は人が行う（ここは URL の形と中身だけを見る）。
"""
import collections
import datetime
import gzip
import json
import os
import re
import zlib

from . import cites, norm, store

FIELDS = ("case_id", "court_name", "decided_on", "case_number", "case_name", "citation", "gist", "holding", "ref_law", "body",
          "source_url", "cited")
PUBLIC_REQUIRED = ("case_id", "court_name", "decided_on", "case_number", "source_url")
LOCAL_REQUIRED = ("court_name", "decided_on", "case_number")
TEXT_FIELDS = ("body", "gist", "holding")
FILL_FIELDS = ("case_name", "citation", "gist", "holding", "ref_law", "cited")  # 空欄だけ埋める欄
SIZE = {"case_name": 300, "citation": 300, "court_name": 100, "case_number": 100, "source_url": 500,
        "gist": 20000, "holding": 20000, "ref_law": 5000, "body": 1000000}
MAX_FILE = 5000000  # 1ファイルのバイト数の上限
MAX_PACK = 4 * 1000 ** 3  # 補充パック1つを展開したバイト数の上限
MAX_CITED = 300     # 引用の一覧の数と、1件の字数
AUTO_BASE = 1000000000  # 手元の判決に振る ID の帯（裁判所の ID はこれより小さい）
RANK = {"dataset": 0, "pack": 1, "contrib": 2, "local": 3}
PACK_EXT = ".jsonl.gz"  # 補充パック（1行＝1判決。まとめて配る分）
PHONE = re.compile(r"0\d{1,4}[-−‐－ー]\d{1,4}[-−‐－ー]\d{3,4}")
MAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
ADDR = re.compile(r"[都道府県][^\s、。]{1,12}?[市区郡町村][^\s、。]{0,20}?[0-9０-９]+")
CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class ContribError(ValueError):
    """投稿・手元の判決を入れられない時（検査の誤り・内容の食い違い）"""


def _present(v):
    return v not in (None, "", [])


def read_obj(path):
    """ファイルを読んで JSON にする。壊れていれば ContribError"""
    if os.path.getsize(path) > MAX_FILE:
        raise ContribError("ファイルが大きすぎます（上限 %d バイト）" % MAX_FILE)
    with open(path, "rb") as f:
        return parse(f.read())


def parse(raw):
    """1判決分のバイト列を JSON にする。壊れていれば ContribError"""
    try:
        obj = json.loads(raw.decode("utf-8-sig"))
        json.dumps(obj, ensure_ascii=False).encode("utf-8")  # 対になっていないサロゲートは DB に入らないので、ここで断る
        return obj
    except RecursionError:
        raise ContribError("入れ子が深すぎます")
    except UnicodeEncodeError:
        raise ContribError("UTF-8 にできない文字があります")
    except UnicodeDecodeError:
        raise ContribError("UTF-8 で読めません")
    except json.JSONDecodeError as e:
        raise ContribError("JSON として読めません（%d行目 %d字目）" % (e.lineno, e.colno))
    except ValueError:  # 桁の多すぎる数など
        raise ContribError("JSON の値を読めません")


def _valid_date(s):
    try:
        datetime.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def identity_clash(court, dec, key, j):
    """DB の行（裁判所・日付・事件番号の正規形）と投稿の判決の食い違い。裁判所名の書き方の違いは警告にだけ回す"""
    if dec and j.get("decided_on") and dec != j["decided_on"]:
        return "日付"
    if key and j.get("case_number") and key != store.case_number_key(j["case_number"]):
        return "事件番号"
    return None


def find_same(con, j):
    """裁判所（正規化して比べる）・日付・事件番号が同じ判決の ID の一覧"""
    rows = con.execute("SELECT case_id, court_name FROM cases WHERE decided_on=? AND case_number_key=?",
                       (j["decided_on"], store.case_number_key(j["case_number"]))).fetchall()
    return [r[0] for r in rows if norm.normalize(r[1] or "") == norm.normalize(j["court_name"])]


def check(obj, mode="local", name=None, con=None):
    """判決1件の検査。(正規化した判決, 誤り, 警告) を返す。mode は public（投稿）か local（手元）。

    name は保存ファイル名（あれば、case_id と合うかを見る）。con は判例DB（あれば、同じ ID・同じ判決との重複を見る）。
    """
    errs, warns = [], []
    if not isinstance(obj, dict):
        return {}, ["トップレベルは { } で囲んだ1つのオブジェクトにしてください"], []
    unknown = sorted((str(k) for k in set(obj) - set(FIELDS)))
    if unknown:
        errs.append("知らない項目があります: %s（綴りを確かめてください）" % "・".join(unknown))
    for k in (PUBLIC_REQUIRED if mode == "public" else LOCAL_REQUIRED):
        if not _present(obj.get(k)):
            errs.append("%s がありません" % k)
    if not any(_present(obj.get(k)) for k in TEXT_FIELDS):
        errs.append("body・gist・holding のどれか1つは必要です（要旨だけでも可）")
    cid = obj.get("case_id")
    if cid is not None and (type(cid) is not int or cid < 1):
        errs.append("case_id は1以上の整数にしてください")
        cid = None
    if isinstance(cid, int) and mode == "public" and cid >= AUTO_BASE:
        errs.append("case_id が手元の採番の帯（%d 以上）にあります。裁判所の ID を入れてください" % AUTO_BASE)
    for k in FIELDS:
        v = obj.get(k)
        if v is None or k in ("case_id", "cited"):
            continue
        if not isinstance(v, str):
            errs.append("%s は文字列にしてください" % k)
        elif len(v) > SIZE.get(k, 100):
            errs.append("%s が長すぎます（%d字まで）" % (k, SIZE.get(k, 100)))
        elif CTRL.search(v):
            errs.append("%s に制御文字があります" % k)
    cited = obj.get("cited")
    if cited is not None and (not isinstance(cited, list) or not all(isinstance(x, str) for x in cited)):
        errs.append("cited は文字列の配列にしてください")
    elif cited and (len(cited) > MAX_CITED or any(len(x) > 300 or CTRL.search(x) for x in cited)):
        errs.append("cited が多すぎる、長すぎる、または制御文字がある（%d件まで・1件300字まで）" % MAX_CITED)
    dec = obj.get("decided_on")
    if isinstance(dec, str) and dec:
        if not DATE.fullmatch(dec) or not _valid_date(dec):
            errs.append("decided_on は YYYY-MM-DD の実在する日付にしてください")
        elif dec > datetime.date.today().isoformat():
            errs.append("decided_on が今日より後になっています")
    url = obj.get("source_url")
    if isinstance(url, str) and url:
        uid = store.court_id_of(url)
        if uid is None:
            errs.append("source_url は裁判所サイト（https://www.courts.go.jp/）の判例ページの URL にしてください")
        elif isinstance(cid, int) and cid != uid:
            errs.append("case_id（%d）と source_url の番号（%d）が違います" % (cid, uid))
        else:
            cid = uid
    if name and cid is None and mode == "local":
        errs.append("case_id がありません（手元の分は case_id が要ります。add で足すと振られます）")
    if name and isinstance(cid, int) and name != "%d.json" % cid:
        errs.append("ファイル名は %d.json にしてください" % cid)
    body = obj.get("body")
    if isinstance(body, str) and body and store.body_status(store.clean_body(body)) != "full":
        errs.append("body が読めません（短すぎる、または文字化けしています）")
    if isinstance(obj.get("court_name"), str) and store.court_level(obj["court_name"]) == "その他":
        warns.append("裁判所の段が分かりません（court_name を確かめてください）")
    texts = [v for k, v in obj.items() if k in FIELDS and isinstance(v, str)] + (cited if isinstance(cited, list) else [])
    for label, rx in (("電話番号らしい並び", PHONE), ("メールアドレスらしい並び", MAIL), ("住所らしい並び", ADDR)):
        n = sum(len(rx.findall(t)) for t in texts)
        if n:
            warns.append("%s が %d か所あります。個人情報でないか確かめてください（内容は表示しません）" % (label, n))
    j = {k: obj[k] for k in FIELDS if _present(obj.get(k))}
    if isinstance(cid, int):
        j["case_id"] = cid
    if con is not None and not errs and j.get("decided_on") and j.get("case_number") and j.get("court_name"):
        _db_checks(con, j, mode, errs, warns)
    return j, errs, warns  # 誤りがあっても、判決の正規形を返す（重複の検査が見られるように）。使う側は errs を先に見る


def _db_checks(con, j, mode, errs, warns):
    """判例DB との重複。同じ ID は、日付と事件番号が合えば「足す」、違えば誤り"""
    cid = j.get("case_id")
    if cid is not None:
        row = con.execute("SELECT court_name, decided_on, case_number_key FROM cases WHERE case_id=?", (cid,)).fetchone()
        if row is not None:
            clash = identity_clash(row[0], row[1], row[2], j)
            if clash:
                errs.append("ID %d は DB の判決と%sが違います（番号の取り違えを確かめてください）" % (cid, clash))
            else:
                warns.append("ID %d の判決は DB に既にあります。空の欄と、読める本文が無い時の本文だけ足します" % cid)
    ids = find_same(con, j)
    if mode == "public":
        others = [i for i in ids if i != cid]
        if others:
            errs.append("同じ判決が ID %s に既にあります（別の ID では受け付けません）" % "・".join(map(str, others)))
    elif cid is None and len(ids) == 1:
        warns.append("同じ判決が ID %d に既にあるので、そこへ足します" % ids[0])
    elif cid is None and len(ids) > 1:
        errs.append("同じ判決が複数の ID（%s）にあります" % "・".join(map(str, ids)))


def load(path, mode, con=None):
    """ファイル1件を検査する。(判決 または None, 誤り, 警告)。保存名は basename で見る"""
    try:
        obj = read_obj(path)
    except (OSError, ContribError) as e:
        return {}, [str(e)], []
    return check(obj, mode, os.path.basename(path), con)


def check_files(paths, mode="public", con=None):
    """複数ファイルの検査。同じ ID が2つのファイルにあれば、両方に誤りを付ける。[(path, 判決, 誤り, 警告)]"""
    res = [[p, *load(p, mode, con)] for p in paths]
    count = collections.Counter(r[1]["case_id"] for r in res if "case_id" in r[1])
    for r in res:
        if "case_id" in r[1] and count[r[1]["case_id"]] > 1:
            r[2].append("同じ ID（%d）のファイルが他にもあります" % r[1]["case_id"])
    return res


def read_pack(path):
    """補充パック（gzip の JSONL）を1行ずつ、投稿と同じ規則で検査する。(行番号, 判決, 誤り, 警告) を返す。

    途中で壊れている時は ContribError。1行の長さに上限があるので、膨らむ gzip でもメモリを使い切らない。
    """
    seen = set()
    try:
        with gzip.open(path, "rb") as f:
            n = total = 0
            while line := f.readline(MAX_FILE + 1):
                n += 1
                total += len(line)
                if len(line) > MAX_FILE:
                    raise ContribError("%d行目が大きすぎます（上限 %d バイト）" % (n, MAX_FILE))
                if total > MAX_PACK:
                    raise ContribError("補充パックが大きすぎます（展開後の上限 %d バイト）" % MAX_PACK)
                if not line.strip():
                    continue
                try:
                    j, errs, warns = check(parse(line), "public")
                except ContribError as e:
                    j, errs, warns = {}, [str(e)], []
                cid = j.get("case_id")
                if cid is not None and cid in seen:
                    errs.append("同じ ID（%d）がパックの中に2つあります" % cid)
                elif cid is not None:
                    seen.add(cid)
                yield n, j, errs, warns
    except (OSError, EOFError, zlib.error) as e:
        raise ContribError("補充パックを読めません（%s）。取り直してください" % e)


def collect_packs(pack_dir, log=print):
    """build 用。置き場の補充パックを名前の順に読み、(pack, ファイル名, 判決) を1件ずつ返す。誤りのある行は飛ばす。"""
    for name in sorted(os.listdir(pack_dir)) if pack_dir and os.path.isdir(pack_dir) else ():
        if not name.endswith(PACK_EXT):
            continue
        for n, j, errs, _ in read_pack(os.path.join(pack_dir, name)):
            if errs:
                log("【注意】%s の %d行目を飛ばしました: %s" % (name, n, "・".join(errs)))
            else:
                yield "pack", name, j


def collect(contrib_dir=None, local_dir=None, log=print):
    """build 用。投稿分（区分 contrib）→手元の分（local）の順に、ファイル名の順で(区分, ファイル名, 判決)を返す。
    壊れた物は飛ばし、理由を log に出す（build は止めない）。"""
    items = []
    for source, d in (("contrib", contrib_dir), ("local", local_dir)):
        if not d or not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.endswith(".json"):
                continue
            j, errs, warns = load(os.path.join(d, name), "public" if source == "contrib" else "local")
            for w in warns:
                log("【注意】%s: %s" % (name, w))
            if errs:
                log("【注意】%s を飛ばしました: %s" % (name, "・".join(errs)))
            else:
                items.append((source, name, j))
    return items


def _new_row(j, source, name):
    """投稿・手元の判決を、判例DBの行にする（本文の整形と索引は呼ぶ側が決める）"""
    cn, dec, court, cit = j["case_number"], j["decided_on"], j["court_name"], j.get("citation") or ""
    fills = {k: {"source": source, "file": name} for k in FILL_FIELDS if _present(j.get(k))}
    return {
        "case_id": int(j["case_id"]), "decided_on": dec, "decided_label": store.label_of(dec), "court_name": court,
        "court_level": store.court_level(court), "categories": "[]", "case_number": cn, "case_number_key": store.case_number_key(cn),
        "case_name": j.get("case_name") or None, "result_type": None, "result": None, "citation": cit or None,
        "citation_key": store.citation_key(cit), "orig_court": None, "orig_case_number": None, "orig_decided_on": None,
        "orig_result": None, "gist": j.get("gist") or None, "holding": j.get("holding") or None, "ref_law": j.get("ref_law") or None,
        "field": None, "right_type": None, "lawsuit_type": None, "variants": None,
        "record_source": source, "text_source": None, "text_file": None,
        "fills": json.dumps(fills, ensure_ascii=False) if fills else None, "source_url": j.get("source_url") or None,
        "cited": json.dumps(j["cited"], ensure_ascii=False) if _present(j.get("cited")) else None,
    }


def apply(con, j, source, name):
    """判決1件を判例DBに重ねる（build と add が使う唯一の入口）。戻り値は new（新しく入れた）・filled（空欄や本文を足した）・same（変えなかった）。

    元データの判決は上書きしない。空欄だけ埋め、読める本文が無い時だけ本文を入れる。読める本文が既にある時は先に入った物を残す。
    索引は追加だけにする（既にある語は消さない）。
    """
    cid = int(j["case_id"])
    row = con.execute("SELECT * FROM cases WHERE case_id=?", (cid,)).fetchone()
    body = store.clean_body(j["body"]) if j.get("body") else ""
    readable = bool(body) and store.body_status(body) == "full"
    if row is None:
        new = _new_row(j, source, name)
        segs, bodies = store.index_rows(new, body if readable else "")
        if new["text_status"] == "full":
            new["text_source"], new["text_file"] = source, name
        store.insert(con, (new, segs, bodies))
        return "new"
    base = dict(row)
    if identity_clash(base["court_name"], base["decided_on"], base["case_number_key"], j):
        raise ContribError("ID %d は DB の判決と日付または事件番号が違います" % cid)
    fills = json.loads(base["fills"]) if base["fills"] else {}
    upd = {}
    for k in FILL_FIELDS:
        if _present(j.get(k)) and not base[k]:
            upd[k] = json.dumps(j[k], ensure_ascii=False) if k == "cited" else j[k]
            fills[k] = {"source": source, "file": name}
    body_fill = readable and base["text_status"] != "full"
    if not upd and not body_fill:
        return "same"
    if "citation" in upd:
        upd["citation_key"] = store.citation_key(upd["citation"])
    upd["fills"] = json.dumps(fills, ensure_ascii=False) if fills else None
    old_meta = {(k, t) for k, _, t in store.meta_texts(base)}
    new = dict(base, **upd)
    bodies = []
    if body_fill:
        con.execute("DELETE FROM bodies WHERE case_id=?", (cid,))  # 読めなかった本文の塊は入れ替える（索引には入っていない）
        new["text_status"], new["text_len"] = store.body_status(body), len(body)
        upd.update(text_status=new["text_status"], text_len=new["text_len"], text_source=source, text_file=name)
        bodies = store.body_rows(body)
    segs = [(k, s, norm.index_tokens(norm.normalize(t))) for k, s, t in store.meta_texts(new) if (k, t) not in old_meta]
    if body_fill:
        segs += [("body", s, norm.index_tokens(norm.normalize(p))) for s, p in enumerate(store.chunks(body))]
    store.add_segs(con, cid, segs, bodies)
    upd["updated_at"] = datetime.date.today().isoformat()
    con.execute("UPDATE cases SET %s WHERE case_id=?" % ",".join("%s=?" % c for c in upd), [*upd.values(), cid])
    return "filled"


def next_auto_id(con, local):
    """手元の判決に振る次の ID（裁判所の ID の帯より上。既に振った物（手元のファイルと DB）の次）"""
    used = [AUTO_BASE]
    if os.path.isdir(local):
        used += [int(n[:-5]) for n in os.listdir(local) if n.endswith(".json") and n[:-5].isdigit() and int(n[:-5]) >= AUTO_BASE]
    if con is not None:
        used += [r[0] for r in con.execute("SELECT case_id FROM cases WHERE case_id>=?", (AUTO_BASE,))]
    return max(used) + 1


def add(src, db=None, home=None, log=print):
    """1判決を検査して、判例DB（あれば）と <置き場>/local に入れる。{case_id, path, message} を返す。誤りは ContribError。"""
    db = db or store.db_path()
    local = os.path.join(home or store.home(), "local")
    obj = read_obj(src)
    con = store.connect(db, write=True) if os.path.exists(db) else None
    try:
        j, errs, warns = check(obj, "local", None, con)
        if errs:
            raise ContribError("・".join(errs))
        for w in warns:
            log("【注意】" + w)
        if "case_id" not in j:
            ids = find_same(con, j) if con is not None else []
            j["case_id"] = ids[0] if len(ids) == 1 else next_auto_id(con, local)
        cid = j["case_id"]
        path = os.path.join(local, "%d.json" % cid)
        if os.path.exists(path):
            if load(path, "local")[0] == j:
                return {"case_id": cid, "path": path, "message": "同じ内容が既に入っています"}
            raise ContribError("ID %d の手元の判決が既にあります（%s）。上書きしません" % (cid, path))
        if con is not None and body_readable(j):
            cur = con.execute("SELECT text_status, text_source FROM cases WHERE case_id=?", (cid,)).fetchone()
            if cur and cur[0] == "full" and cur[1] != "dataset":
                raise ContribError("ID %d は投稿・手元の本文が既にあるので、本文は足せません" % cid)
        os.makedirs(local, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump({k: j[k] for k in FIELDS if k in j}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        if con is None:
            return {"case_id": cid, "path": path, "message": "判例DB がまだ無いので、次の build で入ります"}
        try:
            status = apply(con, j, "local", os.path.basename(path))
            cites.refresh(con, db, ids=cites.affected(con, cid))
            store.refresh_coverage(con)
            con.commit()
        except Exception:
            con.rollback()
            os.remove(path)
            raise
        return {"case_id": cid, "path": path, "message": "判例DB に入れました（%s）" % {"new": "新しく追加", "filled": "空欄や本文を足した", "same": "変更なし"}[status]}
    finally:
        if con is not None:
            con.close()


def body_readable(j):
    return bool(j.get("body")) and store.body_status(store.clean_body(j["body"])) == "full"
