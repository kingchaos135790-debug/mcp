"""Read FL Studio's scanned plugin catalog without launching plugins."""
from pathlib import Path
import os


def list_plugins(data_dir, query="", kind="all", offset=0, limit=25):
    if kind not in {"all", "instrument", "effect"}:
        raise ValueError("Use all, instrument, or effect")
    if offset < 0 or not 1 <= limit <= 50:
        raise ValueError("Invalid pagination")
    root = Path(os.getenv("FL_MCP_PLUGIN_DATABASE", str(
        Path(data_dir) / "Presets" / "Plugin database" / "Installed"))).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"FL plugin database not found: {root}. Run Plugin Manager or configure FL_MCP_PLUGIN_DATABASE.")
    rows = []
    for folder, category in (("Generators", "instrument"), ("Effects", "effect")):
        if kind != "all" and kind != category:
            continue
        for format_dir in (root / folder).iterdir() if (root / folder).is_dir() else ():
            # New is an additional scan-results view, not a distinct plugin format.
            if not format_dir.is_dir() or format_dir.name.casefold() == "new":
                continue
            for candidate in format_dir.glob("*.fst"):
                if query.casefold() not in candidate.stem.casefold():
                    continue
                try:
                    resolved = candidate.resolve(strict=True)
                    if resolved.is_file() and resolved.is_relative_to(root):
                        rows.append({"name": candidate.stem, "kind": category,
                                     "format": format_dir.name, "catalog_entry": str(candidate)})
                except OSError:
                    continue
    rows.sort(key=lambda row: (row["name"].casefold(), row["kind"], row["format"].casefold()))
    page = rows[offset:offset+limit]
    return {"source": str(root), "total": len(rows), "plugins": page,
            "next_offset": offset+len(page) if offset+len(page)<len(rows) else None,
            "note": "Scanned entries, not proof of loadability or activation."}
