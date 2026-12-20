# hanrei-local

A small offline tool that searches Japanese court judgments published on the courts' website and checks whether quoted sentences really appear in the judgment. It builds a local SQLite database from the CC0 dataset japanese-law-analysis/data_set. Python 3.12 standard library only.

手元で判決を検索し、引用した文が判決に本当にあるかを確かめる、小さな CLI です。元データは japanese-law-analysis/data_set（CC0）で、各自が手元で SQLite のデータベースを作ります。Python 3.12 の標準ライブラリだけを使い、外部へは接続しません。

## できること

- 元データから SQLite のデータベースを作る（`build`）
- 語・言い換えの組・参照法条・年月日・裁判所・事件番号で判決を検索する（`search`）
- 1件の要旨と全文を見る（`show`）、全文を区切って読む（`read`）、語が出る所だけ読む（`passages`）
- 引用した文が判決に本当にあるかを確かめる（`verify`）
- 判決が引く判例と、その判決を引く判決をたどる（`cites`）
- 収録の範囲と件数を見る（`stats`）

検索・表示・引用確認は、作った DB を読むだけで動きます。

## 入れ方

1. Python 3.12 と git を入れます。
2. 元データを bare クローンで取ります（一度だけ）。

   ```
   git clone --bare https://github.com/japanese-law-analysis/data_set.git ~/.hanrei-local/data_set.git
   ```

   置き場は既定で `~/.hanrei-local` です。環境変数 `HANREI_LOCAL_HOME` で変えられます。元データが無いと `build` は、このコマンドを案内して止まります（自動では取りに行きません）。
3. DB を作ります（元データの量によって時間がかかります）。

   ```
   python -m hanrei_local build
   ```

   元データの場所が別なら `--repo <パス>` で指定します。DB だけ別の場所に置くなら環境変数 `HANREI_DB` を使います（既定は `<置き場>/hanrei.db`）。
4. 収録の範囲と件数を確かめます。

   ```
   python -m hanrei_local stats
   ```

`pyproject.toml` には `hanrei-local` コマンドの設定も入れてありますが、この版では動作を確かめていません。`python -m hanrei_local` を使ってください。

## 使い方

```
python -m hanrei_local search 材料置場 借地法
python -m hanrei_local search --any 更新料 承諾料 --law 借地法1条
python -m hanrei_local search 最判昭38.9.26
python -m hanrei_local search --group "更新料|更新の対価" --group "借地|土地賃貸借" --near 300 --brief
python -m hanrei_local show <ID> [--body]
python -m hanrei_local passages <ID> <語> [<語> ...]
python -m hanrei_local read <ID> --offset 0 --length 8000
python -m hanrei_local verify <ID> "引用する文"
python -m hanrei_local cites <ID> [--missing]
```

- `search` は既定で、知的財産の判決と刑事の判決を除きます。含めるには `--with-ip`・`--with-criminal` を付けます。除いた件数は結果の `left_out` と注意文に出ます。
- `--json` と `--brief`（AI に渡す短い形）で機械的に読めます。
- `build` は作り直した DB を検査してから今の DB と入れ替えます。検査に通らない時は今の DB のままで止まります。前の DB より判決や全文が減っていたら止まります。意図して減らす時だけ `--allow-shrink` を付けます。
- 検索の結果に 0 件と出ても、それは「判例が無い」という意味ではありません。語を言い換えて引き直してください。

## 元データと出典

- 元データ: japanese-law-analysis/data_set（https://github.com/japanese-law-analysis/data_set）。CC0 で公開されています。
- 判決の原文は裁判所の判例検索サイト（https://www.courts.go.jp/hanrei/）に載っているものです。各判決の詳細ページ（`detail_url`）を引用の前に開いて確かめてください。
- この道具は、上の元データを手元の検索用に並べ替えるだけです。裁判所や data_set の公式ツールではありません。

## 限界

- 収録は裁判所サイトに載った判決の一部です。ほかの判例集だけに載る判決は入っていません。
- 0 件は、判例が無いという意味ではありません。
- 最高裁の判決は多くが要旨だけで、全文が無いものがあります。要旨に基づく答えには、その旨を書いてください。
- `verify` が通っても、引用の前に裁判所の原本を確かめてください。
- 判例の変更・法改正は、この DB では分かりません。
- 法的な助言ではありません。
- 判決文には、当事者の氏名や住所などの個人情報が含まれることがあります。公開や転載の前に扱いを確かめてください。

## テスト

```
python -X utf8 -m unittest -v
```

テストは合成の判決だけを使い、ネットワークに接続しません。`.github/workflows/test.yml` で Windows と Ubuntu で同じテストを回す設定があります。

## ライセンス

MIT（LICENSE）。

---

hanrei-local: a small offline tool to search Japanese court judgments and verify quotations. Built from the CC0 dataset japanese-law-analysis/data_set. It is not an official tool of the courts or of the dataset, and it is not legal advice.
