"""Fetch the original test subject and the independent website reference.

UHRSD photos and masks are stored in ~450 MB Parquet shards. Only the selected
records and the small public website files are retained on disk.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from collections import defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import urlopen

from dino_weights import check

PAGE = "https://rbischof.github.io/EmbroiderAnything-page/assets/data"
DATA = json.loads(
    Path(__file__).with_name("references.json").read_text(encoding="utf-8")
)


def download(url, target, digest):
    if target.exists():
        check(target, digest)
        return
    print(f"Downloading {url}", flush=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            with urlopen(url, timeout=120) as source:
                shutil.copyfileobj(source, f, length=524288)
            f.close()
            check(temp, digest)
            os.link(temp, target)
        finally:
            temp.unlink(missing_ok=True)


def extract(table, selected, dest):
    import pyarrow.parquet as pq

    rows = pq.ParquetFile(table, memory_map=True, pre_buffer=False)
    if rows.metadata.num_rows != 99:
        raise ValueError("Unexpected UHRSD test shard")
    wanted = {entry["row"]: (name, entry) for name, entry in selected}
    for i, batch in enumerate(rows.iter_batches(batch_size=1, use_threads=False)):
        if i not in wanted:
            continue
        name, desc = wanted.pop(i)
        example = batch.to_pylist()[0]
        for key, filename, digest in [
            ("image", "photo.jpg", "photo_sha256"),
            ("mask", "mask.png", "mask_sha256"),
        ]:
            raw = example[key]["bytes"]
            path = dest / name / filename
            if hashlib.sha256(raw).hexdigest() != desc[digest]:
                raise ValueError(f"UHRSD record mismatch for {name}, {key}")
            if path.exists():
                check(path, desc[digest])
            else:
                with path.open("xb") as f:
                    f.write(raw)
        if not wanted:
            break
    if wanted:
        raise ValueError("Incomplete UHRSD test shard")


def fetch(dest, names, *, only_website=False):
    parts = defaultdict(list)
    for name in dict.fromkeys(names):
        item = DATA["subjects"][name]
        folder = dest / name
        folder.mkdir(parents=True, exist_ok=True)
        for filename, digest in item["website"].items():
            download(f"{PAGE}/{name}/{filename}", folder / filename, digest)
        if only_website:
            continue
        if all((folder / key).exists() for key in ["photo.jpg", "mask.png"]):
            check(folder / "photo.jpg", item["photo_sha256"])
            check(folder / "mask.png", item["mask_sha256"])
        else:
            parts[item["shard"]].append((name, item))
    base = (
        f"https://huggingface.co/datasets/{DATA['dataset']}/resolve/{DATA['revision']}"
    )
    for part, selected in parts.items():
        desc = DATA["shards"][str(part)]
        with TemporaryDirectory(dir=dest) as tmp:
            shard = Path(tmp) / "test.parquet"
            download(f"{base}/{desc['path']}", shard, desc["sha256"])
            extract(shard, selected, dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path)
    parser.add_argument("names", choices=sorted(DATA["subjects"]), nargs="+")
    parser.add_argument(
        "--only-website", action="store_true", help="Skip the UHRSD originals"
    )
    args = parser.parse_args()
    fetch(args.dest, args.names, only_website=args.only_website)
    print("Reference checks passed")
