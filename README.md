# ALT Blender Add-ons

ALT Tech の Blender 用アドオン集です。Blender 4.5 LTS・同梱 Python 3.11 を基準に開発しています。MIT License。

## アドオン

| アドオン | バージョン | 操作場所 | 機能 |
|---|---|---|---|
| EZY Quik Expoter | 1.11.1 | 3D View → Sidebar → Quik Exporter | コレクション／アクティブオブジェクトの画像とモデルを出力 |
| EZY Tex Save | 1.3.1 | Image Editor → Sidebar → Quick Save | 表示画像を指定名で保存 |
| EZY Quik Pivot | 1.6.1 | 3D View → Tool Header | 原点を中心・選択位置・底面へ移動 |
| EZY loc0 | 1.4.1 | 3D View → Tool Header | 位置のゼロ化・底面の接地 |

### Quik Expoter

- 子コレクションと入れ子のコレクションインスタンス内の画像も収集します。テクスチャのみ、またはテクスチャ＋モデルを保存できます。
- モデル形式は FBX（初期値）と glTF Separate（`.gltf`・`.bin`・画像）。対象は Mesh・Armature・Empty で、アニメーション出力は無効です。
- 画像の最大辺長は初期値 2048 px。縦横比を保って縮小します。不透明カラーは基本 JPEG・品質90、Non-Color・透過・UDIM などは PNG です。大画像で透明度を判定しきれない場合も PNG を使います。
- UDIM 付きモデルは glTF を選びます。FBX はタイル割り当てが失われるため出力前に停止します。動画・連番・Viewer 画像は対象外です。
- 同名ファイルには連番を付けます。同じ Blender セッションでは、元ファイル・保存先・設定が一致する未編集画像を再利用します。未保存のペイントは新規出力します。
- 一時出力を検証してから公開し、モデル失敗時は `CANCELLED` を返します。先に保存できた画像は残ります。元の画像参照と選択状態は復元します。

### Tex Save

- オブジェクトごとのファイル名を設定できます。形式は JPEG／PNG、Non-Color は自動 PNG。初期値は JPEG・品質90・2048 px です。
- サイズは Original／512／2048／4096。指定辺長に合わせて縦横比を保ち、元画像より大きい指定では拡大します。UDIM はボタンに表示したアクティブタイルを1枚保存します。
- UI からの同名保存は上書きを確認し、保存・検証が完了してから既存ファイルを置き換えます。

### Quik Pivot / loc0

- Pivot はオブジェクトモードで境界ボックス中心、メッシュ編集モードで選択部分へ原点を移します。標準ショートカットは Ctrl＋Alt＋Q。Bottom は各対象のワールド境界ボックスの底面中央を使います。
- 共有メッシュやカーブなどは処理対象のデータを単一ユーザー化します。編集モードへの復帰に失敗すると現在の状態を通知します。Quik Pivot の最低対応指定は Blender 4.2 です。
- loc0 の `xyz0` はローカル位置を `(0, 0, 0)` にします。`btm` は変換を適用し、原点を底面中央へ移してワールド Z＝0 に接地します。親子は親から処理します。
- loc0 は評価後の結果を確認し、失敗した対象の形状・変換を戻して理由を表示します。複数対象では成功数と失敗数を通知します。

## インストールと Go ワーカー

各 `ezy_*.py` を Blender の「ディスクからインストール」で個別に導入できます。
Go は Quik Expoter の画像処理に使う任意の機能で、アドオン設定の Texture Processing → Go (Experimental) で有効化します。初期値は Blender です。

不透明な 8-bit PNG／JPEG の整数比縮小、sRGB／Non-Color に対応します。透過を含む縮小・非整数比・16-bit PNG・EXR・未保存編集・パック済み・生成画像などは Blender が処理します。実行失敗や不正出力時も Blender に切り替えます。
画像は1枚ずつ処理し、入力は最大1億画素、タイムアウトは1回120秒です。検証画像で Blender との最大画素差は PNG が 2／255、JPEG が 14／255 でした。速度・品質の詳細は[計測結果](benchmarks/results/2026-11-28-worker/REPORT.md)を参照してください。

Go 1.24 以降で同梱 ZIP を生成できます。

```sh
python scripts/package_addon.py --go /path/to/go --targets windows-amd64
```

生成先は `dist/windows-amd64/ezy_quik_expoter.zip`。他のターゲットは `linux-amd64`・`linux-arm64`・`darwin-amd64`・`darwin-arm64` です。Worker Executable で実行ファイルを指定すれば、単独 `.py` でも Go を使えます。
Linux x64・Blender 4.5.3 で実行検証済みです。他のターゲットはクロスビルドを確認しています。

## 開発資料

配置と変更時の注意は [AGENTS.md](AGENTS.md)、検証・配布手順は [開発 Skill](.agents/skills/blender-addons/SKILL.md)、ワーカーの JSON 仕様は [workers/texture/README.md](workers/texture/README.md)、大規模出力の計測方法は [benchmarks/README.md](benchmarks/README.md) を参照してください。
生成した ZIP・実行ファイルは Git 管理外の `dist/` に保存します。
