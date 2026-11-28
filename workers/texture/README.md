# Texture worker

PNG／JPEG のファイル画像を処理する独立した Go コマンドです。
Go 1.24 以降と標準ライブラリだけでビルドできます。

```sh
cd workers/texture
go test -race ./...
go build -o ../../dist/bin/linux-amd64/ezy-texture-worker ./cmd/ezy-texture-worker
```

配布 ZIP の作成はリポジトリ直下から実行します。

```sh
python scripts/package_addon.py --go /path/to/go \
  --targets linux-amd64 windows-amd64 darwin-amd64 darwin-arm64 linux-arm64
```

## サポートする処理

- 8-bit RGB／RGBA PNG と標準 JPEG のデコード。
- 不透明画像を整数比で縮小する面積平均。RGBA の float 全画像バッファーを作らず、
  最大 4 並列で出力行を処理します。画像 1 枚ずつ処理し、入力は最大 1 億画素です。
- PNG の可逆保存（高速圧縮）、JPEG の品質指定保存。
- sRGB／Non-Color を指定できます。独自の色空間変換は行いません。

Blender 側は Go を選択した場合だけワーカーを使います。
透過を含む縮小、整数比にならない縮小、16-bit PNG、HDR／EXR、
未保存編集・パック済み・生成画像、対応外の色空間、実行失敗は Blender に戻します。
高精度や埋め込みプロファイルを含む複雑な色管理は Blender 経路で検証してください。
検証用の環境変数 EZY_TEXTURE_WORKER に実行ファイルを指定しても有効化できます。

## プロトコル

標準入力にバージョン 1 の JSON を 1 件渡します。
source／destination は絶対パスで、destination は Python の一時出力領域を指定します。

```json
{
  "version": 1,
  "source": "/absolute/input.png",
  "destination": "/absolute/staging/output.png",
  "max_dimension": 2048,
  "format": "PNG",
  "quality": 90,
  "color_space": "sRGB",
  "source_size": 123456,
  "source_mtime_ns": 1795840000000000000
}
```

成功時は version、width、height、format を標準出力へ返します。
失敗時は非ゼロの終了コードと標準エラーを返します。
ソースのサイズ・更新日時を処理前後に照合し、出力は排他的に作成します。
既存出力は上書きしません。最終的な複数タイルの公開は Python が担当します。
Python はタイムアウト時にプロセスを終了し、途中のタイルを除去して Blender 経路で処理します。
同時に多数のワーカーを起動する方式にはしていません。

## 品質

面積平均の丸め方により Blender と完全一致しない場合があります。
PNG の勾配・チェッカー・ノイズ・データ画像の検証では最大 2／255 の画素差でした。
透過と非整数比のケースは Blender への切り替えを検証しています。
JPEG は別エンコーダーで画素が異なり、ノイズ入力の比較では最大 14／255 の差でした。
Go は設定上で Experimental として選択でき、初期値は Blender です。
品質比較は benchmarks/compare_worker_quality.py で再実行できます。
