# -*- coding: utf-8 -*-
"""単体の試験（合成の判決だけを使う。ネットワーク不要）。

  python -X utf8 -m unittest -v
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from hanrei_local import build, cites, norm, search, store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
G = json.load(open(os.path.join(os.path.dirname(__file__), "golden.json"), encoding="utf-8"))


def rec(i, kind="SupremeCourt", **kw):
    """合成の判決の1収録。実在の判決ではない"""
    return {"trial_type": kind, "date": {"era": "Showa", "year": 38, "month": 9, "day": 26}, "case_number": "昭和37(オ)%d" % i,
            "case_name": "土地明渡", "court_name": "最高裁判所第一小法廷", "lawsuit_id": str(i), **kw}


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          capture_output=True, check=True).stdout.decode().strip()


class Golden(unittest.TestCase):
    def test_golden(self):
        for a, b in G["normalize"]:
            self.assertEqual(norm.normalize(a), b)
            self.assertEqual(norm.normalize_with_map(a)[0], b)
        for a, b in G["tokens"]:
            self.assertEqual(norm.index_tokens(a), b)
        for a, b in G["match"]:
            self.assertEqual(norm.match_expr(a), b)
        for a, b in G["case_number"]:
            self.assertEqual(store.case_number_key(a), b)
        for a, b in G["shorthand"]:
            self.assertEqual(search.parse_shorthand(a), b, a)


class Db(unittest.TestCase):
    def setUp(self):
        self.con = con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript(store.SCHEMA)
        long = "賃貸借の判断を示す。" * 20000 + "末尾にある無断転\n貸の語"
        for rs in ([rec(1195, gist="材料置場と借地法", ref_law="借地法1条")], [rec(119, gist="転貸の承諾", ref_law="借地法11条")],
                   [rec(7, gist="正", contents=long), rec(7, "LaborCase", gist="異なる要旨で更新料")],
                   [rec(8, contents="\x01\nabc")]):
            store.insert(con, store.prepare(rs))
        store.refresh_coverage(con)

    def ids(self, **p):
        return [h["case_id"] for h in search.search(p, self.con)["hits"]]

    def test_search(self):
        self.assertEqual(self.ids(terms=["材料置場", "借地法"]), [1195])
        self.assertEqual(sorted(self.ids(terms=["転貸"])), [7, 119])           # 2文字・改行またぎ・分割の後ろ
        self.assertEqual(self.ids(terms=["転貸"], **{"not": ["無断"]}), [119])
        self.assertEqual(self.ids(law=["借地法1条"]), [1195])                  # 11条を拾わない
        self.assertEqual(self.ids(terms=["昭和37(オ)119"]), [119])             # 1195 を拾わない
        self.assertEqual(self.ids(terms=["更新料"]), [7])                      # 区分ごとに違う要旨も引ける
        self.assertEqual(self.ids(terms=["置"]), [1195])                       # 1文字
        self.assertEqual(sorted(self.ids(any=["更新料", "承諾"])), [7, 119])
        self.assertEqual(self.ids(terms=["転貸"], full_text_only=True), [7])
        self.assertEqual(sorted(self.ids(date_from="1963", **{"not": ["借地法"]})), [7, 8])

    def test_result_shape(self):
        r = search.search({"terms": ["無断転貸"]}, self.con)
        self.assertEqual(r["hits"][0]["snippets"][0]["in"], "body")
        self.assertIn("無断転貸", r["hits"][0]["snippets"][0]["text"])
        z = search.search({"terms": ["存在しない語"]}, self.con)
        self.assertEqual(z["total"], 0)
        self.assertIn("判例が無い", z["notes"][0])
        self.assertEqual(search.get_case(8, self.con)["text_status"], "broken")
        self.assertEqual(json.loads(json.dumps(r)), r)

    def test_body_roundtrip(self):
        self.assertTrue(search.get_case(7, self.con)["body"].endswith("貸の語"))
        self.assertEqual(len(search.get_case(7, self.con)["body"]), search.get_case(7, self.con)["text_len"])

    def test_ai(self):
        s = lambda **p: search.search(p, self.con)
        r = s(groups=[["材料置場", "置き場"], ["借地法", "建物保護"]], view="brief")
        self.assertEqual([h["case_id"] for h in r["hits"]], [1195])
        self.assertEqual((r["term_counts"]["材料置場"], r["term_counts"]["置き場"]), (1, 0))  # どの語が0件かが分かる
        self.assertIn("蔵置", r["suggest"]["置き場"])
        self.assertEqual(r["facets"]["court_level"], {"最高裁": 1})
        self.assertIn("昭和38年9月26日", r["hits"][0]["cite"])
        self.assertNotIn("pdf_url", r["hits"][0])
        self.assertEqual([h["case_id"] for h in s(groups=[["末尾"], ["転貸"]], near=20)["hits"]], [7])
        self.assertEqual(s(groups=[["賃貸借"], ["更新料"]], near=20)["total"], 0)      # 同じ判決でも離れた文なら出ない
        self.assertEqual(s(groups=[["賃貸借"], ["囲繞地通行"]], near=20)["total"], 0)  # 片方が1件も無くても、断らずに0件を返す
        g = [["転貸"], ["承諾"], ["解除"]]                                                  # 「解除」は要旨に無い
        r = s(groups=g)
        self.assertEqual((r["total"], r["if_dropped"][2]), (0, {"group": ["解除"], "total": 1}))
        self.assertEqual([h["case_id"] for h in s(groups=g, min_groups=2)["hits"]], [119])
        self.assertEqual(s(groups=g, min_groups=2, law=["借地法1条"])["total"], 0)            # 参照法条は欠けを許さない
        store.insert(self.con, store.prepare([dict(rec(50, gist="転貸と承諾の刑事"), case_number="昭和37(あ)50")]))
        store.insert(self.con, store.prepare([dict(rec(51, gist="刑事でなく商標"), case_number="平成10(ワ)51")]))
        self.con.execute("UPDATE cases SET categories='[\"IPCase\"]' WHERE case_id=51")
        t = lambda **p: (s(terms=["刑事"], **p)["total"], s(terms=["刑事"], **p)["left_out"])
        self.assertEqual(t(), (0, {"知財": 1, "刑事": 1}))  # 何も付けなければ、知財と刑事は除いて、除いた件数を出す
        self.assertIn("include_criminal", s(terms=["刑事"])["notes"][0])
        self.assertEqual(t(include_criminal=True), (1, {"知財": 1}))
        self.assertEqual(t(include_criminal=True, include_ip=True), (2, {}))
        self.assertEqual(t(exclude_criminal=False, exclude_ip=False), (2, {}))
        self.assertEqual(t(exclude_criminal=True), (0, {"知財": 1}))
        self.assertEqual(s(case_number="昭和37(あ)50")["total"], 1)  # 番号で1件を探す時は除かない
        with self.assertRaises(search.QueryError):
            s(terms=["刑事"], include_ip=True, exclude_ip=True)
        p = search.passages(7, ["無断転貸"], self.con, width=50)
        self.assertIn("無断転貸", p["passages"][0]["text"])
        self.assertIn("無断", search.read_body(7, p["passages"][0]["offset"], 500, self.con)["text"])
        self.assertEqual(search.read_body(7, 0, 50000, self.con)["next"], 50000)
        self.assertTrue(search.verify(7, "末尾にある…転貸の語", self.con)["found"])
        self.assertFalse(search.verify(7, "転貸の語…末尾にある", self.con)["found"])         # 順が違えば認めない
        self.assertFalse(search.verify(7, "更新料の支払義務はない", self.con)["found"])
        self.assertIn("無い", search.verify(1195, "存在しない文です", self.con)["note"])       # 全文が無い時は断定しない
        r = search.verify(1195, "材料置場と借地法", self.con)  # 要旨にだけある文は、判決文の引用として認めない
        self.assertEqual((r["found"], r["in"], r["in_summary"]), (False, None, "gist"))
        self.assertIn("判示事項", r["note"])
        with self.assertRaises(search.QueryError):
            search.verify(7, "あ" * (search.MAX_QUOTE + 1), self.con)
        for bad in ({"groups": ["借地"]}, {"groups": [[]]}, {"terms": ["借地"], "near": 100}, {"groups": [["借地"]], "min_groups": 2},
                    {"terms": ["借地"], "view": "x"}, {"terms": ["借地"], "tags": ["x"]}, {"terms": ["借地"], "area": ["民事"]}):
            with self.assertRaises(search.QueryError, msg=str(bad)):
                s(**bad)

    def test_verify_span(self):
        body = "主文　本件上告を棄却する。解除は許されない。" + "ほかの事情について判断する。" * 60 + "特段の事情がある。"
        store.insert(self.con, store.prepare([rec(60, contents=body)]))
        r = search.verify(60, "解除は許されない…特段の事情がある", self.con)
        self.assertTrue(r["found"])
        self.assertGreater(r["span"], search.FAR)
        self.assertIn("離れている", r["note"])
        self.assertNotIn("note", search.verify(60, "本件上告を棄却する…解除は許されない", self.con))

    def test_bad_input(self):
        for p in ({}, {"not": ["無断"]}, {"terms": ["　"]}, {"terms": ["あ" * 101]}, {"foo": 1}, {"terms": ["a"], "limit": 999},
                  {"terms": ["a"], "in": ["x"]}, {"date_from": "昭和38"}, {"terms": ["最判昭38.9.26"], "date_from": "1990"}):
            with self.assertRaises(search.QueryError, msg=str(p)):
                search.search(p, self.con)
        self.assertEqual(self.ids(terms=['" OR 1 NEAR(']), [])  # 検索式の記号はただの文字

    def test_compare(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            path = os.path.join(d, "old.db")
            self.con.execute("INSERT INTO meta VALUES('norm_version',?)", (str(norm.NORM_VERSION),))
            self.con.commit()
            old = sqlite3.connect(path)
            self.con.backup(old)
            old.close()
            self.assertEqual(build.compare(path, self.con), [])
            self.con.execute("DELETE FROM segs WHERE case_id=119")
            self.con.execute("DELETE FROM cases WHERE case_id=119")
            self.assertEqual(len([b for b in build.compare(path, self.con) if "119" in b]) >= 2, True)  # 判決と語の両方で気づく


class Cites(unittest.TestCase):
    def setUp(self):
        self.con = con = sqlite3.connect(":memory:")
        con.row_factory = sqlite3.Row
        con.executescript(store.SCHEMA)
        day = lambda y, m, d, era="Showa": {"era": era, "year": y, "month": m, "day": d}
        head = "土地の賃貸借について判断する。" * 10
        for r in (rec(1, case_number="昭和42(オ)293", article_info="民集 第21巻10号2545頁", date=day(42, 12, 5)),
                  rec(2, case_number="昭和37(オ)1195", date=day(38, 9, 26)),
                  rec(3, case_number="昭和60(オ)9", date=day(62, 1, 8)),
                  rec(4, "HighCourt", court_name="東京高等裁判所", case_number="昭和37(ネ)5", date=day(40, 1, 1)),
                  rec(5, case_number="昭和50(オ)1", date=day(50, 1, 1), original_case_number="昭和37(ネ)5", contents=head +
                      "最高裁昭和四二年(オ)第二九三号同年一二月五日第三小法廷\n判決・民集二一巻一〇号二五四五頁、最高裁昭和三七年（オ）第一一九五号同三八年九月二六日判決。"
                      "原審昭和三七年（ネ）第五号昭和四〇年一月一日判決。大審院昭和一〇年四月二三日判決・民集二一巻一〇号二五四五頁。最高裁昭和六二年一月八日判決。高裁刑集一巻一号一頁"),
                  rec(6, case_number="昭和63(オ)1", date=day(63, 1, 1), contents=head + "最高裁昭和六二年一月八日判決を参照。昭和六二年一月八日に契約した。最高裁判所は、昭和四二年一二月五日、上告を棄却した。")):
            store.insert(con, store.prepare([r]))
        cites.refresh(con, None)
        store.refresh_coverage(con)

    def test_links(self):
        got = {(r[0], r[1]): r[2] for r in self.con.execute("SELECT case_id,cited_id,how FROM case_cites")}
        # 5→1・5→2 は番号。原審（4）・後の判決（5→3）・大審院の民集は入れない。6→3 は日付だけ
        self.assertEqual(got, {(5, 1): "number", (5, 2): "number", (6, 3): "date"})
        r = search.cites(1, self.con)
        self.assertEqual([x["case_id"] for x in r["cited_by"]], [5])
        self.assertEqual(r["cites"], [])
        cites.refresh(self.con, None, [5])  # 1件だけの作り直しで、ほかを消さない
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM case_cites").fetchone()[0], 3)
        with self.assertRaises(search.QueryError):
            search.cites(999, self.con)


class Text(unittest.TestCase):
    def test_page_numbers(self):
        self.assertEqual(store.clean_body("土\n- 3 -\n地"), "土\n地")
        listed = "甲\n1\n乙\n2\n丙\n3\n丁"
        self.assertEqual(store.clean_body(listed), listed)  # 箇条書きの番号は消さない
        page = "\n".join(["本文の行"] * 25)
        self.assertEqual(store.clean_body("\n".join([page, "1", page, "2", page, "3"])), "\n".join([page] * 3))
        self.assertEqual(store.clean_body("高" + chr(0xe001) + "橋"), "高〓橋")
        self.assertEqual(norm.normalize("高〓橋"), "高橋")

    def test_status(self):
        self.assertEqual(store.body_status("主文 本件を上告審として受理しない。申立費用は申立人らの負担とする。最高裁判所第一小法廷 裁判長裁判官"), "full")
        self.assertEqual(store.body_status("梗" * 55), "broken")
        self.assertEqual(store.body_status("- -" * 30), "broken")
        self.assertEqual(store.body_status(" "), "none")
        self.assertEqual(store.clean_body("表\n500\n300"), "表\n500\n300")

    def test_default_paths(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("HANREI_LOCAL_HOME", None)
            os.environ.pop("HANREI_DB", None)
            self.assertEqual(store.db_path(), os.path.join(os.path.expanduser("~"), ".hanrei-local", "hanrei.db"))
            os.environ["HANREI_LOCAL_HOME"] = os.path.join("x", "home")
            self.assertEqual(store.db_path(), os.path.join("x", "home", "hanrei.db"))
            self.assertEqual(store.repo_path(), os.path.join("x", "home", "data_set.git"))
            os.environ["HANREI_DB"] = os.path.join("y", "only.db")
            self.assertEqual(store.db_path(), os.path.join("y", "only.db"))


class Build(unittest.TestCase):
    """合成の元データ（通常のリポジトリ）から作る。元データには書き込まない（for-each-ref で確かめる）"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.d = self.tmp.name
        self.src = os.path.join(self.d, "data_set")
        os.makedirs(self.src)
        git(self.src, "init", "-q")
        self.quiet = lambda s: None

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, recs):
        shutil.rmtree(os.path.join(self.src, "precedent"), ignore_errors=True)
        os.makedirs(os.path.join(self.src, "precedent"))
        for r in recs:
            with open(os.path.join(self.src, "precedent", r["lawsuit_id"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(r, f, ensure_ascii=False)
        git(self.src, "add", "-A")
        git(self.src, "commit", "-qm", "x")

    def ids(self, db):
        con = sqlite3.connect(db)
        try:
            return sorted(r[0] for r in con.execute("SELECT case_id FROM cases"))
        finally:
            con.close()

    def test_first_build_in_empty_home(self):
        self.commit([rec(1, gist="借地の判断"), rec(2, gist="更新料の判断")])
        db = os.path.join(self.d, "home", "sub", "hanrei.db")  # 置き場も無い状態から作る
        cov = build.build(db, self.src, 1, self.quiet)
        self.assertEqual(cov["cases"], 2)
        self.assertEqual(self.ids(db), [1, 2])
        self.assertFalse(os.path.exists(db + ".building"))

    def test_missing_repo_guides_clone(self):
        db = os.path.join(self.d, "hanrei.db")
        with self.assertRaisesRegex(RuntimeError, "git clone --bare https://github.com/japanese-law-analysis/data_set.git"):
            build.build(db, os.path.join(self.d, "nothing.git"), 1, self.quiet)
        self.assertFalse(os.path.exists(db))

    def test_shrink_is_blocked_unless_allowed(self):
        db = os.path.join(self.d, "hanrei.db")
        self.commit([rec(1, gist="借地A"), rec(2, gist="借地B"), rec(3, gist="借地C")])
        build.build(db, self.src, 1, self.quiet)
        self.commit([rec(1, gist="借地A"), rec(3, gist="借地C")])
        with self.assertRaisesRegex(RuntimeError, "前にあった判決が 1 件"):
            build.build(db, self.src, 1, self.quiet)
        self.assertEqual(self.ids(db), [1, 2, 3])  # 止まった時は今の DB のまま
        build.build(db, self.src, 1, self.quiet, allow_shrink=True)
        self.assertEqual(self.ids(db), [1, 3])

    def test_source_repo_is_not_written(self):
        self.commit([rec(1, gist="借地の判断")])
        before = git(self.src, "for-each-ref")
        build.build(os.path.join(self.d, "hanrei.db"), self.src, 1, self.quiet)
        self.assertEqual(git(self.src, "for-each-ref"), before)

    def test_cli_build_search_stats(self):
        self.commit([rec(1, gist="借地の判断"), rec(2, gist="更新料の判断")])
        home = os.path.join(self.d, "home")
        env = dict(os.environ, HANREI_LOCAL_HOME=home, PYTHONDONTWRITEBYTECODE="1")
        env.pop("HANREI_DB", None)

        def run(*args):
            return subprocess.run([sys.executable, "-X", "utf8", "-m", "hanrei_local", *args], cwd=ROOT, env=env, capture_output=True)
        empty = os.path.join(self.d, "no-contrib")  # 投稿分の既定の場所（リポジトリの contrib/cases）に依らないよう、空の場所を渡す
        os.makedirs(empty)
        r = run("build", "--repo", self.src, "--contrib", empty)
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertTrue(os.path.exists(os.path.join(home, "hanrei.db")))
        r = run("search", "借地")
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("1件中 1〜1件", r.stdout.decode("utf-8"))
        r = run("stats")
        self.assertIn('"cases": 2', r.stdout.decode("utf-8"))
        r = run("search")  # 検索語も条件も無い
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
