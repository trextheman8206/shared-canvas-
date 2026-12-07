"""Turns downloaded dataset files into the app's own kind: one JSON row per line.

Reads .parquet (Hugging Face's whole-dataset files, and many Kaggle ones), .csv, .tsv, .jsonl, .json, .txt and .zip
holding any of those. Pictures and sound stored inside the rows are written out as files next to the dataset, and the
row keeps their path, as with every other dataset here. Nothing in a dataset is ever run: these are only read as data.

Plain files need only Python. Parquet needs pyarrow, so for those it's run with the training Python.
Prints one JSON line per update: {"rows": n} while going, {"done": n} at the end.
"""
import argparse
import csv
import io
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

READABLE = (".parquet", ".csv", ".tsv", ".jsonl", ".json", ".txt", ".zip")
MAX_ZIP_MEMBER = 20 * 1024 ** 3
MAGIC = ((b"\x89PNG", ".png"), (b"\xff\xd8", ".jpg"), (b"GIF8", ".gif"), (b"RIFF", ".wav"), (b"fLaC", ".flac"), (b"OggS", ".ogg"),
         (b"ID3", ".mp3"), (b"\xff\xfb", ".mp3"), (b"\x1aE\xdf\xa3", ".webm"))


def say(**fields):
    print(json.dumps(fields), flush=True)


class Writer:
    def __init__(self, out: Path, files: Path, append: bool) -> None:
        self.out = out.open("a" if append else "w", encoding="utf-8")
        self.files = files
        self.count = 0

    def _keep(self, key: str, value: dict) -> dict:
        """A picture or sound inside a row ({"bytes": ..., "path": ...}), written out so training can open it."""
        data = value.get("bytes")
        if not isinstance(data, (bytes, bytearray)) or not data:
            return {}
        suffix = Path(str(value.get("path") or "")).suffix.lower()
        if not suffix or len(suffix) > 6:
            suffix = next((s for head, s in MAGIC if data.startswith(head)), ".bin")
        self.files.mkdir(parents=True, exist_ok=True)
        target = self.files / f"{self.count:07d}_{''.join(c if c.isalnum() else '_' for c in key)[:30]}{suffix}"
        target.write_bytes(data)
        return {"path": str(target)}

    def _clean(self, key: str, value):
        if isinstance(value, (bytes, bytearray)):
            return None
        if isinstance(value, dict):
            if "bytes" in value:
                return self._keep(key, value) or None
            return {k: v for k, v in ((k, self._clean(k, v)) for k, v in value.items()) if v is not None}
        if isinstance(value, list):
            if value and isinstance(value[0], dict) and "bytes" in value[0]:
                return self._keep(key, value[0]) or None
            return [v for v in (self._clean(key, v) for v in value) if v is not None]
        if isinstance(value, (str, int, float, bool)) or value is None:
            return value
        return str(value)  # dates, decimals and the like, as words

    def row(self, row) -> None:
        if not isinstance(row, dict):
            row = {"text": row if isinstance(row, str) else json.dumps(row, ensure_ascii=False, default=str)}
        kept = {str(k): v for k, v in ((k, self._clean(str(k), v)) for k, v in row.items()) if v is not None}
        if not kept:
            return
        self.out.write(json.dumps(kept, ensure_ascii=False) + "\n")
        self.count += 1
        if self.count % 20000 == 0:
            say(rows=self.count)

    def close(self) -> None:
        self.out.close()


def read_parquet(path: Path, w: Writer) -> None:
    import pyarrow.parquet as pq
    table = pq.ParquetFile(str(path))
    for batch in table.iter_batches(batch_size=2000):
        for row in batch.to_pylist():
            w.row(row)


def read_csv(path: Path, w: Writer, delimiter: str = ",") -> None:
    csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as f:
        for row in csv.DictReader(f, delimiter=delimiter):
            w.row({k: v for k, v in row.items() if k is not None})


def read_jsonl(path: Path, w: Writer) -> None:
    with path.open(encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                w.row(json.loads(line))
            except ValueError:
                continue


def read_json(path: Path, w: Writer) -> None:
    try:
        data = json.loads(path.read_text("utf-8-sig", errors="replace"))
    except ValueError:
        read_jsonl(path, w)  # often it's really JSON lines with the wrong name
        return
    if isinstance(data, dict):  # {"data": [...]} and the like: the biggest list in it
        lists = [v for v in data.values() if isinstance(v, list)]
        data = max(lists, key=len) if lists else [data]
    for row in data if isinstance(data, list) else [data]:
        w.row(row)


def read_txt(path: Path, w: Writer) -> None:
    """Plain writing: each paragraph (lines up to a blank one) is a row."""
    para: list[str] = []
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.strip():
                para.append(line.rstrip("\n"))
            elif para:
                w.row({"text": "\n".join(para)})
                para = []
    if para:
        w.row({"text": "\n".join(para)})


def read_zip(path: Path, w: Writer) -> None:
    """Only data files are taken out, each to a temporary folder under a safe name: never a path from the zip."""
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory() as tmp:
        for n, info in enumerate(z.infolist()):
            name = PurePosixPath(info.filename.replace("\\", "/"))
            if info.is_dir() or name.suffix.lower() not in READABLE or name.suffix.lower() == ".zip" or info.file_size > MAX_ZIP_MEMBER:
                continue
            if any(p.startswith("__MACOSX") or p.startswith(".") for p in name.parts):
                continue
            target = Path(tmp) / f"{n:05d}{name.suffix.lower()}"
            with z.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            read_any(target, w)
            target.unlink(missing_ok=True)


def read_any(path: Path, w: Writer) -> None:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        read_parquet(path, w)
    elif suffix == ".csv":
        read_csv(path, w)
    elif suffix == ".tsv":
        read_csv(path, w, "\t")
    elif suffix == ".jsonl":
        read_jsonl(path, w)
    elif suffix == ".json":
        read_json(path, w)
    elif suffix == ".txt":
        read_txt(path, w)
    elif suffix == ".zip":
        read_zip(path, w)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--out", required=True)
    p.add_argument("--files", required=True)
    p.add_argument("--append", action="store_true")
    p.add_argument("inputs", nargs="+")
    a = p.parse_args()
    w = Writer(Path(a.out), Path(a.files), a.append)
    try:
        for source in a.inputs:
            read_any(Path(source), w)
    finally:
        w.close()
    say(done=w.count)


if __name__ == "__main__":
    main()
