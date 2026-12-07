#!/bin/bash
# usage: try.sh tag image [ENV=..]  -> one-line summary
tag=$1; img=$2; shift 2
cd spike/hand_stitch
f=$(ls samples/$img.* | head -1)
env "$@" timeout 900 .venv/bin/python approaches/strokes/gen.py $f --width-mm 120 --out approaches/strokes/out/${img}_$tag > approaches/strokes/out/${img}_$tag.log 2>&1
.venv/bin/python eval_fidelity.py $f approaches/strokes/out/${img}_$tag.emb.svg 120 --png approaches/strokes/out/${img}_${tag}_fidelity.png | python3 -c "
import json,sys;d=json.load(sys.stdin);g=json.load(open('approaches/strokes/out/${img}_$tag'+'_metrics.json'))
print('$tag $img',{k:d[k] for k in ['de_mean','detail_corr','colors','trims','stack_p99','stitches','share_1_5mm']},'unc',g.get('uncovered_travel_mm'),'t',g.get('runtime_s'))"
