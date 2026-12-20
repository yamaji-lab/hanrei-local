# -*- coding: utf-8 -*-
"""元データ（bare の git リポジトリ）から DB を作り直す。外部へは接続しない。

元データのリポジトリには書き込まない（読むだけ）。作った DB は、検査に通った時だけ今の DB と入れ替える。
"""
import collections
import itertools
import json
import os
import sqlite3
import subprocess
import threading
import time
from multiprocessing import Pool

from . import cites, contrib, norm, search, store

TERMS = ["借地", "転貸", "材料置場", "借", "底地", "更新料", "借地法", "承諾料", "増改築", "地代増額", "連棟", "無断転貸", "よつて",
         "賃借権の譲渡", "信頼関係を破壊", "正当事由", "囲繞地", "瑕疵担保", "東京地方裁判所", "の"]
EXPECT = [(["材料置場", "借地法"], 70124), (["昭和37(オ)1195"], 70124), (["最判昭42.12.5"], 56305), (["最判昭50.10.2"], 66823),
          (["最判平7.6.29"], 76106), (["最判昭58.9.9"], 62275)]
CLONE = "git clone --bare https://github.com/japanese-law-analysis/data_set.git"


def read_dataset(repo, rev="HEAD"):
    """(判決ごとの records, 元データの版, ファイル数)。Windows で展開できない名前があるので git から直接読む（読むだけ）。"""
    rev = subprocess.run(["git", "-C", repo, "rev-parse", rev + "^{commit}"], capture_output=True, check=True).stdout.decode().strip()
    ls = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "-z", rev, "precedent/"], capture_output=True, check=True).stdout.decode("utf-8")
    shas = [x.split("\t", 1)[0].split()[2] for x in ls.split("\0") if x and not x.endswith("/list.json")]
    p = subprocess.Popen(["git", "-C", repo, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def feed():
        for s in shas:
            p.stdin.write((s + "\n").encode())
        p.stdin.close()
    threading.Thread(target=feed, daemon=True).start()
    cases = collections.defaultdict(list)
    for _ in shas:
        size = int(p.stdout.readline().split()[2])
        rec = json.loads(p.stdout.read(size))
        p.stdout.read(1)
        cases[rec["lawsuit_id"]].append(rec)
    p.stdout.close()
    if p.wait():
        raise RuntimeError("元データを読めません（%s）" % rev)
    return cases, rev, len(shas)


def compare(old_path, con):
    """前の DB より減っていたら止める。件数・読める全文・決まった語の当たり を見る。"""
    old = store.open_ro(old_path)
    try:
        lost = {r[0] for r in old.execute("SELECT case_id FROM cases")} - {r[0] for r in con.execute("SELECT case_id FROM cases")}
        dim = {r[0] for r in old.execute("SELECT case_id FROM cases WHERE text_status='full'")} - {
            r[0] for r in con.execute("SELECT case_id FROM cases WHERE text_status='full'")}
        bad = []
        if lost:
            bad.append("前にあった判決が %d 件ありません（例 %s）" % (len(lost), sorted(lost)[:3]))
        if dim:
            bad.append("前に読めた全文が %d 件読めません（例 %s）" % (len(dim), sorted(dim)[:3]))
        same = old.execute("SELECT value FROM meta WHERE key='norm_version'").fetchone()[0] == str(norm.NORM_VERSION)
        for w in TERMS if same else ():
            gone = set(search._lookup(old, norm.normalize(w), None)) - set(search._lookup(con, norm.normalize(w), None))
            if gone:
                bad.append("「%s」で前に出た判決が %d 件出ません（例 %s）" % (w, len(gone), sorted(gone)[:3]))
        return bad
    finally:
        old.close()


def expect_ng(con):
    """見本の判決が引けるか（元データの版が変わると外れることがあるので、警告だけ出す）"""
    return [(t, cid) for t, cid in EXPECT if cid not in [h["case_id"] for h in search.search({"terms": t, "limit": 200, "view": "brief"}, con)["hits"]]]


def replace_db(tmp, path, log, wait=60):
    """ほかの検索が DB を開いていると入れ替えられないので、1分おきに5回までやり直す"""
    for n in range(6):
        try:
            return os.replace(tmp, path)
        except PermissionError:
            if n == 5:
                raise
            log("DB を使っている処理があるので、%d秒待ってから入れ替えます" % wait)
            time.sleep(wait)


def build(path=None, repo=None, workers=None, log=print, allow_shrink=False, contrib_dir=None, local_dir=None, pack_dir=None):
    """元データから作り直す。検査に通った時だけ今の DB と入れ替える（通らなければ今の DB は変わらない）。

    前の DB より判決や全文が減る時は止める。allow_shrink=True（--allow-shrink）の時だけ入れ替える。
    pack_dir（補充パック）・contrib_dir（投稿分）・local_dir（手元の分）は、指定した時だけ元データの後にこの順で重ねる
    （誤りのある判決は飛ばす。途中で切れた補充パックは、欠けたまま作らないように止める）。
    """
    path = path or store.db_path()
    repo = repo or store.repo_path()
    if not os.path.isdir(repo):
        raise RuntimeError("元データがありません（%s）。次のコマンドで取ってから、もう一度 build してください:\n  %s \"%s\"" % (repo, CLONE, repo))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".building"
    if os.path.exists(tmp):
        os.remove(tmp)
    cases, rev, n_files = read_dataset(repo)
    log("元データ %d ファイル・判決 %d 件（版 %s）" % (n_files, len(cases), rev[:12]))
    con = sqlite3.connect(tmp)
    con.row_factory = sqlite3.Row
    try:
        con.executescript("PRAGMA journal_mode=OFF;PRAGMA synchronous=OFF;PRAGMA cache_size=-1000000;" + store.SCHEMA)
        con.execute("INSERT INTO fts(fts,rank) VALUES('hashsize',268435456)")
        with Pool(workers or max(1, (os.cpu_count() or 4) - 4)) as pool:
            ordered = [cases[k] for k in sorted(cases, key=int)]
            for n, prepared in enumerate(pool.imap(store.prepare, ordered, chunksize=32), 1):
                store.insert(con, prepared)
                if n % 10000 == 0:
                    log("  %d 件" % n)
        added = collections.Counter()
        for source, name, j in itertools.chain(contrib.collect_packs(pack_dir, log), contrib.collect(contrib_dir, local_dir, log)):
            con.execute("SAVEPOINT one")
            try:
                added[contrib.apply(con, j, source, name)] += 1
                con.execute("RELEASE one")
            except Exception as e:  # 1件の食い違いで全体を止めない。その1件だけ戻す
                con.execute("ROLLBACK TO one")
                con.execute("RELEASE one")
                log("【注意】%s を飛ばしました: %s" % (name, e))
        if added:
            log("補充パック・投稿・手元の分を重ねました: 新規 %d 件・足した %d 件・変更なし %d 件" % (added["new"], added["filled"], added["same"]))
        con.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)", [
            ("norm_version", str(norm.NORM_VERSION)), ("schema", str(store.SCHEMA_VERSION)),
            ("dataset", "japanese-law-analysis/data_set (CC0)"), ("dataset_rev", rev), ("dataset_files", str(n_files))])
        cov = store.refresh_coverage(con)
        con.commit()
        log("引用のつながりを作っています")
        try:
            log("引用のつながり %d 本" % cites.refresh(con, tmp, workers=workers))
        except Exception as e:  # 引用の表のせいで判決の入れ替えを止めない（空のまま。cites --rebuild で作り直せる）
            con.rollback()
            log("【注意】引用のつながりを作れませんでした: %s" % e)
        log("索引をまとめています")
        con.execute("INSERT INTO fts(fts) VALUES('optimize')")
        con.commit()
        con.execute("INSERT INTO fts(fts,rank) VALUES('hashsize',1048576)")
        con.commit()
        shrink = compare(path, con) if os.path.exists(path) else []
        bad = []
        if cov["cases"] != len(cases) + added["new"]:
            bad.append("件数が合いません: 元 %d（重ねた新規 %d）/ DB %d" % (len(cases), added["new"], cov["cases"]))
        for t, cid in expect_ng(con):
            log("【注意】見本の判決が出ません: %s %d（元データの版が変わったか確かめる）" % (t, cid))
    finally:
        con.close()
    if shrink and not allow_shrink:
        bad += shrink
    elif shrink:
        log("【注意】前の DB より減っていますが、--allow-shrink が付いているので入れ替えます: " + "・".join(shrink))
    if bad:
        raise RuntimeError("検査に通らないので今の DB のままにしました（作った物＝%s）:\n  " % tmp + "\n  ".join(bad))
    replace_db(tmp, path, log)
    return cov
