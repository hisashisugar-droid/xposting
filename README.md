# ニンゲン広告社 X 自動投稿

RSSの新着回を監視して、未投稿のエピソードだけをXへ自動投稿します。
GitHub Actions に載せると、PCが起動していなくても月曜・水曜の朝に自動投稿できます。

## 投稿フォーマット

```text
{更新回タイトル（話数・追加ハッシュタグを除く）}
{RSS概要を元に審査・修正した本文}
Spotify: {エピソードURL} / Apple: {エピソードURL}

#ニンゲン広告社
```

初稿はRSS概要からルールで抽出し、投稿前にOpenAI APIで内容を審査します。
審査基準は [post_review_prompt.md](post_review_prompt.md) にあります。

## 投稿前の審査

毎回、完成した投稿全体を次の5点で確認します。

- 単独で読んで自然な日本語で、文が途中で切れていないか。
- タイトルの繰り返し以外に、その回ならではの具体的な話があるか。
- 読み手が番組で続きを聴きたくなる論点があるか。
- 元の概要の内容・意見・確信の強さを変えず、未記載の事実や成果を足していないか。
- 本文が紹介する話から、聴取リンクへのつながりが自然か。

一項目でも不十分なら本文を書き直し、別のAPIリクエストで完成稿を再審査します。
修正は最大2回、初稿の審査を含め最大5リクエストです。最終稿が合格した場合だけ
そのままXへ送信します。合格後には文字数調整を行いません。
タイトル・リンク・タグの保持と文字数280相当の制限、文末の完結はコードでも検査します。
根拠として示された抜粋が元の概要に実在するかも確認します。

APIの通信失敗、キー未設定、拒否、不完全な応答、不正な判定、修正後も不合格の場合は
投稿を止めます。未審査の初稿を代わりに投稿する処理はありません。
AIの審査はクリック数・再生数の向上や、誤判定がないことを保証するものではありません。
リンク先の到達・再生確認は、この文章審査には含みません。

`state.json` の `post_review` に原稿・判定理由・合格稿・入力の指紋を保存します。
同じタイトル・概要・初稿・リンク・モデル・審査基準なら、合格稿を再利用します。
保留された同じ原稿は、その後の定期実行でもAPIを再度呼びません。
GitHub Actionsでは審査で失敗した場合も状態を保存します。
保留された回を再審査する場合は、Actionsの `Run workflow` で `force_review` を有効にします。
ローカルでは `FORCE_POST_REVIEW=1` を指定します。投稿済みGUIDの重複防止は引き続き有効です。
手動実行では `preview_only` が初期状態で有効です。最初はこの状態でAPI審査結果を
ログで確認し、実投稿するときだけ無効にします。定期実行では通常どおり投稿します。

OpenAIへ送信するのは公開エピソードのタイトル・概要・投稿案・聴取URLと審査用の指示です。
Python標準ライブラリで [Responses API](https://developers.openai.com/api/docs/quickstart) を呼び、
[Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs) で判定JSONを受け取ります。
リクエストは `store: false` に設定しています。
初期モデルは [gpt-5.4-mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) です。
モデルは `OPENAI_REVIEW_MODEL` で変更できます。

本文生成のローカル検証（ネットワーク通信・実投稿なし）:

```bash
python3 -m unittest discover -s tests -v
```

## ファイル

- `post_new_episode.py`: 監視と投稿の本体
- `openai_post_review.py`: 投稿前審査、書き直し、APIの呼び出し
- `post_review_prompt.md`: 審査と書き直しの基準
- `run_post.sh`: `.env` を読んで本体を起動するランナー
- `.github/workflows/podcast-x-post.yml`: GitHub Actions の定期実行ワークフロー
- `wake_observer.swift`: スリープ復帰時に投稿チェックを走らせる監視
- `com.hacshun.ningenradio.wake-check.plist`: `launchd` 用のLaunchAgent定義
- `state.json`: 投稿済みエピソードを記録する状態ファイル
- `.env.example`: 必要な環境変数の例

## 必要な環境変数

- `X_CONSUMER_KEY`
- `X_CONSUMER_SECRET`
- `X_ACCESS_TOKEN`
- `X_ACCESS_TOKEN_SECRET`
- `XGD_API_KEY` (`x.gd` で短縮URLを作る場合)
- `ENABLE_XGD_SHORTENING=1` (`x.gd` の短縮処理を明示的に有効にする場合)
- `OPENAI_API_KEY`（投稿前審査に必須。チャットやリポジトリに貼らない）
- `OPENAI_REVIEW_MODEL`（任意。初期値は `gpt-5.4-mini`）

XはURLを一律23文字換算するため短縮の文字数メリットはない。ドメインが見えるほうがクリックされやすい。

X APIのユーザーコンテキストで投稿するため、X Appの資格情報が必要です。

## GitHub Actions での運用

このプロジェクトは GitHub Actions でそのまま動かせます。
ワークフローは [podcast-x-post.yml](/Users/hacshun/Documents/Codex/2026-04-18-x-rss-spotify-apple-podcast-url/.github/workflows/podcast-x-post.yml) にあります。

GitHub 側で必要な Repository Secrets:

- `X_CONSUMER_KEY`
- `X_CONSUMER_SECRET`
- `X_ACCESS_TOKEN`
- `X_ACCESS_TOKEN_SECRET`
- `XGD_API_KEY`
- `OPENAI_API_KEY`

`OPENAI_API_KEY` はGitHubのRepository Secretとして登録してください。
キーの値はファイルに記載せず、ローカルでは環境変数から使用します。
モデルを変更する場合はRepository Variableの `OPENAI_REVIEW_MODEL` を設定します。

スケジュール:

- 日本時間の月・水・金曜は、7時台から21時台まで毎時13分と37分に確認します。
- 火・木・土曜の7:43と10:43にも、最新回が未投稿なら投稿します。
- GitHub Actionsの定時実行は遅延・欠落することがあります。すべての確認枠が欠けた場合は、Actionsの `Run workflow` から最新回を確認できます。

GitHub Actions での初回セットアップ:

1. このディレクトリを GitHub リポジトリとして push する
2. GitHub の `Settings` → `Secrets and variables` → `Actions` で上記5つの Secrets を追加する
3. `Actions` タブで `Podcast X Post` を開く
4. `Run workflow` の `preview_only` を有効にして、実投稿せずにAPI審査結果を確認する
5. 審査結果を確認後、`preview_only` を無効にして投稿する（Xへの実投稿が発生する）

`state.json` は投稿済みGUIDを保持するため、Actions 実行後に自動コミットされます。
これによって、同じエピソードの重複投稿を防ぎます。

## 手動テスト

```bash
export DRY_RUN=1
python3 post_new_episode.py
```

このディレクトリで実行します。`OPENAI_API_KEY` の設定が必要です。
直近3回の本文をAPIで審査するため利用料金は発生しますが、Xへは送信せず、
成功・失敗とも `state.json` を保存しません。既存のApple HTMLキャッシュは更新します。

実投稿する場合は `DRY_RUN` を外した上で、上記4つのX環境変数をセットしてください。

`.env` を置く場合は、`.env.example` をコピーして値を入れた上で `./run_post.sh` を実行してください。

## スリープ復帰時チェック

`wake_observer.swift` を `launchd` のLaunchAgentとして常駐させると、Macのスリープ復帰時にも `run_post.sh` を実行します。
実行物は `~/Library/Application Support/NingenRadioXPost` に配置して使う想定です。

配置先:

- `~/Library/LaunchAgents/com.hacshun.ningenradio.wake-check.plist`

読み込み例:

```bash
mkdir -p ~/Library/LaunchAgents
cp /Users/hacshun/Documents/Codex/2026-04-18-x-rss-spotify-apple-podcast-url/com.hacshun.ningenradio.wake-check.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.hacshun.ningenradio.wake-check.plist
```

標準出力と標準エラーは、この作業ディレクトリ内のログファイルに出ます。
