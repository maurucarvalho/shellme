#!/usr/bin/env python3
"""
Gera miniaturas WebP (600x600) para todas as fotos e videos em img/
e cria os catalogos photos.json e photos.js para a galeria nust.html.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except ImportError:
    pass


ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = ROOT / "img"
THUMBS_DIR = ROOT / "thumbs"
MANIFEST_JSON = ROOT / "photos.json"
MANIFEST_JS = ROOT / "photos.js"

THUMB_SIZE = (600, 600)
THUMB_QUALITY = 80
HEIC_WEBP_QUALITY = 88

IMAGE_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".gif",
    ".avif",
}
CONVERT_TO_WEBP_EXTS = {".heic", ".heif", ".tif", ".tiff", ".bmp"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}


def natural_sort_key(name: str) -> list[tuple[int, Any]]:
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", name)
        if part
    ]


def file_sha1_short(path: Path) -> str:
    h = hashlib.sha1()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def parse_iso_timestamp(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        cleaned = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def extract_image_exif_date(img: Image.Image) -> str | None:
    try:
        exif = img.getexif()
        if not exif:
            return None

        raw_date = None
        exif_ifd = exif.get_ifd(0x8769)
        for tag in (36867, 36868, 306):
            raw_date = exif_ifd.get(tag) or exif.get(tag)
            if raw_date:
                break

        if isinstance(raw_date, bytes):
            raw_date = raw_date.decode("utf-8", errors="ignore")
        if not isinstance(raw_date, str):
            return None

        raw_date = raw_date.strip()
        if not raw_date or raw_date.startswith("0000:00:00"):
            return None

        # Format EXIF "YYYY:MM:DD HH:MM:SS" -> ISO "YYYY-MM-DDTHH:MM:SS"
        match = re.match(r"^(\d{4}):(\d{2}):(\d{2})(?:[ T](\d{2}:\d{2}:\d{2}))?", raw_date)
        if match:
            y, m, d, t = match.groups()
            return f"{y}-{m}-{d}T{t or '00:00:00'}"
    except Exception:
        return None
    return None


def extract_video_creation_date(path: Path) -> str | None:
    if not shutil.which("ffprobe"):
        return None
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        data = json.loads(proc.stdout)
        tags = data.get("format", {}).get("tags", {}) or {}
        creation = tags.get("creation_time")
        if not creation:
            for stream in data.get("streams", []):
                stags = stream.get("tags", {}) or {}
                if stags.get("creation_time"):
                    creation = stags["creation_time"]
                    break
        if creation and not str(creation).startswith("1970-01-01"):
            return str(creation).strip()
    except Exception:
        return None
    return None


def get_git_added_date(path: Path) -> str | None:
    rel = path.relative_to(ROOT).as_posix()
    for args in (
        ["git", "log", "--diff-filter=A", "--follow", "--format=%aI", "-n", "1", "--", rel],
        ["git", "log", "-n", "1", "--format=%aI", "--", rel],
    ):
        try:
            proc = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, check=False)
            out = proc.stdout.strip()
            if proc.returncode == 0 and out:
                return out
        except Exception:
            break
    return None


def get_file_mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


def generate_image_thumb(src: Path, dst: Path) -> bool:
    try:
        with Image.open(src) as img:
            try:
                img.seek(0)
            except EOFError:
                pass
            img = ImageOps.exif_transpose(img)
            has_alpha = img.mode in ("RGBA", "LA") or (
                img.mode == "P" and "transparency" in img.info
            )
            converted = img.convert("RGBA" if has_alpha else "RGB")
            thumb = ImageOps.fit(converted, THUMB_SIZE, method=Image.Resampling.LANCZOS)
            thumb.save(dst, "WEBP", quality=THUMB_QUALITY, method=6)
        return True
    except Exception as exc:
        print(f"[AVISO] Falha ao gerar thumb da imagem {src.name}: {exc}", file=sys.stderr)
        return False


def generate_video_thumb(src: Path, dst: Path) -> bool:
    if not shutil.which("ffmpeg"):
        print(f"[AVISO] ffmpeg nao encontrado; pulando thumb de {src.name}", file=sys.stderr)
        return False

    vf = (
        f"scale={THUMB_SIZE[0]}:{THUMB_SIZE[1]}:force_original_aspect_ratio=increase,"
        f"crop={THUMB_SIZE[0]}:{THUMB_SIZE[1]}"
    )

    for seek in ("0.5", "0"):
        cmd = [
            "ffmpeg",
            "-y",
            "-ss",
            seek,
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            vf,
            "-c:v",
            "libwebp",
            "-quality",
            str(THUMB_QUALITY),
            str(dst),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
            return True

    if dst.exists() and dst.stat().st_size == 0:
        dst.unlink(missing_ok=True)
    print(f"[AVISO] Falha ao gerar thumb do video {src.name}", file=sys.stderr)
    return False


def convert_incompatible_images() -> dict[str, dict[str, str | None]]:
    """Converte formatos pouco suportados em navegadores (.heic/.heif/.tif/.bmp) para .webp."""
    preserved_meta: dict[str, dict[str, str | None]] = {}
    for path in sorted(IMG_DIR.iterdir()):
        if not path.is_file() or path.suffix.lower() not in CONVERT_TO_WEBP_EXTS:
            continue

        target = path.with_suffix(".webp")
        counter = 1
        while target.exists():
            target = path.with_name(f"{path.stem}_{counter}.webp")
            counter += 1

        try:
            added_date = get_git_added_date(path) or get_file_mtime_iso(path)
            with Image.open(path) as img:
                exif_date = extract_image_exif_date(img)
                img = ImageOps.exif_transpose(img)
                has_alpha = img.mode in ("RGBA", "LA") or (
                    img.mode == "P" and "transparency" in img.info
                )
                img = img.convert("RGBA" if has_alpha else "RGB")
                img.save(target, "WEBP", quality=HEIC_WEBP_QUALITY, method=6)
            preserved_meta[target.name] = {"date": exif_date, "added": added_date}
            path.unlink()
            print(f"[CONVERT] Convertido {path.name} -> {target.name}")
        except Exception as exc:
            print(f"[AVISO] Falha ao converter {path.name}: {exc}", file=sys.stderr)
    return preserved_meta


def load_existing_manifest() -> dict[str, dict[str, Any]]:
    if not MANIFEST_JSON.exists():
        return {}
    try:
        data = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {item["name"]: item for item in data if isinstance(item, dict) and "name" in item}
    except Exception:
        pass
    return {}


def main() -> int:
    IMG_DIR.mkdir(parents=True, exist_ok=True)
    THUMBS_DIR.mkdir(parents=True, exist_ok=True)

    previous = load_existing_manifest()
    converted_meta = convert_incompatible_images()

    entries: list[dict[str, Any]] = []
    active_thumbs: set[str] = set()

    for path in sorted(IMG_DIR.iterdir(), key=lambda p: p.name):
        if not path.is_file() or path.name.startswith("."):
            continue

        ext = path.suffix.lower()
        if ext in IMAGE_EXTS:
            media_type = "image"
        elif ext in VIDEO_EXTS:
            media_type = "video"
        else:
            continue

        file_hash = file_sha1_short(path)
        prev = previous.get(path.name)
        thumb_name = f"{path.name}.webp"
        thumb_path = THUMBS_DIR / thumb_name

        thumb_ok = False
        if prev and prev.get("hash") == file_hash and thumb_path.exists() and thumb_path.stat().st_size > 0:
            thumb_ok = True
        else:
            if media_type == "image":
                thumb_ok = generate_image_thumb(path, thumb_path)
            else:
                thumb_ok = generate_video_thumb(path, thumb_path)
            if thumb_ok:
                print(f"[THUMB] Gerada thumbs/{thumb_name}")

        if thumb_ok:
            active_thumbs.add(thumb_name)

        # Preserve or compute dates
        added_date = (
            converted_meta.get(path.name, {}).get("added")
            or (prev.get("added") if prev and prev.get("hash") == file_hash else None)
            or get_git_added_date(path)
            or get_file_mtime_iso(path)
        )

        media_date = converted_meta.get(path.name, {}).get("date")
        if not media_date and prev and prev.get("hash") == file_hash:
            media_date = prev.get("date")
        if not media_date:
            if media_type == "image":
                try:
                    with Image.open(path) as img:
                        media_date = extract_image_exif_date(img)
                except Exception:
                    media_date = None
            else:
                media_date = extract_video_creation_date(path)
        if not media_date:
            media_date = added_date

        entries.append(
            {
                "name": path.name,
                "src": f"img/{path.name}",
                "thumb": f"thumbs/{thumb_name}" if thumb_ok else None,
                "type": media_type,
                "date": media_date,
                "added": added_date,
                "hash": file_hash,
            }
        )

    # Remove orphan thumbnails
    for thumb in THUMBS_DIR.iterdir():
        if not thumb.is_file() or thumb.name == ".gitkeep":
            continue
        if thumb.name not in active_thumbs:
            thumb.unlink()
            print(f"[CLEAN] Removida thumb orfa thumbs/{thumb.name}")

    # Sort: newest uploaded first, then newest photo/video date, then natural name descending
    entries.sort(
        key=lambda e: (
            parse_iso_timestamp(e.get("added")),
            parse_iso_timestamp(e.get("date")),
            natural_sort_key(e["name"]),
        ),
        reverse=True,
    )

    json_text = json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
    MANIFEST_JSON.write_text(json_text, encoding="utf-8")
    MANIFEST_JS.write_text(f"window.GALLERY_PHOTOS = {json_text.strip()};\n", encoding="utf-8")

    print(f"[OK] Catalogo atualizado com {len(entries)} item(ns).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
