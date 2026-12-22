# -*- coding: utf-8 -*-
"""判例の検索。入口は search(params) と get_case(case_id)。項目の意味は AI_GUIDE.md。

外部へは接続しない。検索語をファイルにもログにも書かない。
"""
import collections
import itertools
import json
import os
import re

from . import norm, store

WEIGHT = {"gist": 8, "holding": 8, "law": 6, "name": 4, "body": 1}
LEVEL_RANK = {"最高裁": 0, "高裁": 1, "地裁": 2, "家裁": 3, "簡裁": 4, "その他": 5}
DETAIL_URL = "https://www.courts.go.jp/hanrei/%d/detail2/index.html"
PDF_URL = "https://www.courts.go.jp/assets/hanrei/hanrei-pdf-%d.pdf"
NEAR = 300  # 「近くに並ぶ」とみなす字数
PARAMS = {"terms", "any", "groups", "min_groups", "near", "view", "not", "in", "court_level", "court", "date_from", "date_to", "law",
          "case_number", "citation", "full_text_only", "exclude_ip", "exclude_criminal", "include_ip", "include_criminal", "sort", "limit", "offset"}
# 普段の検索から外す物。判決は消していない。include_・exclude_ で戻せる
LEFT_OUT = (("知財", "ip", "instr(categories,'IPCase')>0"), ("刑事", "criminal", "coalesce(case_number_key,'') GLOB '*([ぁ-ん]*'"))


def urls(row):
    """(詳細ページ, PDF)。元データの判決は番号から決まる。投稿・手元の判決は取り込み時の URL（無ければ None）。"""
    if row["record_source"] == "dataset":
        return DETAIL_URL % row["case_id"], PDF_URL % row["case_id"]
    return row["source_url"] or None, None


def is_overlay(row):
    """元データだけから来た判決でないか（投稿・手元の分を含む）"""
    return row["record_source"] != "dataset" or row["text_source"] not in (None, "dataset") or bool(row["fills"])


def _origin(row):
    """出どころの注意文（投稿・手元の分だけ）。見る人が裁判所の原本と照合するため"""
    if not is_overlay(row):
        return None
    return "補充パック・投稿・手元の分を含む（record_source=%s・text_source=%s）。裁判所の原本と照合すること" % (row["record_source"], row["text_source"])


def cite(row):
    """そのまま引用に使える表記。作文させないため、道具の側で作る"""
    s = row["court_name"] + (row["decided_label"] or "") + (row["result_type"] or "")
    return s + ("（%s）" % row["case_number"] if row["case_number"] else "") + ("・" + " ".join(row["citation"].split()) if row["citation"] else "")


with open(os.path.join(os.path.dirname(__file__), "synonyms.json"), encoding="utf-8") as _f:
    SYNONYMS = json.load(_f)


def suggest(words):
    """言い換えの候補。検索には勝手に足さず、候補として返すだけ（足すかは呼ぶ側が決める）"""
    out, used = {}, {norm.normalize(w) for w in words}
    for w in words:
        n = norm.normalize(w)
        for g in SYNONYMS:
            if any(norm.normalize(x) == n for x in g):
                more = [x for x in g if norm.normalize(x) not in used and x not in out.get(w, [])]
                if more:
                    out.setdefault(w, []).extend(more)
    return out


class QueryError(ValueError):
    """入力の誤り"""


_CITE = re.compile(r"^(最|[一-龥]{2,4}?(?=[高地家簡]))(大|[一二三123])?(高|地|家|簡)?(?:裁)?(?:小)?(判|決)?"
                   r"(明治|大正|昭和|平成|令和|明|大|昭|平|令)(\d+|元)[.・年](\d+)[.・月](\d+)日?$")


def parse_shorthand(term):
    """「最判昭38.9.26」「東京高判平12.3.1」「昭和37(オ)1195」を条件に読み替える。違えば None。"""
    n = norm._pre(term)  # 漢数字は「一小」等があるので変えない
    m = _CITE.match(n)
    if m:
        era = store.ERA_SHORT.get(m.group(5), m.group(5))
        year = store.ERA_JA[era] + (1 if m.group(6) == "元" else int(m.group(6)))
        day = store._iso(year, int(m.group(7)), int(m.group(8)))
        if day:
            out = {"date_from": day, "date_to": day}
            if m.group(1) == "最":
                out["court_level"] = ["最高裁"]
            else:
                out["court"] = m.group(1)
                out["court_level"] = [{"高": "高裁", "地": "地裁", "家": "家裁", "簡": "簡裁"}[m.group(3)]]
            return out
    key = store.case_number_key(term)
    if re.fullmatch(r"(明治|大正|昭和|平成|令和)\d+\([^)]{1,4}\)\d+", key):
        return {"case_number": term}
    return None


def _clean_term(t):
    n = norm.normalize(t)
    if not n:
        raise QueryError("検索語が空です: %r" % t)
    if len(n) > norm.MAX_TERM:
        raise QueryError("検索語が長すぎます（%d文字まで）" % norm.MAX_TERM)
    return n


def _lookup(con, n, kinds):
    """正規化済みの語 → {case_id: {当たった場所}}"""
    out = {}
    for cid, kind in con.execute("SELECT s.case_id,s.kind FROM fts JOIN segs s ON s.seg_id=fts.rowid WHERE fts MATCH ?",
                                 (norm.match_expr(n),)):
        if kinds is None or kind in kinds:
            out.setdefault(cid, set()).add(kind)
    return out


def _near(con, groups, distance, kinds):
    """どの組の語も、同じ文の中の distance 字以内に並ぶ判決の ID。1文字の語は組み合わせに入れない"""
    groups = [[n for n in g if len(n) > 1] for g in groups]
    groups = [g for g in groups if g]
    if len(groups) < 2:
        return None
    combos = list(itertools.islice(itertools.product(*groups), 65))
    if len(combos) > 64:
        return None
    ids = set()
    for c in combos:
        c = list(dict.fromkeys(c))
        q = "NEAR(%s, %d)" % (" ".join(norm.match_expr(n) for n in c), distance) if len(c) > 1 else norm.match_expr(c[0])
        ids |= {cid for cid, k in con.execute("SELECT s.case_id,s.kind FROM fts JOIN segs s ON s.seg_id=fts.rowid WHERE fts MATCH ?", (q,))
                if kinds is None or k in kinds}
    return ids


def _as_list(p, key):
    v = p.get(key) or []
    if isinstance(v, str):
        v = [v]
    return list(v)


def _iso_date(v, key):
    if v is None:
        return None
    if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", v):
        raise QueryError("%s は 1975、1975-10、1975-10-02 の形で指定してください" % key)
    pad = {"date_from": "-01-01", "date_to": "-12-31"}[key]
    return v if len(v) == 10 else (v + pad if len(v) == 4 else v + ("-01" if key == "date_from" else "-31"))


def _filters(p):
    where, args = [], []
    levels = _as_list(p, "court_level")
    bad = [x for x in levels if x not in LEVEL_RANK]
    if bad:
        raise QueryError("court_level は %s のどれかです" % "・".join(LEVEL_RANK))
    if levels:
        where.append("court_level IN (%s)" % ",".join("?" * len(levels)))
        args += levels
    if p.get("court"):
        where.append("instr(court_name,?)>0")
        args.append(p["court"])
    for key, op in (("date_from", ">="), ("date_to", "<=")):
        v = _iso_date(p.get(key), key)
        if v:
            where.append("decided_on%s?" % op)
            args.append(v)
    if p.get("case_number"):
        where.append("instr(case_number_key,?)>0")
        args.append(store.case_number_key(p["case_number"]))
    if p.get("citation"):
        where.append("instr(citation_key,?)>0")
        args.append(store.citation_key(p["citation"]))
    if p.get("full_text_only"):
        where.append("text_status='full'")
    if p.get("exclude_ip"):
        where.append("instr(categories,'IPCase')=0")
    if p.get("exclude_criminal"):
        where.append("coalesce(case_number_key,'') NOT GLOB '*([ぁ-ん]*'")  # 刑事の事件の符号はひらがな（あ・う・わ）、民事はカタカナ
    return where, args


def _left_out(p):
    """既定で外す種類 [(名前, 項目の名前)]。番号・掲載誌で1件を探す時は外さない"""
    if p.get("case_number") or p.get("citation"):
        return []
    for _, key, _ in LEFT_OUT:
        if p.get("include_" + key) and p.get("exclude_" + key):
            raise QueryError("include_%s と exclude_%s は一緒に使えません" % (key, key))
    return [(name, key) for name, key, _ in LEFT_OUT if not p.get("include_" + key) and p.get("exclude_" + key) is None]


def _number_hit(key, want):
    """昭和37(オ)119 で 昭和37(オ)1195 を拾わない"""
    i = key.find(want)
    while i >= 0:
        j = i + len(want)
        if not (j < len(key) and key[j].isdigit() and want[-1].isdigit()):
            return True
        i = key.find(want, i + 1)
    return False


def _snippets(con, row, terms, width=60, most=3):
    """当たった語の前後の文。要旨を先に、無ければ本文から。"""
    out = []
    sources = [(k, [row[c]]) for k, c in (("holding", "holding"), ("gist", "gist"), ("law", "ref_law")) if row[c]]
    left = list(terms)
    for where, texts in sources + [("body", None)]:
        if not left or len(out) >= most:
            break
        if texts is None:
            if row["text_status"] != "full":
                break
            texts = store.body_parts(con, row["case_id"])
        for text in texts:
            plain = norm.normalize(text)
            hit = [t for t in left if t in plain]
            if not hit:
                continue
            n, idx = norm.normalize_with_map(text)
            for t in hit:
                i = n.find(t)
                if i < 0 or len(out) >= most:
                    continue
                if any(x["in"] == where and t in norm.normalize(x["text"]) for x in out):  # 既に出した抜粋に入っている
                    left.remove(t)
                    continue
                a = max(0, idx[i] - width)
                b = min(len(text), idx[min(i + len(t), len(idx)) - 1] + 1 + width)
                s = re.sub(r"\s+", "", text[a:b])
                out.append({"in": where, "text": ("…" if a else "") + s + ("…" if b < len(text) else "")})
                left.remove(t)
    return out


def _row_out(row):
    return {
        "case_id": row["case_id"], "decided_on": row["decided_on"], "decided_label": row["decided_label"],
        "court": row["court_name"], "court_level": row["court_level"], "case_number": row["case_number"],
        "case_name": row["case_name"], "result_type": row["result_type"], "result": row["result"],
        "citation": row["citation"], "categories": json.loads(row["categories"]),
        "gist": row["gist"], "holding": row["holding"], "ref_law": row["ref_law"],
        "text_status": row["text_status"], "text_len": row["text_len"],
        "cite": cite(row), "detail_url": urls(row)[0], "pdf_url": urls(row)[1],
        "record_source": row["record_source"], "text_source": row["text_source"], "fills": json.loads(row["fills"]) if row["fills"] else None,
        "origin": _origin(row),
    }


BRIEF = ("case_id", "cite", "court_level", "case_name", "result", "text_status", "detail_url", "matched_in", "near", "snippets",
         "record_source", "text_source", "fills", "origin")


def _brief(hit):
    """AI に渡す短い形。長い要旨は頭だけにし、切ったことを … で示す"""
    out = {k: hit[k] for k in BRIEF if hit.get(k) not in (None, "", [])}
    for k, most in (("gist", 200), ("holding", 400), ("ref_law", 120)):
        t = " ".join((hit[k] or "").split())
        if t:
            out[k] = t[:most] + ("…" if len(t) > most else "")
    shown = [norm.normalize(out.get(k, "")) for k in ("gist", "holding")]
    left = [x for x in out.get("snippets", []) if not any(norm.normalize(x["text"].strip("…")) in t for t in shown)]
    out.pop("snippets", None)
    if left:
        out["snippets"] = left  # 上の要旨に見えている抜粋は繰り返さない
    return out


HEAD = 60  # 一覧の1行に出す見出しの字数


def _line(row):
    """一覧の1行。見出しは判示事項 → 裁判要旨 → 事件名の順に、ある物を使う"""
    for src, text in (("gist", row["gist"]), ("holding", row["holding"]), ("case_name", row["case_name"])):
        text = re.sub(r"\s+", "", text or "")
        if text:
            break
    return {"case_id": row["case_id"], "decided_on": row["decided_on"], "court": row["court_name"], "court_level": row["court_level"],
            "result": row["result"], "text_status": row["text_status"],
            "head": text[:HEAD] + ("…" if len(text) > HEAD else ""), "head_from": src}


def coverage(con):
    cov = json.loads(con.execute("SELECT value FROM meta WHERE key='coverage'").fetchone()[0])
    r = con.execute("SELECT COUNT(*),SUM(text_status='full') FROM cases WHERE court_level='最高裁'").fetchone()
    cov["supreme_cases"], cov["supreme_full_text"] = r[0], r[1]
    cov["record_sources"] = dict(con.execute("SELECT record_source, COUNT(*) FROM cases GROUP BY record_source").fetchall())
    cov["text_sources"] = dict(con.execute("SELECT COALESCE(text_source,'（読める本文なし）'), COUNT(*) FROM cases GROUP BY 1").fetchall())
    cov["overlay"] = con.execute("SELECT COUNT(*) FROM cases WHERE record_source!='dataset' OR coalesce(text_source,'dataset')!='dataset' "
                                 "OR fills IS NOT NULL").fetchone()[0]
    return cov


def _notes(total, cov, p):
    notes = ["収録は裁判所サイトに載った判決だけ（%s〜%s・%s件）。ほかの判例集だけに載る判決は入っていない。"
             % (cov["oldest"], cov["latest"], format(cov["cases"], ","))]
    if p.get("date_to") is None or p["date_to"] > cov["latest"]:
        notes.append("%s より後の判決は入っていない。" % cov["latest"])
    notes.append("最高裁 %s件のうち全文があるのは %s件。残りは要旨だけを探している。"
                 % (format(cov["supreme_cases"], ","), format(cov["supreme_full_text"], ",")))
    if cov.get("overlay"):
        notes.append("補充パック（pack）・投稿（contrib）・手元（local）の分を %s件含む。それらは裁判所の原本と照合すること（record_source・text_source・fills で見分ける）。"
                     % format(cov["overlay"], ","))
    if total == 0:
        notes.insert(0, "0件は「判例が無い」という意味ではない。収録が無い・要旨に語が無いだけの可能性がある。term_counts で当たりの少ない語を見て、減らす・言い換える（suggest）。裁判所サイトの原本も確かめる。")
    return notes


def _left_notes(left_out):
    if not left_out:
        return []
    return ["普段の検索から外している判決にも当たった: %s。含める時は include_ip・include_criminal（CLI では --with-ip・--with-criminal）。"
            % "・".join("%s %s件" % (k, format(n, ",")) for k, n in left_out.items())]


def search(params, con=None):
    unknown = set(params) - PARAMS
    if unknown:
        raise QueryError("知らない項目: " + "・".join(sorted(unknown)))
    p = dict(params)
    own = con is None
    con = con or store.connect()
    try:
        terms = []
        for t in _as_list(p, "terms"):
            short = parse_shorthand(t)
            if short is None:
                terms.append(t)
                continue
            for k, v in short.items():
                if p.get(k) and p[k] != v:
                    raise QueryError("「%s」と %s の指定が重なっています" % (t, k))
                p[k] = v
        must = list(dict.fromkeys(_clean_term(t) for t in terms))
        anyof = list(dict.fromkeys(_clean_term(t) for t in _as_list(p, "any")))
        sets = []
        for g in p.get("groups") or []:
            if isinstance(g, str) or not g or not all(isinstance(x, str) for x in g):
                raise QueryError("groups は [[言い換え, 言い換え], [別の論点の語]] の形です")
            sets.append(list(dict.fromkeys(_clean_term(t) for t in g)))
        if sum(len(g) for g in sets) + len(must) + len(anyof) > 60:
            raise QueryError("検索語が多すぎます（60語まで）")
        nots = list(dict.fromkeys(_clean_term(t) for t in _as_list(p, "not")))
        laws = list(dict.fromkeys(_clean_term(t) for t in _as_list(p, "law")))
        kinds = _as_list(p, "in") or None
        if kinds and set(kinds) - set(store.KINDS):
            raise QueryError("in は %s のどれかです" % "・".join(store.KINDS))
        where, args = _filters(p)
        if not (must or anyof or sets or laws or where):
            raise QueryError("検索語か条件を1つ以上指定してください")
        limit, offset = int(p.get("limit") or 20), int(p.get("offset") or 0)
        if not 1 <= limit <= 200 or offset < 0:
            raise QueryError("limit は1〜200、offset は0以上です")
        sort = p.get("sort") or "relevance"
        if sort not in ("relevance", "newest", "oldest"):
            raise QueryError("sort は relevance・newest・oldest のどれかです")
        view = p.get("view") or "full"
        if view not in ("full", "brief", "line"):
            raise QueryError("view は full・brief・line のどれかです")
        distance = int(p.get("near") or 0)
        if not 0 <= distance <= 5000:
            raise QueryError("near は1〜5000（字数）です")

        score, ids, counts = {}, None, {}
        groups = []
        for alts, ks_only in [([n], kinds) for n in must] + [([n], {"law"}) for n in laws] + [(g, kinds) for g in sets + ([anyof] if anyof else [])]:
            merged = {}
            for n in alts:
                found = _lookup(con, n, ks_only)
                counts[n] = len(found)
                for cid, ks in found.items():
                    merged.setdefault(cid, set()).update(ks)
            groups.append(merged)
        hard = len(must) + len(laws)  # ここまでは必ず当たること。groups と any は min_groups で欠けを許せる
        soft = groups[hard:]
        need = int(p.get("min_groups") or len(soft))
        if not 0 <= need <= len(soft) or (need == 0 and soft):
            raise QueryError("min_groups は1〜組の数です")
        for g in groups[:hard]:
            ids = set(g) if ids is None else ids & set(g)
        if soft:
            times = collections.Counter(cid for g in soft for cid in g)
            enough = {cid for cid, k in times.items() if k >= need}
            base, ids = ids, enough if ids is None else ids & enough
        for g in groups:
            for cid, ks in g.items():
                score[cid] = score.get(cid, 0) + max(WEIGHT[k] for k in ks)
        concepts = [[n] for n in must] + sets + ([anyof] if anyof else [])
        close = _near(con, concepts, distance or NEAR, kinds) if ids or distance else None
        if distance:
            if close is None:
                raise QueryError("near は2文字以上の語（または組）が2つ以上あり、組み合わせが64通りまでの時に使えます")
            ids &= close
        gones = set()
        for n in nots:
            gone = set(_lookup(con, n, kinds))
            gones |= gone
            if ids is None:
                ids = {r[0] for r in con.execute("SELECT case_id FROM cases")}
            ids -= gone
        sql = "SELECT case_id,decided_on,court_level,case_number_key,%s FROM cases" % ",".join(
            "%s AS is_%s" % (cond, key) for _, key, cond in LEFT_OUT) + (" WHERE " + " AND ".join(where) if where else "")
        want = store.case_number_key(p["case_number"]) if p.get("case_number") else None
        pool = [r for r in con.execute(sql, args) if want is None or _number_hit(r["case_number_key"], want)]
        left_out, skip = {}, _left_out(p)
        if skip:
            kept = []
            for r in pool:
                name = next((n for n, key in skip if r["is_" + key]), None)
                if name is None:
                    kept.append(r)
                elif ids is None or r["case_id"] in ids:
                    left_out[name] = left_out.get(name, 0) + 1
            pool = kept
        rows = [r for r in pool if ids is None or r["case_id"] in ids]
        if_dropped = []
        if len(soft) >= 2 and need == len(soft) and not distance:  # どの組が絞りすぎているかを見せる
            allowed = {r["case_id"] for r in pool} - gones
            for i, alts in enumerate(sets + ([anyof] if anyof else [])):
                rest = set.intersection(*[set(g) for j, g in enumerate(soft) if j != i])
                if_dropped.append({"group": alts, "total": len((rest if base is None else rest & base) & allowed)})
        # 並び: 要旨・参照法条に当たった物、語が近くに並ぶ物 → 上の裁判所 → 新しい順。理由を説明できる順にする
        rows.sort(key=lambda r: r["case_id"])
        rows.sort(key=lambda r: r["decided_on"] or "", reverse=sort != "oldest")
        if sort == "relevance":
            near_ids = close or set()
            rows.sort(key=lambda r: (-score.get(r["case_id"], 0) - 3 * (r["case_id"] in near_ids), LEVEL_RANK[r["court_level"]]))
        hits = []
        for r in rows[offset:offset + limit]:
            row = con.execute("SELECT * FROM cases WHERE case_id=?", (r["case_id"],)).fetchone()
            if view == "line":
                hits.append(_line(row))
                continue
            hit = _row_out(row)
            hit["matched_in"] = sorted({k for g in groups for k in g.get(r["case_id"], ())}, key=store.KINDS.index)
            if close is not None:
                hit["near"] = r["case_id"] in close
            hit["snippets"] = _snippets(con, row, must + laws + [n for g in sets for n in g] + anyof)
            hits.append(_brief(hit) if view == "brief" else hit)
        cov = coverage(con)
        conditions = {k: v for k, v in p.items() if v and k != "terms"}
        facets = {"court_level": {}, "decade": {}}
        for r in rows:
            for k, v in (("court_level", r["court_level"]), ("decade", (r["decided_on"] or "不明")[:3] + "0年代")):
                facets[k][v] = facets[k].get(v, 0) + 1
        words = terms + [w for g in p.get("groups") or [] for w in g] + _as_list(p, "any")
        return {"query": {"terms": terms, "normalized": must, "conditions": conditions}, "total": len(rows),
                "offset": offset, "limit": limit, "hits": hits,
                "term_counts": counts, "if_dropped": if_dropped, "facets": facets, "left_out": left_out,
                "suggest": suggest(words), "coverage": cov,
                "notes": _left_notes(left_out) + _notes(len(rows), cov, p)}
    finally:
        if own:
            con.close()


def get_case(case_id, con=None, body=True):
    own = con is None
    con = con or store.connect()
    try:
        row = con.execute("SELECT * FROM cases WHERE case_id=?", (int(case_id),)).fetchone()
        if row is None:
            return None
        out = _row_out(row)
        out.update(orig_court=row["orig_court"], orig_case_number=row["orig_case_number"], orig_decided_on=row["orig_decided_on"],
                   orig_result=row["orig_result"], variants=json.loads(row["variants"]) if row["variants"] else {},
                   source_url=row["source_url"], text_file=row["text_file"])
        if body:
            out["body"] = store.body_text(con, row["case_id"]) if row["text_status"] == "full" else None
        return out
    finally:
        if own:
            con.close()


def cites(case_id, con=None):
    """その判決が引く判例（cites）と、その判決を引く判決（cited_by）。手元にある物どうしだけ"""
    own = con is None
    con = con or store.connect()
    try:
        row = con.execute("SELECT * FROM cases WHERE case_id=?", (int(case_id),)).fetchone()
        if row is None:
            raise QueryError("ID %s は手元の判例DBにありません" % case_id)
        out = {"case_id": row["case_id"], "cite": cite(row), "text_status": row["text_status"]}
        for key, a, b in (("cites", "case_id", "cited_id"), ("cited_by", "cited_id", "case_id")):
            rows = con.execute("SELECT c.*,x.how,x.raw FROM case_cites x JOIN cases c ON c.case_id=x.%s WHERE x.%s=?" % (b, a), (row["case_id"],)).fetchall()
            rows.sort(key=lambda r: r["decided_on"] or "", reverse=True)
            rows.sort(key=lambda r: LEVEL_RANK[r["court_level"]])
            out[key] = [dict(_line(r), how=r["how"], raw=r["raw"], cite=cite(r), detail_url=urls(r)[0]) for r in rows]
        out["notes"] = ["手元に全文がある判決の文だけから拾った。出ない＝引用されていない、ではない（最高裁の多くは要旨だけ）。",
                        "当事者が上告理由などで引いた物も混ざる。裁判所が引いたか・従ったか・区別したかは passages で前後を読む。",
                        "how が date の物は、日付だけで突き合わせた（その日の最高裁の判決が手元に1件の時）。別の判決のことがある。"]
        return out
    finally:
        if own:
            con.close()


def _open_body(con, case_id):
    row = con.execute("SELECT * FROM cases WHERE case_id=?", (int(case_id),)).fetchone()
    if row is None:
        raise QueryError("ID %s は手元の判例DBにありません" % case_id)
    return row, store.body_text(con, row["case_id"]) if row["text_status"] == "full" else ""


def passages(case_id, terms, con=None, width=300, most=5):
    """全文のうち、語がまとまって出る所だけを返す。長い判決を丸ごと読まずに済ませるため。

    offset は全文の何文字目か。続きは read_body(case_id, offset) で読む。
    """
    own = con is None
    con = con or store.connect()
    try:
        row, text = _open_body(con, case_id)
        words = list(dict.fromkeys(_clean_term(t) for t in terms))
        if not words or not 50 <= width <= 2000 or not 1 <= most <= 20:
            raise QueryError("terms は1語以上、width は50〜2000、most は1〜20です")
        out = {"case_id": row["case_id"], "cite": cite(row), "text_status": row["text_status"], "text_len": len(text), "passages": []}
        if not text:
            return out
        n, idx = norm.normalize_with_map(text)
        at = sorted((idx[m.start()], w) for w in words for m in re.finditer(re.escape(w), n))
        windows = []
        for pos, w in at:
            if windows and pos - windows[-1][1] <= width:
                windows[-1][1] = pos
                windows[-1][2].add(w)
                windows[-1][3] += 1
            else:
                windows.append([pos, pos, {w}, 1])
        best = sorted(windows, key=lambda x: (-len(x[2]), -x[3], x[0]))[:most]
        for a, b, ws, count in sorted(best):
            start, end = max(0, a - width), min(len(text), min(b, a + 2000) + width)
            out["passages"].append({"offset": start, "end": end, "terms": sorted(ws), "count": count, "text": re.sub(r"\s+", "", text[start:end])})
        out["places"] = len(windows)
        return out
    finally:
        if own:
            con.close()


def read_body(case_id, offset=0, length=8000, con=None):
    """全文を区切って読む。next が null なら終わり"""
    own = con is None
    con = con or store.connect()
    try:
        if offset < 0 or not 1 <= length <= 50000:
            raise QueryError("offset は0以上、length は1〜50000です")
        row, text = _open_body(con, case_id)
        end = min(len(text), offset + length)
        return {"case_id": row["case_id"], "cite": cite(row), "text_status": row["text_status"], "text_len": len(text),
                "offset": offset, "next": end if end < len(text) else None, "text": text[offset:end]}
    finally:
        if own:
            con.close()


MAX_QUOTE = 2000  # 引用の照合に渡せる字数
FAR = 400         # 省略の前後がこれより離れていたら注意を出す
SUMMARY_NAME = {"holding": "裁判要旨", "gist": "判示事項"}


def verify(case_id, quote, con=None):
    """引用した文が、その判決に本当にあるかを確かめる。AI の答えを人に見せる前に必ず通す。

    found は判決文の本文にある時だけ true。裁判要旨・判示事項だけにある文は found=false のまま in_summary に欄の名を入れる
    （要旨は裁判所が付けた別の文章で、判決文の引用にはならない）。「…」「（中略）」で区切った引用は、各部分が本文にその順で出れば
    found とし、離れ具合を span（最初から最後までの字数）に返す。空白・全半角・旧字の違いは問わない。
    """
    own = con is None
    con = con or store.connect()
    try:
        row, text = _open_body(con, case_id)
        if len(quote) > MAX_QUOTE:
            raise QueryError("引用は%d字以内で渡してください" % MAX_QUOTE)
        parts = [norm.normalize(x) for x in re.split(r"…+|\.{3,}|・{3,}|[（(〔\[]?(?:中略|略)[）)〕\]]", quote)]
        parts = [x for x in parts if x]
        if not parts or max(len(x) for x in parts) < 4:
            raise QueryError("引用は4文字以上で渡してください")
        out = {"case_id": row["case_id"], "cite": cite(row), "detail_url": urls(row)[0], "found": False, "in": None, "in_summary": None, "offset": None,
               "record_source": row["record_source"], "text_source": row["text_source"], "origin": _origin(row)}
        variants = json.loads(row["variants"]) if row["variants"] else {}
        for where, col in (("body", None), ("holding", "holding"), ("gist", "gist")):
            for t in ([text] if col is None else [row[col]] + list(variants.get(col, {}).values())):
                n, pos, first = norm.normalize(t or ""), 0, None
                for x in parts:
                    i = n.find(x, pos)
                    if i < 0:
                        break
                    first, pos = i if first is None else first, i + len(x)
                else:
                    if col is None:
                        out.update(found=True, offset=norm.normalize_with_map(t)[1][first], **{"in": where})
                        if len(parts) > 1:
                            out["span"] = pos - first
                            if out["span"] > sum(map(len, parts)) + FAR:
                                out["note"] = "省略の前後が本文で離れている。つなげて意味が変わらないか、前後を読んで確かめる"
                        return out
                    out["in_summary"] = where
                    out["note"] = "%sにある文で、判決文の本文では確かめられない。引く時は「%s」と明記し、判決文の引用にしない" % (
                        (SUMMARY_NAME[where],) * 2)
                    return out
        if row["text_status"] != "full":
            out["note"] = "手元に全文が無いので、要旨だけで確かめた。原本（detail_url）を見るまで「無い」とは言えない"
        return out
    finally:
        if own:
            con.close()
