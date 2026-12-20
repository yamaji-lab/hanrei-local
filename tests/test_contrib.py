# -*- coding: utf-8 -*-
"""投稿・手元の判決の試験（合成の判決だけを使う。ネットワーク不要）。

  python -X utf8 -m unittest -v tests.test_contrib
"""
import gzip
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from hanrei_local import build, cites, contrib, norm, search, store
from tests.test_unit import git, rec

BODY = "主文　本件上告を棄却する。上告費用は上告人の負担とする。" + "土地の賃貸借契約における転貸の承諾について判断する。" * 12
BODY_NEW = "主文　原判決を破棄する。事件を原審に差し戻す。" + "更新料の支払義務について判断する。" * 12
BODY_CITES = "主文　本件上告を棄却する。最高裁昭和37年(オ)第5号同38年9月26日判決を引用する。" + "土地の賃貸借について判断する。" * 10
URL = "https://www.courts.go.jp/app/hanrei_jp/detail3?id=%d"


def judgment(cid, **kw):
    """投稿の判決の例（合成）。既定は裁判所の URL 付き。"""
    j = {"case_id": cid, "court_name": "最高裁判所第一小法廷", "decided_on": "1963-09-26", "case_number": "昭和37(オ)%d" % cid,
         "source_url": URL % cid, "gist": "合成の要旨 %d" % cid, "body": BODY_NEW}
    j.update(kw)
    return j


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.d = self.tmp.name
        self.src = os.path.join(self.d, "data_set")
        os.makedirs(self.src)
        git(self.src, "init", "-q")
        self.home = os.path.join(self.d, "home")
        self.local = os.path.join(self.home, "local")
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

    def write_local(self, j, name=None):
        os.makedirs(self.local, exist_ok=True)
        with open(os.path.join(self.local, name or "%d.json" % j["case_id"]), "w", encoding="utf-8") as f:
            json.dump(j, f, ensure_ascii=False)

    def write_contrib(self, j, name=None):
        d = os.path.join(self.d, "contrib")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name or "%d.json" % j["case_id"]), "w", encoding="utf-8") as f:
            json.dump(j, f, ensure_ascii=False)
        return d

    def build_db(self, db, contrib_dir=None, local_dir=None, log=None):
        return build.build(db, self.src, 1, log or self.quiet, contrib_dir=contrib_dir, local_dir=local_dir)

    def conn(self, db):
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        return con


class Helpers(unittest.TestCase):
    def test_hostile_json(self):
        with tempfile.TemporaryDirectory() as d:
            for name, raw in (("deep", "[" * 200000 + "]" * 200000), ("digits", '{"case_id":' + "9" * 5000 + "}"),
                              ("surrogate", '{"court_name":"\\ud800"}')):
                path = os.path.join(d, name + ".json")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(raw)
                self.assertTrue(contrib.load(path, "public")[1], name)
            self.assertEqual(contrib.collect(d, None, lambda s: None), [])

    def test_era_label_by_date(self):
        self.assertEqual(store.label_of("2012-02-14"), "平成24年2月14日")
        self.assertEqual(store.label_of("1989-01-07"), "昭和64年1月7日")
        self.assertEqual(store.label_of("1989-01-08"), "平成1年1月8日")
        self.assertEqual(store.label_of("2019-05-01"), "令和1年5月1日")
        self.assertEqual(store.label_of("1963-09-26"), "昭和38年9月26日")
        self.assertIsNone(store.label_of("1868-01-24"))

    def test_court_url_forms(self):
        self.assertEqual(store.court_id_of("https://www.courts.go.jp/app/hanrei_jp/detail3?id=22208"), 22208)
        self.assertEqual(store.court_id_of("https://www.courts.go.jp/app/files/hanrei_jp/208/022208_hanrei.pdf"), 22208)
        self.assertEqual(store.court_id_of("https://www.courts.go.jp/hanrei/1195/detail2/index.html"), 1195)
        self.assertIsNone(store.court_id_of("https://www.courts.go.jp/app/hanrei_jp/detail3?id=1,2"))
        self.assertIsNone(store.court_id_of("http://www.courts.go.jp/hanrei/1195/detail2/index.html"))
        self.assertIsNone(store.court_id_of("https://courts.go.jp/hanrei/1195/detail2/index.html"))
        self.assertIsNone(store.court_id_of("https://www.courts.go.jp.example.com/hanrei/1195/detail2/index.html"))


class Check(unittest.TestCase):
    def test_public_rules(self):
        ok, errs, warns = contrib.check(judgment(1234), "public", "1234.json")
        self.assertEqual((errs, warns), ([], []))
        self.assertEqual(ok["case_id"], 1234)
        _, errs, _ = contrib.check(judgment(1234, source_url=None), "public")
        self.assertTrue(any("source_url がありません" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, source_url="https://example.com/hanrei/1234/detail2/index.html"), "public")
        self.assertTrue(any("source_url は裁判所" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, source_url=URL % 1299), "public")
        self.assertTrue(any("違います" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, source_url="https://www.courts.go.jp.evil.example/app/hanrei_jp/detail3?id=1234"), "public")
        self.assertTrue(errs)
        _, errs, _ = contrib.check(judgment(contrib.AUTO_BASE + 1), "public")
        self.assertTrue(any("採番の帯" in e for e in errs))

    def test_types_and_fields(self):
        _, errs, _ = contrib.check(judgment(1234, decided_on="1963-02-30"), "public")
        self.assertTrue(any("decided_on" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, decided_on="2999-01-01"), "public")
        self.assertTrue(any("今日より後" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, holdng="綴り違い"), "public")
        self.assertTrue(any("知らない項目" in e for e in errs))
        _, errs, _ = contrib.check(judgment(True), "public")
        self.assertTrue(any("case_id は1以上の整数" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, gist="a\x01b"), "public")
        self.assertTrue(any("制御文字" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, cited="最高裁"), "public")
        self.assertTrue(any("cited は文字列の配列" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, body="短い"), "public")
        self.assertTrue(any("body が読めません" in e for e in errs))
        _, errs, _ = contrib.check(judgment(1234, body=None, gist=None, holding=None), "public")
        self.assertTrue(any("どれか1つ" in e for e in errs))
        self.assertEqual(contrib.check([1, 2], "public")[1][0][:6], "トップレベル")

    def test_file_name_and_duplicates(self):
        _, errs, _ = contrib.check(judgment(1234), "public", "9999.json")
        self.assertTrue(any("ファイル名は 1234.json" in e for e in errs))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            for n, j in (("1234.json", judgment(1234)), ("x.json", judgment(1234))):
                with open(os.path.join(d, n), "w", encoding="utf-8") as f:
                    json.dump(j, f, ensure_ascii=False)
            res = contrib.check_files([os.path.join(d, "1234.json"), os.path.join(d, "x.json")], "public")
            self.assertTrue(all(r[2] for r in res))

    def test_personal_info_warnings_only(self):
        _, errs, warns = contrib.check(judgment(1234, gist="連絡先 03-1234-5678 と a@example.com、東京都千代田区丸の内1丁目"), "public")
        self.assertEqual(errs, [])
        self.assertEqual(len(warns), 3)
        self.assertFalse(any("連絡先" in w for w in warns))  # 内容は表示しない

    def test_local_rules_allow_missing_url(self):
        j, errs, _ = contrib.check({"court_name": "東京地方裁判所", "decided_on": "1975-10-02", "case_number": "昭和50(ワ)1",
                                    "gist": "手元の判決の要旨"}, "local")
        self.assertEqual(errs, [])
        self.assertNotIn("case_id", j)


class Overlay(Base):
    def setUp(self):
        super().setUp()
        self.commit([
            rec(1195, gist="材料置場と借地法", ref_law="借地法1条"),              # 全文なし
            rec(119, gist="転貸の承諾", contents=BODY),                          # 全文あり
            rec(300, contents=BODY_CITES, gist="引用の判決"),                    # 昭和37(オ)5 を引く（未解決）
        ])

    def test_fill_empty_and_never_overwrite(self):
        d = self.write_contrib(judgment(1195, citation="民集 第17巻8号1069頁", gist="上書きされない要旨", body=BODY_NEW,
                                        case_name="土地明渡"), "1195.json")
        self.write_contrib(judgment(119, holding="裁判要旨の補足", body=BODY_NEW, gist="上書きされない"), "119.json")
        db = os.path.join(self.d, "hanrei.db")
        self.build_db(db, contrib_dir=d)
        con = self.conn(db)
        r = con.execute("SELECT * FROM cases WHERE case_id=1195").fetchone()
        self.assertEqual((r["text_source"], r["text_file"], r["citation"]), ("contrib", "1195.json", "民集 第17巻8号1069頁"))
        self.assertEqual(r["gist"], "材料置場と借地法")  # 元データの要旨は残る
        self.assertEqual(r["record_source"], "dataset")
        self.assertEqual(json.loads(r["fills"])["citation"]["file"], "1195.json")
        r = con.execute("SELECT * FROM cases WHERE case_id=119").fetchone()
        self.assertEqual(r["text_source"], "dataset")           # 元データの全文は上書きしない
        self.assertEqual(r["holding"], "裁判要旨の補足")          # 空欄は埋める
        self.assertEqual(r["gist"], "転貸の承諾")
        con.close()
        db_con = store.connect(db)
        self.assertEqual([h["case_id"] for h in search.search({"terms": ["更新料の支払義務"]}, db_con)["hits"]], [1195])
        self.assertEqual(search.search({"terms": ["上告費用は上告人"]}, db_con)["total"], 1)  # 119 の全文だけ（投稿の本文では上書きしない）
        self.assertEqual(search.search({"terms": ["原判決を破棄"]}, db_con)["total"], 1)  # 1195 の本文は読める
        h = search.search({"terms": ["更新料の支払義務"], "view": "brief"}, db_con)["hits"][0]
        self.assertIn("裁判所の原本と照合", h["origin"])
        self.assertTrue(search.verify(119, "土地の賃貸借契約における転貸の承諾について判断する。", db_con)["found"])
        self.assertIn("原本と照合", search.verify(119, "裁判要旨の補足", db_con)["origin"])  # 空欄を埋めた欄があるので注意が出る
        self.assertIsNone(search.verify(300, "土地の賃貸借について判断する。", db_con)["origin"])
        db_con.close()

    def test_unreadable_body_replaced_only_when_readable(self):
        d = self.write_contrib(judgment(1195, body="短い"), "1195.json")
        db = os.path.join(self.d, "hanrei.db")
        self.build_db(db, contrib_dir=d)
        con = store.connect(db)
        self.assertEqual(search.get_case(1195, con)["text_status"], "none")  # 読めない本文は入れない（既に検査で落ちる）
        con.close()


class AddAndRebuild(Base):
    """add した後の DB と、同じ判決を入れて作り直した DB の結果が同じになること"""

    def setUp(self):
        super().setUp()
        self.commit([
            rec(1195, gist="材料置場と借地法", ref_law="借地法1条"),
            rec(119, gist="転貸の承諾", contents=BODY),
            rec(300, contents=BODY_CITES, gist="引用の判決"),   # 昭和37(オ)5 を引く。追加するまで未解決
            rec(301, gist="別の判決", contents="主文　本件上告を棄却する。最高裁昭和50年(オ)第77号を引く。" + "土地の賃貸借について判断する。" * 10),
        ])
        self.db_add = os.path.join(self.d, "add.db")
        self.build_db(self.db_add)
        self.add_files = [
            judgment(7777, case_number="昭和37(オ)5", gist="転貸と解除の判断", holding="裁判要旨", ref_law="借地法9条"),  # 300 が引いていた判決
            judgment(1195, citation="民集 第17巻8号1069頁", body=BODY_NEW),   # 元データの穴埋め（全文なし → 全文あり）
            {"court_name": "東京地方裁判所", "decided_on": "1975-10-02", "case_number": "昭和50(ワ)1", "gist": "手元の判決の要旨（ID は振られる）"},
        ]

    def snapshot(self, db):
        con = store.connect(db)
        try:
            out = {"coverage": search.coverage(con)}
            for t in ("材料置場", "転貸", "上告費用は上告人", "更新料の支払義務", "賃貸借", "手元の判決の要旨", "解除"):
                out["s:" + t] = search.search({"terms": [t], "limit": 200, "view": "brief", "include_ip": True}, con)
            ids = [r[0] for r in con.execute("SELECT case_id FROM cases ORDER BY case_id")]
            for cid in ids:
                out["c:%d" % cid] = search.cites(cid, con)
                out["g:%d" % cid] = search.get_case(cid, con)
                out["v:%d" % cid] = search.verify(cid, "土地の賃貸借契約における転貸の承諾について判断する。", con)
            return json.loads(json.dumps(out, ensure_ascii=False, default=str))
        finally:
            con.close()

    def test_add_then_same_as_rebuild(self):
        msgs = []
        for i, j in enumerate(self.add_files):
            p = os.path.join(self.d, "in%d.json" % i)
            with open(p, "w", encoding="utf-8") as f:
                json.dump(j, f, ensure_ascii=False)
            r = contrib.add(p, db=self.db_add, home=self.home, log=msgs.append)
            msgs.append(r["message"])
        # 元データだけの DB に、同じ判決を local の分として重ねて作り直す
        db_build = os.path.join(self.d, "build.db")
        self.build_db(db_build, local_dir=self.local)
        self.assertEqual(self.snapshot(self.db_add), self.snapshot(db_build))
        # 穴埋めされた 300 の引用が、後から入れた 7777 へつながっている
        con = store.connect(self.db_add)
        self.assertEqual([x[0] for x in con.execute("SELECT case_id FROM case_cites WHERE cited_id=7777")], [300])
        con.close()

    def test_add_resolves_same_judgment_and_auto_id(self):
        p = os.path.join(self.d, "same.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"court_name": "最高裁判所第一小法廷", "decided_on": "1963-09-26", "case_number": "昭和37(オ)1195",
                       "gist": "重複でない要旨", "body": BODY_NEW}, f, ensure_ascii=False)
        r = contrib.add(p, db=self.db_add, home=self.home, log=self.quiet)
        self.assertEqual(r["case_id"], 1195)  # 同じ判決は既存の ID に足す
        q = os.path.join(self.d, "auto.json")
        with open(q, "w", encoding="utf-8") as f:
            json.dump({"court_name": "東京地方裁判所", "decided_on": "1975-10-02", "case_number": "昭和50(ワ)9", "gist": "要旨だけ"}, f)
        r = contrib.add(q, db=self.db_add, home=self.home, log=self.quiet)
        self.assertGreaterEqual(r["case_id"], contrib.AUTO_BASE + 1)
        with open(r["path"], encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["case_id"], r["case_id"])  # 振った ID は保存するファイルに書き戻す
        con = store.connect(self.db_add)
        row = con.execute("SELECT * FROM cases WHERE case_id=?", (r["case_id"],)).fetchone()
        self.assertIsNone(search.urls(row)[0])  # 原本の URL が無い手元の判決は、番号から URL を作らない
        self.assertIn("原本と照合", search.get_case(r["case_id"], con)["origin"] or "原本と照合")
        con.close()
        again = contrib.add(q, db=self.db_add, home=self.home, log=self.quiet)  # 同じ内容の再投入は変えない
        self.assertEqual(again["case_id"], r["case_id"])
        bad = os.path.join(self.d, "bad.json")
        with open(bad, "w", encoding="utf-8") as f:
            json.dump({"court_name": "東京地方裁判所", "decided_on": "1975-10-02", "case_number": "昭和50(ワ)9", "gist": "別の内容"}, f)
        with self.assertRaises(contrib.ContribError):
            contrib.add(bad, db=self.db_add, home=self.home, log=self.quiet)

    def test_add_without_database_writes_local_only(self):
        p = os.path.join(self.d, "nodb.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump(judgment(8888), f, ensure_ascii=False)
        r = contrib.add(p, db=os.path.join(self.d, "none.db"), home=self.home, log=self.quiet)
        self.assertTrue(os.path.exists(os.path.join(self.local, "8888.json")))
        self.assertIn("次の build", r["message"])


class Build(Base):
    def test_broken_file_is_skipped_with_warning(self):
        self.commit([rec(1195, gist="材料置場と借地法")])
        self.write_local(judgment(9001, gist="正しい判決"), "9001.json")
        os.makedirs(self.local, exist_ok=True)
        with open(os.path.join(self.local, "9002.json"), "w", encoding="utf-8") as f:
            f.write("{ 壊れた JSON")
        with open(os.path.join(self.local, "9003.json"), "w", encoding="utf-8") as f:
            json.dump({"case_id": 9003, "court_name": "x", "decided_on": "1963-02-30", "case_number": "1", "gist": "a"}, f)
        logs = []
        db = os.path.join(self.d, "hanrei.db")
        cov = self.build_db(db, local_dir=self.local, log=logs.append)
        self.assertEqual(cov["cases"], 2)
        self.assertTrue(any("9002.json を飛ばしました" in x for x in logs))
        self.assertTrue(any("9003.json を飛ばしました" in x for x in logs))
        con = store.connect(db)
        self.assertEqual(search.get_case(9001, con)["record_source"], "local")
        con.close()

    def write_pack(self, items, name="a.jsonl.gz", cut=0):
        d = os.path.join(self.home, "packs")
        os.makedirs(d, exist_ok=True)
        raw = gzip.compress("".join((x if isinstance(x, str) else json.dumps(x, ensure_ascii=False)) + "\n" for x in items).encode())
        with open(os.path.join(d, name), "wb") as f:
            f.write(raw[:-cut] if cut else raw)
        return d

    def test_pack_order_and_bad_lines(self):
        self.commit([rec(1, contents=BODY), rec(2)])
        packs = self.write_pack([judgment(1), judgment(2), judgment(3), "{壊れた行", "{壊れた行", judgment(3), judgment(4, source_url=URL % 9),
                                 judgment(5), judgment(2, decided_on="1970-01-01")])
        self.write_contrib(judgment(5, body=BODY_CITES, case_name="投稿の事件名"))
        logs = []
        db = os.path.join(self.home, "p.db")
        build.build(db, self.src, workers=1, log=logs.append, contrib_dir=os.path.join(self.d, "contrib"), pack_dir=packs)
        con = store.connect(db)
        try:
            got = {r["case_id"]: r for r in con.execute("SELECT * FROM cases")}
        finally:
            con.close()
        self.assertEqual(sorted(got), [1, 2, 3, 5])
        self.assertEqual([got[i]["text_source"] for i in (1, 2, 3, 5)], ["dataset", "pack", "pack", "pack"])  # 元データの全文は残り、先に入った物が勝つ
        self.assertEqual((got[3]["record_source"], got[5]["case_name"]), ("pack", "投稿の事件名"))
        for n in (4, 5, 6, 7, 9):
            self.assertTrue(any("a.jsonl.gz の %d行目" % n in x for x in logs), n)

    def test_cut_pack_stops_build_and_keeps_db(self):
        self.commit([rec(1, contents=BODY)])
        db = os.path.join(self.home, "p.db")
        build.build(db, self.src, workers=1, log=self.quiet)
        with open(db, "rb") as f:
            before = f.read()
        packs = self.write_pack([judgment(i, gist="要旨%d" % i) for i in range(2, 40)], cut=12)
        with self.assertRaises(contrib.ContribError):
            build.build(db, self.src, workers=1, log=self.quiet, pack_dir=packs)
        with open(db, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_pack_size_limits(self):
        path = os.path.join(self.write_pack([judgment(1), judgment(2)]), "a.jsonl.gz")
        for name, size in (("MAX_FILE", 500), ("MAX_PACK", 1500)):
            with mock.patch.object(contrib, name, size), self.assertRaises(contrib.ContribError):
                list(contrib.read_pack(path))

    def test_schema_mismatch_asks_for_rebuild(self):
        self.commit([rec(1195, gist="材料置場と借地法")])
        db = os.path.join(self.d, "hanrei.db")
        self.build_db(db)
        c = sqlite3.connect(db)
        c.execute("DELETE FROM meta WHERE key='schema'")
        c.commit()
        c.close()
        with self.assertRaisesRegex(RuntimeError, "build で作り直して"):
            store.connect(db)

    def test_wanted_order_and_kinds(self):
        self.commit([
            rec(1195, gist="材料置場と借地法"),
            rec(301, contents="主文　本件上告を棄却する。最高裁昭和50年(オ)第77号を引く。" + "土地の賃貸借について判断する。" * 10),
            rec(302, contents="主文　本件上告を棄却する。最高裁昭和50年(オ)第77号を引く。" + "土地の賃貸借について判断する。" * 10),
            rec(303, contents="主文　本件上告を棄却する。最高裁昭和51年(オ)第88号を引く。" + "土地の賃貸借について判断する。" * 10),
            rec(304, contents="主文　本件上告を棄却する。最高裁昭和37年(オ)第1195号を引く。" + "土地の賃貸借について判断する。" * 10),
        ])
        db = os.path.join(self.d, "hanrei.db")
        self.build_db(db)
        con = store.connect(db)
        try:
            w = cites.wanted(con, 10)
        finally:
            con.close()
        items = w["items"]
        self.assertEqual((items[0]["kind"], items[0]["key"], items[0]["cited_by"]), ("missing", "昭和50(オ)77", 2))
        self.assertEqual(items[0]["citing_ids"], [301, 302])
        kinds = {(x["kind"], x.get("key", x.get("case_id")), x["cited_by"]) for x in items}
        self.assertIn(("missing", "昭和51(オ)88", 1), kinds)
        self.assertIn(("no_full_text", 1195, 1), kinds)
        self.assertEqual(cites.wanted(store.connect(db), 1)["items"][0]["cited_by"], 2)


if __name__ == "__main__":
    unittest.main()
