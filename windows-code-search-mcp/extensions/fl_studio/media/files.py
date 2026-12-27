"""Validated local media paths and bounded asset discovery."""
from pathlib import Path
import os
from ..locking import current_dispatch

ROOT = Path(os.getenv("FL_MCP_MUSIC_ROOT", r"E:\Software\Music"))
MEDIA_EXT = {".wav", ".flac", ".ogg", ".mp3", ".aif", ".aiff", ".mid", ".midi", ".fst", ".flexpack", ".fxp", ".spf", ".nmsv", ".ufs", ".flp"}
AUDIO_EXT = {".wav", ".flac", ".ogg", ".mp3", ".aif", ".aiff"}


def local_path(path, *, must_exist=False):
    candidate = Path(path).expanduser()
    if not candidate.is_absolute() or str(candidate).startswith(("\\\\", "//")):
        raise ValueError("Use an absolute local file path.")
    # Reject NTFS alternate streams and device names in any path component.
    if any(":" in part or getattr(os.path, "isreserved", lambda _: False)(part)
           for part in candidate.parts[1:]):
        raise ValueError("Use a regular local path without device names or alternate streams.")
    resolved = candidate.resolve(strict=must_exist)
    if not resolved.is_absolute() or str(resolved).startswith(("\\\\", "//")):
        raise ValueError("Resolved path must also be local.")
    return resolved


def existing(path, extensions):
    candidate = local_path(path, must_exist=True)
    if not candidate.is_file() or candidate.suffix.lower() not in extensions:
        raise ValueError("Unsupported file type or missing file.")
    return candidate


def list_assets(query="", kind="all", offset=0, limit=20, root=None):
    root = (Path(root) if root is not None else ROOT).resolve()
    if kind not in ("all", "audio", "midi", "preset", "project"):
        raise ValueError("Unknown asset kind")
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("Invalid pagination")
    subset = {"all": MEDIA_EXT, "audio": AUDIO_EXT, "midi": {".mid", ".midi"},
              "preset": {".fst", ".flexpack", ".fxp", ".spf", ".nmsv", ".ufs"}, "project": {".flp"}}[kind]
    if not root.is_dir():
        raise FileNotFoundError(str(root))
    rows = []
    total = 0
    dispatch = current_dispatch.get()
    for dirname, subdirs, names in os.walk(root, followlinks=False):
        if dispatch and dispatch.cancelled.is_set():
            raise RuntimeError("Asset discovery cancelled")
        subdirs[:] = sorted(d for d in subdirs if not d.startswith(".") and not d.endswith(".extracting")
                          and not d.startswith("MCP analysis") and d not in ("Offline installers", "Windows installers")
                          and not (Path(dirname) / d).is_symlink()
                          and not getattr(Path(dirname) / d, "is_junction", lambda: False)())
        for name in sorted(names):
            item = Path(dirname) / name
            if item.suffix.lower() in subset and query.casefold() in str(item.relative_to(root)).casefold():
                try:
                    resolved = item.resolve(strict=True)
                    if resolved.is_relative_to(root) and resolved.is_file():
                        size = resolved.stat().st_size
                        if offset <= total < offset+limit:
                            rows.append({"name": name, "path": str(item), "bytes": size})
                        total += 1
                except OSError:
                    continue
    return {"root": str(root), "total": total, "assets": rows,
            "next_offset": offset+len(rows) if offset+len(rows)<total else None}
