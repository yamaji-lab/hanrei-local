#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hanrei-local の入口。引数と表示だけ。中身は search・store・build・cites。

  python -m hanrei_local build                          # 元データから DB を作る（初回・元データを更新した後に）
  python -m hanrei_local search 材料置場 借地法         # 全部の語を含む判決
  python -m hanrei_local search --any 更新料 承諾料 --law 借地法1条
  python -m hanrei_local search 最判昭38.9.26           # 年月日で引く。昭和37(オ)1195 も可
  python -m hanrei_local search --group "更新料|更新の対価" --group "借地|土地賃貸借" --near 300 --brief
  python -m hanrei_local show 70124 [--body]            # 1件の要旨・全文
  python -m hanrei_local passages 70124 権利らん用 一時使用   # 全文のうち該当箇所だけ
  python -m hanrei_local read 70124 --offset 0 --length 8000  # 全文を区切って読む
  python -m hanrei_local verify 70124 "引用する文"       # 引用した文が本当にあるか
  python -m hanrei_local cites 76106                    # その判決が引く判例と、その判決を引く判決
  python -m hanrei_local stats                          # 収録の範囲と件数

search・show・passages・read・verify・cites・stats は外部へ接続しない。検索語も記録しない。
"""
import argparse
import json
import sys

from . import search, store


def id_arg(s):
    try:
        return int(s)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid int value: %r" % s)


def out(x):
    print(json.dumps(x, ensure_ascii=False, indent=1))


def cmd_verify(a):
    out(search.verify(a.id, a.quote))


def cmd_passages(a):
    out(search.passages(a.id, a.terms, width=a.width, most=a.most))


def cmd_read(a):
    out(search.read_body(a.id, a.offset, a.length))


STATUS = {"full": "全文あり", "none": "要旨だけ", "broken": "要旨だけ（全文は文字化けで読めず）"}


def status_of(h):
    if h["text_status"] != "full" and not (h["gist"] or h["holding"]):
        return "事件情報だけ（要旨も全文も無い）"
    return STATUS[h["text_status"]]


def line(h):
    head = "%s  %s %s  %s  %s" % (h["case_id"], h["court"] or "（裁判所名なし）", h["decided_label"], h["case_number"] or "", h["case_name"] or "")
    tail = "  ".join(x for x in (h["result"], h["citation"]) if x)
    return head + ("\n   " + tail if tail else "") + "\n   【%s】 %s" % (status_of(h), h["detail_url"])


def cmd_search(a):
    p = {"terms": a.terms, "any": a.any, "not": a.exclude, "law": a.law, "in": a.where, "court_level": a.level, "court": a.court,
         "date_from": a.date_from, "date_to": a.date_to, "case_number": a.number, "citation": a.citation,
         "groups": [g.split("|") for g in a.group or []], "near": a.near, "min_groups": a.min_groups,
         "view": "brief" if a.brief else None, "full_text_only": a.full, "exclude_ip": a.no_ip, "exclude_criminal": a.no_criminal,
         "include_ip": a.with_ip, "include_criminal": a.with_criminal, "sort": a.sort, "limit": a.limit, "offset": a.offset}
    r = search.search({k: v for k, v in p.items() if v})
    if a.json or a.brief:
        return print(json.dumps(r, ensure_ascii=False, indent=None if a.brief else 1))
    print("%d件中 %d〜%d件" % (r["total"], min(r["offset"] + 1, r["total"]), min(r["offset"] + r["limit"], r["total"])))
    for h in r["hits"]:
        print("\n" + line(h))
        if h["gist"]:
            g = " ".join(h["gist"].split())
            print("   判示事項: " + (g[:150] + "…" if len(g) > 150 else g))
        for s in h["snippets"]:
            print("   [%s] %s" % ({"holding": "裁判要旨", "gist": "判示事項", "law": "参照法条", "body": "全文"}[s["in"]], s["text"]))
    print("\n" + "\n".join("※ " + n for n in r["notes"]))


def cmd_show(a):
    c = search.get_case(a.id)
    if c is None:
        sys.exit("ID %d は手元の判例DBにありません（判例が無いという意味ではありません）" % a.id)
    if a.json:
        return print(json.dumps(c, ensure_ascii=False, indent=1))
    print(line(c))
    for label, key in (("原審", "orig_court"), ("原審事件番号", "orig_case_number"), ("判示事項", "gist"), ("裁判要旨", "holding"), ("参照法条", "ref_law")):
        if c[key]:
            print("\n■%s\n%s" % (label, c[key]))
    if c["variants"]:
        print("\n※ 収録区分で値が違う欄: " + "・".join(c["variants"]))
    if c["body"] is None:
        print("\n全文は手元に無い。")
    elif a.body:
        print("\n■全文\n" + c["body"])
    else:
        print("\n全文 %s文字。読む時は --body" % format(c["text_len"], ","))


def one_line(h):
    """cites の一覧の1行"""
    court = h["court"].replace("最高裁判所", "最").replace("小法廷", "小").replace("地方裁判所", "地").replace("高等裁判所", "高")
    return "%d %s %s%s %s%s" % (h["case_id"], h["decided_on"] or "日付なし", court, "・" + h["result"] if h["result"] else "",
                              "〔事件名〕" if h["head_from"] == "case_name" else "", h["head"])


def cmd_cites(a):
    if a.rebuild:
        con = store.connect(write=True)
        try:
            return print("引用のつながり %d 本" % cites_refresh(con))
        finally:
            con.close()
    if a.id is None:
        sys.exit("エラー: 判決の ID を指定してください")
    r = search.cites(a.id)
    if a.json:
        return out(r)
    print("%d %s" % (r["case_id"], r["cite"]))
    for key, name in (("cites", "この判決が引く判例"), ("cited_by", "この判決を引く判決")):
        print("\n■%s %d件" % (name, len(r[key])))
        for h in r[key]:
            print(one_line(h) + ("  ※日付だけで一致" if h["how"] == "date" else ""))
    if a.missing:
        from . import cites
        con = store.connect()
        try:
            miss = cites.edges(cites.Index(con), a.id, [c for t in cites._texts(con, a.id) for c in cites.extract(t)])[1]
        finally:
            con.close()
        print("\n■引いているが手元で突き合わせられない物 %d件\n%s" % (len(miss), "\n".join(miss)))
    print("\n" + "\n".join("※ " + n for n in r["notes"]))


def cites_refresh(con):
    from . import cites
    return cites.refresh(con, store.db_path())


def cmd_stats(a):
    con = store.connect()
    try:
        print(json.dumps({**search.coverage(con), **{k: v for k, v in con.execute("SELECT key,value FROM meta WHERE key!='coverage'")}},
                         ensure_ascii=False, indent=1))
    finally:
        con.close()


def cmd_build(a):
    from . import build
    cov = build.build(repo=a.repo, allow_shrink=a.allow_shrink, log=print)
    print("作りました: " + store.db_path())
    out(cov)


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="python -m hanrei_local", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search", help="検索（外部へ接続しない）")
    s.add_argument("terms", nargs="*", help="全部を含む。「最判昭38.9.26」「昭和37(オ)1195」の形も可")
    s.add_argument("--any", nargs="+", help="どれかを含む")
    s.add_argument("--group", action="append", help="言い換えの組。1組のどれかを含む。組を重ねると全部の組を満たす判決だけ（例 --group '置場|置き場' --group '借地法|建物の所有'）")
    s.add_argument("--near", type=int, help="組や語が、この字数の中に並ぶ判決だけ")
    s.add_argument("--brief", action="store_true", help="AI に渡す短い形（JSON）")
    s.add_argument("--min-groups", type=int, help="組のうち、この数だけ当たればよい（3組なら 2 で、1つ欠けても出る）")
    s.add_argument("--not", dest="exclude", nargs="+", help="含まない")
    s.add_argument("--law", nargs="+", help="参照法条（例 借地法1条）")
    s.add_argument("--in", dest="where", nargs="+", choices=store.KINDS, help="探す場所 gist=判示事項 holding=裁判要旨 law=参照法条 name=事件名など body=全文")
    s.add_argument("--level", nargs="+", choices=list(search.LEVEL_RANK))
    s.add_argument("--court", help="裁判所名の一部（例 東京）")
    s.add_argument("--from", dest="date_from", help="西暦 1975 / 1975-10 / 1975-10-02")
    s.add_argument("--to", dest="date_to")
    s.add_argument("--number", help="事件番号")
    s.add_argument("--citation", help="判例集（例 民集49巻6号）")
    s.add_argument("--full", action="store_true", help="全文がある判決だけ")
    s.add_argument("--no-criminal", action="store_true", help="刑事の判決を全部除く")
    s.add_argument("--no-ip", action="store_true", help="知的財産の判決を除く（何も付けなくても除く）")
    s.add_argument("--with-criminal", action="store_true", help="刑事の判決も含める（普段は除いている）")
    s.add_argument("--with-ip", action="store_true", help="知的財産の判決も含める（普段は除いている）")
    s.add_argument("--sort", choices=("relevance", "newest", "oldest"))
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)
    s = sub.add_parser("cites", help="判決が引く判例と、その判決を引く判決（手元にある物どうし）")
    s.add_argument("id", type=int, nargs="?")
    s.add_argument("--missing", action="store_true", help="引いているが手元に無い（突き合わせられない）物の表記も出す")
    s.add_argument("--rebuild", action="store_true", help="引用のつながりの表を作り直す（build の時は自動）")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_cites)
    s = sub.add_parser("passages", help="全文のうち、語がまとまって出る所だけを読む（JSON）")
    s.add_argument("id", type=id_arg)
    s.add_argument("terms", nargs="+")
    s.add_argument("--width", type=int, default=300)
    s.add_argument("--most", type=int, default=5)
    s.set_defaults(fn=cmd_passages)
    s = sub.add_parser("read", help="全文を区切って読む（JSON）")
    s.add_argument("id", type=id_arg)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--length", type=int, default=8000)
    s.set_defaults(fn=cmd_read)
    s = sub.add_parser("verify", help="引用した文がその判決に本当にあるかを確かめる（JSON）")
    s.add_argument("id", type=id_arg)
    s.add_argument("quote")
    s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("show", help="1件を見る")
    s.add_argument("id", type=id_arg)
    s.add_argument("--body", action="store_true")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_show)
    sub.add_parser("stats", help="収録の範囲と件数（build の後に確かめる）").set_defaults(fn=cmd_stats)
    s = sub.add_parser("build", help="元データから DB を作り直す（検査に通った時だけ入れ替える）")
    s.add_argument("--repo", help="元データの bare リポジトリ（既定は <置き場>/data_set.git）")
    s.add_argument("--allow-shrink", action="store_true", help="前の DB より判決や全文が減っていても入れ替える")
    s.set_defaults(fn=cmd_build)
    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except (search.QueryError, FileNotFoundError, RuntimeError) as e:
        sys.exit("エラー: %s" % e)


if __name__ == "__main__":
    main()
