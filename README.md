# 画面録画（ScreenRecorder）

Windows の特定のウィンドウ、または画面の一部を、PC の再生音つきで MP4 に保存するアプリです。
日本語の書き起こし（テキストと字幕）もできます。

## インストール

[Releases](https://github.com/hidetako/screen-recorder/releases) から
`ScreenRecorder-Setup-x.y.z.exe` をダウンロードして実行します。管理者権限は不要です。

v1.0.1 以降は、アプリ本体・インストーラー・アンインストーラーに電子署名が付きます（v1.0.0 は署名なし）。
署名があっても、公開直後などは Windows の警告が出ることがあります。
その場合はファイルの「プロパティ」→「デジタル署名」で発行元を確認してから進めてください。

## 使い方

1. 録画したい動画や講演会をブラウザなどで開く
2. 「ウィンドウ」の一覧から選ぶ（一部だけなら「範囲を選ぶ」でドラッグ）
3. 「録画開始」を押す。5 秒の準備時間のあいだに動画を全画面にして再生する
4. 停止は **Ctrl+Alt+F9**、または画面の「停止して保存」

* 保存先の初期値は `ビデオ\ScreenRecorder` です。
* 選んでいるウィンドウや範囲は赤い枠で示します。枠は録画に写りません。じゃまなら「赤枠を出す」を外してください。
* 録画中に枠がオレンジ色になったら、音が出ていない、映像が止まっているなどの問題があります。アプリの画面に内容が出ます。
* 録画時間を「自動停止」に入れておくと、席を外しても止まります。録画中は PC がスリープしません。
* アプリや PC が途中で落ちた場合、次回起動時に復旧を案内します。

## 更新

起動したときと24時間ごとに、新しい版がないかを GitHub で確認します。
見つかると画面の下に知らせが出ます。「更新する」を押したときだけ、ハッシュ値と電子署名を確かめてから入れ替えます。
録画中と書き起こし中は入れ替えません。1.0.2 以前からは、手動で入れ替えてください。

## 録画のコツと制限

* 3840×2160 を超える画面は、縦横の比を保って縮めて録画します。
* 音声は PC から出る音をすべて録音します。通知音や他のアプリの音も入ります。
* 録画中にイヤホンの抜き差しなどで音の出力先を変えると、音が録れなくなります。
* 対象のウィンドウを最小化したり、他のウィンドウで完全に隠したりすると、映像が止まることがあります。
* 「範囲」は画面に見えているものをそのまま録画します。
* 著作権保護（DRM）つきの配信は映像が黒くなります。回避する機能はありません。
* 録画してよいかは、配信サービスの規約や主催者の案内に従ってください。

## 書き起こし

「録画後に書き起こす」を選ぶか、「保存済みの動画を書き起こす」で実行します。
動画と同じ場所に `.txt`（時刻つき）と `.srt`（字幕）を保存します。

* 認識は PC 内で行い、音声や文章を外部に送りません。
* 認識モデルは初回だけ Hugging Face からダウンロードします。
* 専門用語や人名は誤ることがあります。使う前に内容を確認してください。

モデル、設定、動作の記録（`app.log`。ウィンドウ名や録画の内容は含みません）は `%LOCALAPPDATA%\ScreenRecorderData` にあり、アンインストール後も残ります。

## 開発

```
python -m venv .venv
.venv\Scripts\python -m pip install --require-hashes -r requirements.lock
.venv\Scripts\python app.py
```

* テスト: `.venv\Scripts\python -m unittest discover tests`
* 実際に録画する確認: `.venv\Scripts\python tests\record_check.py testout`
* 部品の更新: `requirements.txt` を直し、`uv pip compile requirements.txt --generate-hashes --python-platform windows --python-version 3.12 -o requirements.lock`
* 映像と音のずれの実測: `.venv\Scripts\python tests\sync_check.py testout`
* ビルド: `.\build.ps1`（Inno Setup 6 が必要）
* リリース: `app.py` の `__version__` を上げ、`docs/release-notes/vX.Y.Z.md` を書き、同じ番号のタグ `vX.Y.Z` を push すると、署名のうえ自動で作成されます。
* 署名は GitHub Actions の `signing` 環境だけで行います。手元のビルドと Pull Request では署名しません。

## ライセンス

本体は MIT License。配布版には ffmpeg（GPL）などの第三者ソフトウェアを同梱しており、それぞれのライセンスに従います。
一覧とソースコードの入手先は `licenses/THIRD_PARTY_NOTICES.txt` にあります（インストール先の `licenses` にも入ります）。
