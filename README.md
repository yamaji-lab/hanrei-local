# hanrei-local

A small offline tool that searches Japanese court judgments published on the courts' website and checks whether quoted sentences really appear in the judgment. It builds a local SQLite database from the CC0 dataset japanese-law-analysis/data_set. Python 3.12 standard library only.

手元で判決を検索し、引用した文が判決に本当にあるかを確かめる、小さな CLI です。元データは japanese-law-analysis/data_set（CC0）で、各自が手元で SQLite のデータベースを作ります。Python 3.12 の標準ライブラリだけを使い、外部へは接続しません。

## できること

- 元データから SQLite のデータベースを作る（`build`）
- 語・言い換えの組・参照法条・年月日・裁判所・事件番号で判決を検索する（`search`）
- 1件の要旨と全文を見る（`show`）、全文を区切って読む（`read`）、語が出る所だけ読む（`passages`）
- 引用した文が判決に本当にあるかを確かめる（`verify`）
- 判決が引く判例と、その判決を引く判決をたどる（`cites`）。引かれているのに手元に無い判決の一覧（`cites --wanted`）
- 収録の範囲と件数を見る（`stats`）
- 判決を1件追加する（`add`）。投稿分の検査（`contrib check`）
- AI から読み取り専用で使う MCP サーバー（`mcp`。任意。下の「MCP」を見てください）

検索・表示・引用確認は、作った DB を読むだけで動きます。

## 入れ方

1. Python 3.12 と git を入れます。
2. 元データを bare クローンで取ります（一度だけ）。

   ```
   git clone --bare https://github.com/japanese-law-analysis/data_set.git ~/.hanrei-local/data_set.git
   ```

   置き場は既定で `~/.hanrei-local` です。環境変数 `HANREI_LOCAL_HOME` で変えられます。元データが無いと `build` は、このコマンドを案内して止まります（自動では取りに行きません）。
3. 補充パックがあれば置きます（任意）。元データに無い新しい判決と、全文の無い判決の本文をまとめた `*.jsonl.gz` です。`~/.hanrei-local/packs/` に置くと、次の `build` で重なります。下の「補充パック」を見てください。
4. DB を作ります（元データの量によって時間がかかります）。

   ```
   python -m hanrei_local build
   ```

   元データの場所が別なら `--repo <パス>` で指定します。DB だけ別の場所に置くなら環境変数 `HANREI_DB` を使います（既定は `<置き場>/hanrei.db`）。
5. 収録の範囲と件数を確かめます。

   ```
   python -m hanrei_local stats
   ```

`pyproject.toml` には `hanrei-local` コマンドの設定も入れてあります（後述の「確認状況」を見てください）。`python -m hanrei_local` でも同じです。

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
python -m hanrei_local cites --wanted --limit 10
python -m hanrei_local contrib check contrib/cases
python -m hanrei_local add 判決.json
python -m hanrei_local mcp
```

- `search` は既定で、知的財産の判決と刑事の判決を除きます。含めるには `--with-ip`・`--with-criminal` を付けます。除いた件数は結果の `left_out` と注意文に出ます。
- `--json` と `--brief`（AI に渡す短い形）で機械的に読めます。
- 補充パック・投稿・手元の分を含む判決は、結果に「補充パック・投稿・手元の分を含む。裁判所の原本と照合すること」と出ます。
- `build` は作り直した DB を検査してから今の DB と入れ替えます。検査に通らない時は今の DB のままで止まります。前の DB より判決や全文が減っていたら止まります。意図して減らす時だけ `--allow-shrink` を付けます。
- 検索の結果に 0 件と出ても、それは「判例が無い」という意味ではありません。語を言い換えて引き直してください。

## 補充パック

元データの更新が止まった後の判決などを、まとめて足すためのファイルです。1行が1判決の JSON（形は `contrib/README.md` と同じ）で、gzip で圧縮してあります。配布する時は [Releases](https://github.com/yamaji-lab/hanrei-local/releases) に置き、SHA-256 を添えます（自動では取りに行きません）。

```
python -m hanrei_local contrib check パック.jsonl.gz   # 壊れていないか・項目が正しいか
python -m hanrei_local build                            # ~/.hanrei-local/packs/ の分を重ねて作り直す
```

- 判決の本文は裁判所サイトの PDF から機械で取り出した物です。PDF の頁番号や行番号が本文に混じることがあります。引用する時は、`source_url` の原本と照合してください。
- 裁判所サイトが公開時に当事者の氏名を記号に置き換えていますが、まれに実名が残っています。機械と人の点検で見つけた判決は入れていません。それでも残っている物を見つけたら、公開の Issue ではなく `SECURITY.md` の方法で知らせてください。その判決を外したパックに差し替えます。
- 差し替えたパックで判決が減る時は、`build --allow-shrink` で作り直します。
- 途中で切れたパックがあると、`build` は止まり、今の DB のままにします。

## 投稿と手元の分

元データに無い判決や、全文の無い判決に本文を足すための仕組みです。

- **投稿分**: リポジトリの `contrib/cases/<case_id>.json`。受け付けの決まりは `contrib/README.md`、流れは `CONTRIBUTING.md`。裁判所サイトに載っている判決だけを受け付け、保守者が原本と照合してから入ります。
- **手元の分**: `add` で入れた判決。`<置き場>/local/<case_id>.json` に保存され、次の `build` でも残ります。リポジトリには入りません。URL は無くてもかまいません（その時は裁判所の ID と重ならない番号が振られ、保存ファイルにも書き戻されます）。

`build` は元データ → 補充パック → 投稿分 → 手元の分の順に重ねます。

- 元データにある判決の欄は、空の欄だけ埋めます。元データの読める全文は上書きしません。
- 読める本文が無い判決に、投稿・手元の本文を入れます。読める本文が既にある時は、先に入った物を残します。
- 誤りのある判決は、その1件だけを飛ばして理由を出します（build は止まりません）。補充パックのファイルそのものが壊れている時だけ、build を止めます。
- どの欄をどこから入れたかは、`record_source`（dataset・pack・contrib・local）・`text_source`・`fills` に残ります。`show` や検索の結果にも出ます。

`add` は、入れた結果が次の `build` の結果と同じになるように作ってあります（試験で確かめています）。ただし、同じ判決に食い違う投稿が二つあって、空欄の埋め方が違う時は、`build` はファイル名の順で、`add` は入れた順で決まります。その時は保守者が一方を外してください。

判例DB の表の形を変えたため、前の版で作った DB は `build` で作り直す必要があります（`connect` が案内します）。

## MCP

`mcp` パッケージを入れると、AI から読み取り専用の道具として使えます。

```
# このリポジトリを clone した場所で（PyPI にはまだ出していません）
pip install ".[mcp]"
python -m hanrei_local mcp
```

stdio で起動します。道具は5つで、どれも読むだけです（`readOnlyHint` を付けています）。DB を作る・足す道具はありません。

- `search_judgments`: 語・言い換えの組・near・参照法条・期間・裁判所の段で検索します（既定 10 件、最大 50 件）。
- `read_passages`: 全文のうち、語がまとまって出る所だけを返します（既定の幅と件数は小さめです）。
- `verify_quote`: 引用する文が判決にあるかを確かめます。
- `get_citations`: その判決が引く判例と、その判決を引く判決（一覧は既定 20 件まで。総数は別に出ます）。
- `get_coverage`: 収録の範囲と件数。

エラー（DB が無い、入力が違う等）は、次に何をすればよいかの文で返します。

**外への接続について**: この道具自体は外へ接続しません。ただし、AI（Claude・Codex など）から使うと、質問と検索結果はその AI の提供元に渡ります。個人の相談内容を検索語に入れないでください。

設定例（Claude Code は `claude mcp add` で登録し、`claude mcp get` で接続済みと出ることを確かめました。Codex CLI は、同じ内容を起動時の `-c` で渡して、検索・本文の抜き出し・引用の照合が動くことを確かめました。Claude Desktop は**未確認**です。書式は各製品の公式の説明で確かめてから使ってください）:

```
# Claude Code（置き場を変えた時は、名前の後に -e HANREI_LOCAL_HOME=<置き場> を足す）
claude mcp add hanrei-local -- python -m hanrei_local mcp
```

```json
// Claude Desktop の設定ファイルの mcpServers（未確認）
{ "mcpServers": { "hanrei-local": { "command": "python", "args": ["-m", "hanrei_local", "mcp"] } } }
```

```toml
# Codex CLI の config.toml
[mcp_servers.hanrei-local]
command = "python"
args = ["-m", "hanrei_local", "mcp"]
```

AI への頼み方の例と、実際の動き（補充パックを重ねた DB・Codex CLI で確かめた物）:

```
2024年6月以降の建物収去土地明渡の判決を探し、1件選んで要点を2行で。
本文から一文を取り、verify_quote で確かめた結果も書いて。
```

AI は `search_judgments` → `read_passages` → `verify_quote` の順に呼びました。東京地裁 令和6年11月21日（令和5(ワ)28824）を選び、本文の一文が判決にあること（`found: true`）を確かめたうえで、補充パックの判決なので裁判所の原本と照合するよう書き添えました。

SDK のクライアントで stdio 起動して道具の一覧と呼び出しを確かめる試験は `tests/test_mcp.py` にあります（`mcp` が入っている時だけ動きます）。

## 確認状況

- 試験: `python -X utf8 -m unittest -v`（合成の判決だけを使う。mcp が無い環境では MCP の試験は skip）。
- MCP: SDK（mcp 2.4.0）のクライアントで stdio 起動し、道具の一覧・読み取り指定・5つの呼び出し・DB が無い時の案内を確かめた。mcp の 2.2.0 では試していない。
- 実データ（元データの版 a3fd1764352e の DB）で、5つの道具・`stats`・`cites --wanted` を実際に呼んだ。
- 補充パックを重ねた DB で、Claude Code（2.1.332）からの接続と、Codex CLI（0.172.0）からの検索・抜き出し・引用の照合を確かめた（2026-12-22）。
- `pip install ".[mcp]"` で入れて `hanrei-local` コマンドが動くことを、リポジトリの外の作業フォルダで確かめた。mcp を入れない環境で `mcp` を呼ぶと、入れ方を案内して終了コード1になることも確かめた。
- Codex CLI（0.167.0-alpha.4.1）から接続し、`search_judgments` と `verify_quote` が呼ばれて答えが返ることを確かめた（設定は `-c` で渡した。config.toml に書く形は試していない）。
- 未確認: Claude Code・Claude Desktop での接続（上の設定例）、PyPI からの入手、Python 3.12 以外。

## 元データと出典

- 元データ: japanese-law-analysis/data_set（https://github.com/japanese-law-analysis/data_set）。CC0 で公開されています。
- 判決の原文は裁判所の判例検索サイト（https://www.courts.go.jp/hanrei/）に載っているものです。各判決の詳細ページ（`detail_url`）を引用の前に開いて確かめてください。
- この道具は、上の元データを手元の検索用に並べ替えるだけです。裁判所や data_set の公式ツールではありません。

## 限界

- 収録は裁判所サイトに載った判決の一部です。ほかの判例集だけに載る判決は入っていません。
- 0 件は、判例が無いという意味ではありません。
- 最高裁の判決は多くが要旨だけで、全文が無いものがあります。要旨に基づく答えには、その旨を書いてください。
- `verify` の `found: true` は、判決文の本文にあった時だけです。裁判要旨・判示事項にだけある文は `in_summary` に出ます。判決文の引用として使わないでください。
- `verify` が通っても、引用の前に裁判所の原本を確かめてください。
- 判例の変更・法改正は、この DB では分かりません。
- 法的な助言ではありません。
- 判決文には、当事者の氏名や住所などの個人情報が含まれることがあります。公開や転載の前に扱いを確かめてください。
- 投稿分・手元の分は、裁判所の原本と照合していない物を含みます。照合したと言えるのは、原本を開いて確かめた物だけです。

## テスト

```
python -X utf8 -m unittest -v
```

テストは合成の判決だけを使い、ネットワークに接続しません。`.github/workflows/test.yml` で Windows と Ubuntu で同じテストを回し、mcp を入れた環境で MCP の試験を、`contrib/cases` の検査を回す設定もあります。

## ライセンス

MIT（LICENSE）。

---

hanrei-local: a small offline tool to search Japanese court judgments and verify quotations. Built from the CC0 dataset japanese-law-analysis/data_set. It is not an official tool of the courts or of the dataset, and it is not legal advice.
