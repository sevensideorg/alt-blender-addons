# ALT Blender Add-ons

ALT Tech の Blender 用アドオン集です。

## 含まれるアドオン

- `EZY Quik Expoter`  
  コレクションまたはアクティブオブジェクトのテクスチャと FBX・glTF を出力します。元のマテリアルの画像参照は出力後に復元されます。
  同じ Blender セッション内では、元ファイル・保存先・設定が一致する未編集のファイル画像を再利用します。未保存のペイントや設定変更は新しいファイルに出力します。
  透明度の検査用バッファーが 64 MiB を超える画像で透明度が不明な場合と、UDIM 画像は PNG で保存します。

- `EZY Tex Save`  
  Image Editor の画像を名前ベースで保存します。

- `EZY Quik Pivot`  
  Pivot と Bottom を切り替えます。

- `EZY loc0`  
  `xyz0` で位置を `0,0,0` にし、`btm` で Bottom Pivot + Z=0 を行います。

## 対応

- Blender 4.5 LTS（同梱 Python 3.11）。Quik Pivot の最低対応バージョンは Blender 4.2 です。
- MIT License
