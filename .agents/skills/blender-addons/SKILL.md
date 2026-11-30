---
name: blender-addons
description: ALT Blender Add-ons の変更を検証し、Quik Expoter の Go 同梱 ZIP を作成する。アドオンの修正、出力検証、配布物の更新に使う。
---

# Blender Add-ons の検証と配布

仕様と配置はルートの [README.md](../../../README.md) と [AGENTS.md](../../../AGENTS.md) を参照する。以下はリポジトリ直下で実行する Bash の例。`BLENDER` と `GO` は環境にある実行ファイルへ置き換える。

## 変更を検証する

Blender 4.5 LTS の同梱 Python で実行する。終了コードを伝播するため `--python-exit-code 1` を付ける。

```sh
BLENDER=/path/to/blender
GO=/path/to/go
"$BLENDER" -b --factory-startup --python-exit-code 1 -P tests/blender_regressions.py
```

変更内容に応じて次を実行する。

| テスト | 対象 |
|---|---|
| `tests/blender_regressions.py` | 接地、共有メッシュ、画像再利用、入れ子インスタンス、モデル失敗時の復元 |
| `tests/blender_udim_regressions.py` | UDIM の画素・UV、Tex Save の選択タイル、packed／dirty、公開失敗時の除去 |
| `tests/blender_failure_regressions.py` | 短い書き込み、壊れた入力、接地の復元、共有カーブ、モード復帰失敗 |
| `tests/blender_worker_regressions.py` | 遅延画像解析、透過、Go のタイムアウト・不正出力と Blender への切り替え |

各テストを同じ Blender コマンドの `-P` に指定する。短い書き込みの実験は POSIX 環境で実行される。ワーカーテストはビルド済み実行ファイルを指定する。

```sh
(cd workers/texture && "$GO" test -race ./... && "$GO" vet ./...)
python scripts/package_addon.py --go "$GO" --targets linux-amd64
EZY_TEXTURE_WORKER="$PWD/dist/bin/linux-amd64/ezy-texture-worker" \
  "$BLENDER" -b --factory-startup --python-exit-code 1 -P tests/blender_worker_regressions.py
```

テストの成功に加え、変更した失敗経路の戻り値・通知・ファイル・シーンの状態を照合する。出力仕様を変更した場合は、UDIM の各タイルの画素・UV、glTF 出力フォルダー移動後の参照、FBX の画像参照を確認する。

## 配布物を検証する

必要なターゲットを `scripts/package_addon.py --targets` に指定する。対応一覧と生成先は README を参照する。ZIP 内の Python が現行ソースと一致し、実行ファイルと両ライセンスを含むことを確認する。

Linux x64 で旧 `.py` から ZIP への更新を検証する例。各試行に専用ユーザーディレクトリを使う。

```sh
addon_test_dir=$(mktemp -d)
mkdir -p "$addon_test_dir/scripts" "$addon_test_dir/config"
BLENDER_USER_SCRIPTS="$addon_test_dir/scripts" \
BLENDER_USER_CONFIG="$addon_test_dir/config" \
  "$BLENDER" -b --factory-startup --python-exit-code 1 \
  -P tests/blender_package_regressions.py -- --legacy-first
```

`EZY_TEXTURE_WORKER` を設定している場合は、このインストールテストの前に解除する。同梱バイナリの実行を確認するため。クロスビルドと対象 OS での実行結果は区別して記録する。

大規模出力やメモリに関わる変更は [benchmarks/README.md](../../../benchmarks/README.md) の方法で計測する。結果には Blender・ソース・バックエンド・入力条件を付け、実案件への適用範囲を示す。
