# -*- coding: utf-8 -*-
"""検索用の正規化と、2文字ずつの語（bigram）への分解。

ここは①fold.json の対応表 ②漢数字の規則 ③UTF-16 の2単位ごとの16進、だけで書いてある。別の言語へ移す時も、この3つだけを同じ結果になるように移す。
変えたら tests/golden.json の期待値と DB の作り直しが要る（NORM_VERSION を上げる）。
"""
import json
import os
import re
import unicodedata

NORM_VERSION = 1
MAX_TERM = 100  # 1語の上限（正規化後の文字数）。本文の分割の重なりより短くする

with open(os.path.join(os.path.dirname(__file__), "fold.json"), encoding="utf-8") as _f:
    _FOLD = json.load(_f)
FOLD = {}
for _group in _FOLD["pairs"].values():
    for _pair in _group.split():
        FOLD[_pair[0]] = _pair[1]
_TABLE = str.maketrans(FOLD)

# 空白・制御文字・ゼロ幅・外字（私用領域と 〓）は捨てる（PDF の字詰めの空白と、語の途中の改行を消すため）
_DROP = re.compile(r"[\s\x00-\x1f\x7f-\x9f\u00ad\u200b-\u200f\u2028-\u202f\u2060\ufeff\ue000-\uf8ff〓]+")
_KNUM = re.compile(r"[〇一二三四五六七八九十百千]+")
_DIG = {c: i for i, c in enumerate("〇一二三四五六七八九")}
_UNIT = {"十": 10, "百": 100, "千": 1000}
_CLUSTER = re.compile(r".[\u3099\u309a\uff9e\uff9f]*", re.S)


def _knum(m):
    s = m.group()
    if not any(c in _UNIT for c in s):
        return "".join(str(_DIG[c]) for c in s)
    total = cur = 0
    for c in s:
        if c in _UNIT:
            total += (cur or 1) * _UNIT[c]
            cur = 0
        else:
            cur = cur * 10 + _DIG[c]
    return str(total + cur)


def _pre(s):
    return _DROP.sub("", unicodedata.normalize("NFKC", s)).lower().translate(_TABLE)


def normalize(s):
    """検索用の文字列にする。索引側と検索語の側で必ず同じこの関数を通す。"""
    return _KNUM.sub(_knum, _pre(s))


def normalize_with_map(s):
    """(正規化後, 正規化後の各文字が元の何文字目か)。前後の文を切り出すためだけに使う。"""
    chars, idx = [], []
    for m in _CLUSTER.finditer(s):
        for c in _pre(m.group()):
            chars.append(c)
            idx.append(m.start())
    pre = "".join(chars)
    out, oidx, pos = [], [], 0
    for m in _KNUM.finditer(pre):
        out.append(pre[pos:m.start()])
        oidx.extend(idx[pos:m.start()])
        r = _knum(m)
        out.append(r)
        oidx.extend([idx[m.start()]] * len(r))
        pos = m.end()
    out.append(pre[pos:])
    oidx.extend(idx[pos:])
    return "".join(out), oidx


def _hex(n):
    return n.encode("utf-16-be", "surrogatepass").hex()


def index_tokens(n):
    """正規化済みの文字列 → FTS に入れる語の列。最後の1文字も単独で入れ、1文字の検索でも漏らさない。"""
    h = _hex(n)
    return " ".join([h[i:i + 8] for i in range(0, len(h), 4)])


def match_expr(n):
    """正規化済みの検索語 → FTS5 の MATCH 式。2文字以上は連続する語の並び＝部分一致と同じ意味になる。"""
    h = _hex(n)
    if len(h) == 4:
        return h + "*"
    return '"' + " ".join(h[i:i + 8] for i in range(0, len(h) - 4, 4)) + '"'
