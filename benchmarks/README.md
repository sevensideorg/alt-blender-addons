# Quik Exp の出力ベンチマーク

Blender 4.5 LTS の実行ファイルを指定します。Linux の RSS 計測に対応しています。

```sh
python benchmarks/run_export_benchmark.py \
  --blender /path/to/blender \
  --results /tmp/quik-exp-results
```

既定では 1,000・5,000・10,000 オブジェクト、4K・8K・2 タイルの 4K UDIM、
通常画像では FBX・glTF、UDIM では glTF を使い、計 15 条件を各 3 回実行します。各試行は独立した Blender プロセスです。
`--counts 1000 --profiles shared4k --formats FBX --repeats 1` で小さく実行できます。
結果ディレクトリに試行ごとのログ、全計測値の JSON、中央値の CSV を残します。
一時入力・出力ファイルは試行終了時に削除します。
中断後は同じ条件と結果ディレクトリに `--resume` を指定すると、記録済みの試行を再利用します。
モデル出力が失敗した条件も時間とメッセージを記録し、CSV の successes 列に成功回数を示します。
失敗した条件の時間は、モデル出力完了までの時間としては使用できません。

## 計測内容

- 同一メッシュを参照する立方体、共有マテリアル 1 個、共有アルベド 1 枚。
  立方体は 12 三角形です。UDIM は 2 タイルです。
- 入力画像は固定シードの乱数による模様付き RGBA PNG です。
  出力は最長辺 2,048 px に縮小します。
- シーン生成・入力画像生成・出力検証を出力時間から除外します。
- 画像収集、モデル収集、名前決定、画像解析、縮小、画像保存、モデル出力などを
  実際の `run_scene_batch_save` 呼び出し内で計測します。
  `inclusive_s` は子処理を含み、`exclusive_s` は計測済みの子処理を除きます。
  縮小時間には画像読み込みと画像保存が含まれます。包括時間の単純合計はできません。
- 親プロセスが 10 ms 間隔で Blender と Go 子プロセスの RSS の合計を取得します。
  過去データは単独 Blender の RSS で、新しいデータは metadata.rss_scope に blender_and_workers を記録します。
  `export_peak_rss_mib` は出力中のサンプル最大値です。
  `baseline_rss_mib` はシーン準備完了時の RSS、
  `process_hwm_mib` は入力生成・検証を含むプロセス全体の高水位です。
  短いピークはサンプリングで見逃す可能性があります。
- FBX はモデル数と画像の相対参照、glTF はノード数と画像・バッファーの参照を確認します。参照先が出力フォルダー内に存在することも検査します。
  両形式で出力 PNG の枚数と寸法、元シーンの画像参照を確認します。
  glTF 内の画像・テクスチャ件数も JSON に記録します。

## 結果の適用範囲

共有データの探索・多数のオブジェクトの出力と、大きな画像の処理を測る合成シーンです。
固有メッシュが大量にあるモデル、重いモディファイア、スキニング、複雑なマテリアル、
未保存ペイントを持つ実案件の時間・メモリはこの結果から推定できません。
FBX の再インポートによる完全性検証、UDIM を使うマテリアルの見た目の検証は含みません。

## Go 経路と品質比較

```sh
python benchmarks/run_export_benchmark.py --blender /path/to/blender   --results /tmp/go-results --backend GO   --worker dist/bin/linux-amd64/ezy-texture-worker

blender -b --factory-startup --python-exit-code 1   -P benchmarks/compare_worker_quality.py --   --worker dist/bin/linux-amd64/ezy-texture-worker --output /tmp/quality.json
```

計測 JSON の worker_counts で Go が使用された件数と Blender へ戻った件数を確認できます。
ソースと実行ファイルの SHA-256、バックエンド、RSS の範囲も記録します。
再開時にこれらが変わっていた場合は、別の結果ディレクトリで計測します。
