#!/usr/bin/env python3
"""Index local photos without moving or modifying source files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps

try:
    import pillow_heif
except ImportError:
    pass
else:
    pillow_heif.register_heif_opener()

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".heic", ".heif",
              ".bmp", ".avif", ".gif", ".mov", ".mp4", ".m4v"}
VIDEO = {".mov", ".mp4", ".m4v"}
SKIP_DIRS = {".git", ".agents", ".deps", "node_modules", "__pycache__", "builds"}


def media_info(path):
    if path.suffix.lower() in VIDEO:
        return {"media": "video", "status": "needs-frame-selection"}
    try:
        with Image.open(path) as image:
            exif = image.getexif()
            date = exif.get_ifd(34665).get(36867)
            w, h = ImageOps.exif_transpose(image).size
            return {"media": "image", "status": "ok", "pixels": [w, h],
                    "orientation": "square" if w == h else "landscape" if w > h else "portrait",
                    "exif_datetime_original": date if isinstance(date, str) else None}
    except (OSError, ValueError, SyntaxError) as error:
        return {"media": "image", "status": "needs-decode", "error": str(error)}


def scan(root, output, exclusions):
    previous = json.loads(output.read_text(encoding="utf-8")) if output.exists() else {}
    if previous and Path(previous["root"]).resolve() != root:
        raise ValueError("Existing inventory belongs to another root. Choose a new output file.")
    old_ids = {**previous.get("retired", {}),
               **{row["sha256"]: row["id"] for row in previous.get("photos", [])}}
    next_id = max((int(v[1:]) for v in old_ids.values()), default=0) + 1
    assets = {}
    for directory, folders, filenames in os.walk(root, followlinks=False):
        current = Path(directory)
        folders[:] = sorted(
            folder for folder in folders
            if folder not in SKIP_DIRS and not (current / folder).is_symlink()
            and (current / folder).resolve() == current / folder
            and (current / folder).relative_to(root).as_posix() not in exclusions
        )
        for filename in sorted(filenames):
            path = current / filename
            relative = path.relative_to(root).as_posix()
            if path.is_symlink() or path.suffix.lower() not in EXTENSIONS or relative in exclusions:
                continue
            with path.open("rb") as photo:
                digest = hashlib.file_digest(photo, "sha256").hexdigest() if hasattr(
                    hashlib, "file_digest") else stream_digest(photo)
            if digest in assets:
                assets[digest]["duplicates"].append(relative)
                continue
            photo_id = old_ids.get(digest)
            if photo_id is None:
                photo_id = f"A{next_id:04d}"
                next_id += 1
            assets[digest] = {"id": photo_id, "path": relative, "sha256": digest,
                              "duplicates": [], **media_info(path)}
    data = {"root": str(root), "photos": sorted(assets.values(), key=lambda row: int(row["id"][1:])),
            "retired": {digest: photo_id for digest, photo_id in old_ids.items() if digest not in assets}}
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, mode="w", encoding="utf-8", delete=False) as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    Path(handle.name).replace(output)
    return data


def stream_digest(photo):
    digest = hashlib.sha256()
    for chunk in iter(lambda: photo.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--exclude", action="append", default=[], help="Path relative to root. Repeat as needed.")
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_dir():
        parser.error("The photo root must be a directory.")
    data = scan(root, args.output.resolve(), {Path(path).as_posix() for path in args.exclude})
    print(f"Indexed {len(data['photos'])} unique files.")


if __name__ == "__main__":
    main()
