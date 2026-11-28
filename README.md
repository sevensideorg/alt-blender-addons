# ALT Blender Add-ons

ALT Tech の Blender 用アドオン集です。

## 含まれるアドオン

- `EZY Quik Expoter`  
  コレクションまたはアクティブオブジェクトのテクスチャと FBX・glTF を出力します。元のマテリアルの画像参照は出力後に復元されます。画像とモデルを一時ファイルで検証し、glTF は参照先を配置してから本体を公開します。
  コレクションインスタンス内のテクスチャも出力対象です。UDIM 付きモデルには glTF を指定してください。Blender 4.5 の FBX でタイル割り当てが失われるため、UDIM 付き FBX はファイルを書き出す前に停止します。
  同じ Blender セッション内では、元ファイル・保存先・設定が一致する未編集のファイル画像を再利用します。未保存のペイントや設定変更は新しいファイルに出力します。
  透明度の検査用バッファーが 64 MiB を超える画像で透明度が不明な場合と、UDIM 画像は PNG で保存します。

- `EZY Tex Save`  
  Image Editor の画像を名前ベースで保存します。UDIM ではボタンに表示したアクティブタイルを1枚保存します。上書き時は新しい画像の書き込みと検証が終わってから既存ファイルを置き換えます。

- `EZY Quik Pivot`  
  選択したオブジェクトの原点を中心または底面に移動します。複数オブジェクトがメッシュやカーブなどのジオメトリを共有している場合、処理対象のデータを単一ユーザー化します。

- `EZY loc0`  
  `xyz0` で位置を `0,0,0` にし、`btm` で Bottom Pivot + Z=0 を行います。ドライバーなどで指定位置に移動できない場合は対象名と理由を表示し、その対象の変更を戻します。

## 対応

- Blender 4.5 LTS（同梱 Python 3.11）。Quik Pivot の最低対応バージョンは Blender 4.2 です。
- MIT License

## 配置とインストール

既存の ezy_*.py は各アドオンを単独インストールできる配置です。
Go のソースは workers/texture/、配布物の生成スクリプトは scripts/、
テストは tests/、計測は benchmarks/、計画は docs/ にあります。
生成した実行ファイルと ZIP は Git 管理外の dist/ に保存します。

Quik Exp の Go ワーカーを同梱した ZIP は次のコマンドで生成します。

```sh
python scripts/package_addon.py --go /path/to/go --targets windows-amd64
```

dist/windows-amd64/ezy_quik_expoter.zip を Blender の「ディスクからインストール」で読み込みます。
ZIP 内は ezy_quik_expoter.py と _ezy_quik_expoter/bin/windows-amd64/ の実行ファイル、
ライセンスだけで、Go の開発ソース・テスト・計測データは含めません。
Linux・macOS は対応する --targets を指定してください。

アドオン設定の Texture Processing で Go (Experimental) を選ぶと有効になります。
通常は同梱実行ファイルを使い、Worker Executable は任意の上書き指定です。
単独 .py でも実行ファイルのパスを指定できます。
対応するのは不透明な 8-bit PNG／JPEG の整数比縮小です。
未保存の画素・パック済み・透過を含む縮小などは Blender が処理します。
PNG の検証画像では Blender との最大画素差が 2／255 あり、初期設定は Blender です。
