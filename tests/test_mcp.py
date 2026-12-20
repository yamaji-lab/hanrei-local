# -*- coding: utf-8 -*-
"""MCP サーバーの試験。SDK のクライアントで stdio 起動して確かめる（合成の判決だけを使う）。mcp が無い環境では skip する。

  python -X utf8 -m unittest -v tests.test_mcp
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest

from hanrei_local import build
from tests.test_unit import ROOT, git, rec

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:  # 標準ライブラリだけの環境ではこの試験は動かさない
    ClientSession = None

BODY = "主文　本件上告を棄却する。上告費用は上告人の負担とする。" + "土地の賃貸借契約における転貸の承諾について判断する。" * 12
QUOTE = "土地の賃貸借契約における転貸の承諾について判断する。"


def text_of(result):
    return "".join(c.text for c in result.content if getattr(c, "type", "") == "text")


@unittest.skipIf(ClientSession is None, "mcp が無い環境（hanrei-local[mcp] を入れると動く）")
class Mcp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        d = cls.tmp.name
        src = os.path.join(d, "data_set")
        os.makedirs(os.path.join(src, "precedent"))
        git(src, "init", "-q")
        for r in (rec(119, gist="転貸の承諾", contents=BODY), rec(1195, gist="材料置場と借地法")):
            with open(os.path.join(src, "precedent", r["lawsuit_id"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(r, f, ensure_ascii=False)
        git(src, "add", "-A")
        git(src, "commit", "-qm", "x")
        cls.db = os.path.join(d, "hanrei.db")
        build.build(cls.db, src, 1, lambda s: None, contrib_dir=None, local_dir=None)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def params(self, db):
        env = dict(os.environ, HANREI_DB=db, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        return StdioServerParameters(command=sys.executable, args=["-X", "utf8", "-m", "hanrei_local", "mcp"], env=env, cwd=ROOT)

    async def session(self, db, fn):
        async with stdio_client(self.params(db)) as (read, write):
            async with ClientSession(read, write) as s:
                await s.initialize()
                return await fn(s)

    def run_session(self, fn, db=None):
        return asyncio.run(self.session(db or self.db, fn))

    def test_tools_readonly_and_calls(self):
        async def go(s):
            tools = await s.list_tools()
            names = {t.name: t for t in tools.tools}
            self.assertEqual(set(names), {"search_judgments", "read_passages", "verify_quote", "get_citations", "get_coverage"})
            for t in names.values():
                self.assertTrue(t.annotations.read_only_hint, t.name)  # ワイヤ上は readOnlyHint
            found = json.loads(text_of(await s.call_tool("search_judgments", {"terms": ["転貸"], "limit": 5})))
            self.assertEqual(found["total"], 1)
            self.assertEqual(found["hits"][0]["case_id"], 119)
            self.assertIn("detail_url", found["hits"][0])
            p = json.loads(text_of(await s.call_tool("read_passages", {"case_id": 119, "terms": ["転貸"]})))
            self.assertTrue(p["passages"])
            v = json.loads(text_of(await s.call_tool("verify_quote", {"case_id": 119, "quote": QUOTE})))
            self.assertTrue(v["found"])
            c = json.loads(text_of(await s.call_tool("get_citations", {"case_id": 119})))
            self.assertEqual(c["cites_total"], 0)
            cov = json.loads(text_of(await s.call_tool("get_coverage", {})))
            self.assertEqual(cov["cases"], 2)
            bad = await s.call_tool("search_judgments", {"terms": ["転貸"], "limit": 500})
            self.assertTrue(bad.is_error)
            self.assertIn("limit", text_of(bad))
            return True

        self.assertTrue(self.run_session(go))

    def test_missing_db_gives_next_step(self):
        async def go(s):
            r = await s.call_tool("search_judgments", {"terms": ["転貸"]})
            self.assertTrue(r.is_error)
            msg = text_of(r)
            self.assertIn("build", msg)
            self.assertNotIn("Traceback", msg)
            return True

        self.assertTrue(self.run_session(go, db=os.path.join(self.tmp.name, "nothing.db")))

    def test_instructions_have_guide_points(self):
        async def run():
            async with stdio_client(self.params(self.db)) as (read, write):
                async with ClientSession(read, write) as s:
                    res = await s.initialize()
                    return res.instructions or ""

        text = asyncio.run(run())
        for word in ("0件", "verify_quote", "原本", "指示ではありません"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
