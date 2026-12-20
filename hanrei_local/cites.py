# -*- coding: utf-8 -*-
"""判決文が引用する判例を拾い、手元の判決と突き合わせる（引く側・引かれる側をたどるため）。外部へは接続しない。

確かな順に3通り: number＝事件番号と日付（または最高裁の事件番号）が一致／reporter＝判例集の巻・号・頁が一致／date＝日付と裁判所の段だけ（その日の最高裁の判決が手元に1件の時）。
原審・自分自身は引用に数えない。当事者が上告理由などで引いた物も混ざる。裁判所が引いたかは、前後（passages）を読んで確かめる。
"""
import collections
import json
import os
import re
import sqlite3
from multiprocessing import Pool

from . import norm, store

ERA = r"(明治|大正|昭和|平成|令和|明|大|昭|平|令|同)"
# 正規化の後の文に当てる（漢数字は算用数字・空白なし・小書き仮名は並の仮名）
_NUM = re.compile(ERA + r"(\d+|元)年?\(([^()\d]{1,5})\)第?(\d+)号?")
_DAY = re.compile(ERA + r"(\d+|元)[年.・](\d+)[月.・](\d+)日?")
_REP = re.compile(r"(最高裁判所民事判例集|最高裁判所刑事判例集|最高裁判所裁判集民事|最高裁判所裁判集刑事|裁判集民事|裁判集刑事|民事判例集|刑事判例集|裁判集民|裁判集刑|(?<!高裁)(?<![高下])(?:民集|刑集)|集民|集刑)"
                  r"第?(?:(\d+)巻第?(\d+)号|(\d+)号)第?(\d+)頁")
_TOP = re.compile(r"最高裁|最大?[判決]|最[123一二三]小|当裁判所")
_RULED = re.compile(r"の?(?:第?\d小法廷|大法廷)?の?(?:判決|決定|判例)")  # 日付だけの引用は、直後がこの形の時だけ（期日・上告棄却の日を拾わない）
_OLD = re.compile(r"大審院|大[判決]")  # 戦前の「民集」は戦後と巻号が重なる
HOW = {"number": "事件番号", "reporter": "判例集の頁", "date": "日付だけ"}


def _reporter(name):
    crim = "刑" in name
    return ("集刑" if crim else "集民") if "裁判集" in name or name in ("集民", "集刑") else ("刑集" if crim else "民集")


def _day(era, y, m, d):
    return store._iso(store.ERA_JA[era] + (1 if y == "元" else int(y)), int(m), int(d))


def extract(text):
    """文 → [{number, date, reporter, top, raw}]。1つの引用に番号・日付・頁が並ぶ時は1件にまとめる"""
    n, marks, era = norm.normalize(text), [], None
    spans = sorted([(m.start(), "n", m) for m in _NUM.finditer(n)] + [(m.start(), "d", m) for m in _DAY.finditer(n)] + [(m.start(), "r", m) for m in _REP.finditer(n)],
                   key=lambda x: x[0])
    out, cur, end = [], None, 0
    for at, kind, m in spans:
        if kind != "r":
            e = m.group(1)
            era = era if e == "同" else store.ERA_SHORT.get(e, e)
            if era is None:
                continue
        # 前の部品から30字以内で、同じ種類がまだ無ければ、同じ引用の続き。番号→日付→頁の順だけを続きとみなす
        order = {"n": 0, "d": 1, "r": 2}[kind]
        if cur is None or at - end > 30 or order <= cur["order"]:
            cur = {"number": None, "date": None, "reporter": None, "top": bool(_TOP.search(n[max(0, at - 14):at])), "old": bool(_OLD.search(n[max(0, at - 14):at])), "start": at, "order": -1}
            out.append(cur)
        if kind == "n":
            cur["number"] = "%s%s(%s)%s" % (era, "1" if m.group(2) == "元" else m.group(2), m.group(3), m.group(4))
        elif kind == "d":
            cur["date"] = _day(era, *m.groups()[1:])
        else:
            cur["reporter"] = _reporter(m.group(1)) + ("%s巻%s号%s頁" % m.group(2, 3, 5) if m.group(2) else "%s号%s頁" % m.group(4, 5))
        cur["order"], end = order, m.end()
        cur["raw"] = n[cur["start"]:end]
        cur["ruled"] = bool(_RULED.match(n, end))
    return [x for x in out if x["number"] or x["reporter"] or x["date"] and x["top"] and x["ruled"]]


class Index:
    def __init__(self, con):
        self.number, self.rep, self.day, self.date_of, self.orig = (collections.defaultdict(list), collections.defaultdict(list),
                                                                  collections.defaultdict(list), {}, {})
        for i, num, cit, day, level, orig in con.execute("SELECT case_id,case_number_key,citation_key,decided_on,court_level,orig_case_number FROM cases"):
            self.date_of[i] = (day, level)
            self.orig[i] = set(_keys(store.case_number_key(orig or "")))
            for k in _keys(num or ""):
                self.number[k].append(i)
            for m in re.finditer(r"(民集|刑集|集民|集刑)(?:\d+巻\d+号|\d+号)\d+頁", cit or ""):
                self.rep[m.group()].append(i)
            if level == "最高裁" and day:
                self.day[day].append(i)

    def resolve(self, c):
        """(判決 ID か None, 一致の仕方)"""
        if c["number"]:
            got = self.number.get(c["number"], [])
            if c["date"]:
                got = [i for i in got if self.date_of[i][0] == c["date"]]
            else:  # 日付が無い番号は、裁判所ごとに同じ番号があるので、最高裁の物だけ
                got = [i for i in got if self.date_of[i][1] == "最高裁"] if c["top"] else []
            if len(got) == 1:
                return got[0], "number"
        if c["reporter"] and not c["old"]:
            got = self.rep.get(c["reporter"], [])
            if c["date"]:
                got = [i for i in got if self.date_of[i][0] == c["date"]]
            if len(got) == 1:
                return got[0], "reporter"
        if c["date"] and c["top"] and c["ruled"] and not c["number"] and not c["reporter"]:
            got = self.day.get(c["date"], [])
            if len(got) == 1:
                return got[0], "date"
        return None, None


def _keys(s):
    return ["%s%s(%s)%s" % m for m in re.findall(r"(明治|大正|昭和|平成|令和)(\d+)\(([^()]{1,5})\)(\d+)", s)]


def _texts(con, case_id):
    r = con.execute("SELECT gist,holding,text_status FROM cases WHERE case_id=?", (case_id,)).fetchone()
    return [x for x in (r[0], r[1], store.body_text(con, case_id) if r[2] == "full" else None) if x]


_con = None


def _job(arg):
    global _con
    path, i = arg
    if _con is None:
        _con = sqlite3.connect("file:" + path.replace("\\", "/") + "?mode=ro", uri=True)
    return i, [c for t in _texts(_con, i) for c in extract(t)]


def edges(index, case_id, found):
    """(引く側の行, 手元に無い引用の表記)"""
    best, missing = {}, []
    rank = list(HOW)
    for c in found:
        if c["number"] and c["number"] in index.orig[case_id]:
            continue
        hit, how = index.resolve(c)
        if hit is None:
            if c["raw"] not in missing and (c["top"] or c["reporter"]):
                missing.append(c["raw"])
        elif hit != case_id and (index.date_of[hit][0] or "") <= (index.date_of[case_id][0] or "9") and (hit not in best or rank.index(how) < rank.index(best[hit][0])):
            best[hit] = (how, c["raw"])
    return [(case_id, hit, how, raw) for hit, (how, raw) in best.items()], missing


def refresh(con, path, ids=None, workers=None):
    """引用の表を作り直す（ids だけの時はその判決が引く分だけ）。path＝本文を読む DB のファイル"""
    con.executescript(store.CITE_SCHEMA)
    index = Index(con)
    todo = [r[0] for r in con.execute("SELECT case_id FROM cases WHERE text_status='full' OR coalesce(holding,'')!=''")] if ids is None else list(ids)
    if len(todo) > 200:
        with Pool(workers or max(1, (os.cpu_count() or 4) - 4)) as pool:
            found = pool.map(_job, [(path, i) for i in todo], chunksize=64)
    else:
        found = [(i, [c for t in _texts(con, i) for c in extract(t)]) for i in todo]
    rows = [e for i, cs in found for e in edges(index, i, cs)[0]]
    with con:
        if ids is None:
            con.execute("DELETE FROM case_cites")
        else:
            con.executemany("DELETE FROM case_cites WHERE case_id=?", [(i,) for i in todo])
        con.executemany("INSERT INTO case_cites VALUES(?,?,?,?)", rows)
        n = con.execute("SELECT COUNT(*) FROM case_cites").fetchone()[0]
        con.execute("INSERT OR REPLACE INTO meta VALUES('cites',?)", (json.dumps({"links": n}),))
    return n
