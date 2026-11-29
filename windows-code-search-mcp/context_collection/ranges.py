from __future__ import annotations

import hashlib
from pathlib import Path


def _relative(value: str) -> str:
    path = Path(value)
    if not value or path.is_absolute() or path.drive or ".." in path.parts or not path.parts:
        raise ValueError("not a repository-relative file path")
    return str(path)


def build_source_blocks(root: Path, ranges: list[dict], snapshots: list[dict]) -> tuple[list[dict], list[str], list[dict]]:
    """Verify immutable UTF-8 snapshots and merge ranges without rereading stale files."""
    warnings: list[str] = []
    files: dict[str, dict] = {}
    for item in snapshots:
        try:
            rel = _relative(item["filePath"])
            digest = hashlib.sha256(item["content"].encode("utf-8")).hexdigest()
            if digest != item["fileSha256"]:
                raise ValueError("snapshot digest mismatch")
            if rel in files and files[rel]["fileSha256"] != digest:
                raise ValueError("conflicting snapshots")
            files[rel] = {**item, "filePath": rel}
        except (ValueError, KeyError, TypeError, UnicodeError) as exc:
            warnings.append(f"Invalid source snapshot {item.get('filePath')}: {exc}")
    groups: dict[str, list[dict]] = {}
    for item in ranges:
        try:
            rel = _relative(item["filePath"])
            if rel not in files or item["fileSha256"] != files[rel]["fileSha256"]:
                raise ValueError("missing or mismatched source snapshot")
            groups.setdefault(rel, []).append(item)
        except (ValueError, KeyError, TypeError) as exc:
            warnings.append(f"Invalid source candidate {item.get('filePath')}: {exc}")
    blocks = []
    for rel, items in groups.items():
        file = files[rel]
        text = file["content"]
        lines = text.splitlines()
        # The existing edit tools use splitlines(); unusual separators can disagree with
        # parser positions. Preserve the full file and make the uncertainty explicit.
        unusual = any(ch in text for ch in "\v\f\x1c\x1d\x1e\x85\u2028\u2029")
        if unusual:
            warnings.append(f"Nonstandard line separators in {rel}; returning full source instead of parser ranges")
        merged: list[dict] = []
        for item in sorted(items, key=lambda x: (x["startLine"], x["endLine"])):
            start, end = (1, len(lines)) if unusual else (item["startLine"], min(item["endLine"], len(lines)))
            if not 1 <= start <= end:
                warnings.append(f"Invalid live range: {rel}:{start}-{end}; full snapshot retained")
                continue
            # Preserve verified symbol boundaries inside a merged source block.
            symbol = (item.get("symbol"), item.get("symbolKind", ""), start, end)
            symbols = {symbol} if symbol[0] and not unusual else set()
            if merged and start <= merged[-1]["endLine"] + 1:
                block = merged[-1]
                block["endLine"] = max(block["endLine"], end)
                block["priority"] = max(block["priority"], item["priority"])
                block["reasons"].add(item["reason"])
                block["symbols"].update(symbols)
            else:
                merged.append({"startLine": start, "endLine": end, "priority": item["priority"],
                               "reasons": {item["reason"]}, "symbols": symbols})
        for block in merged:
            content = "\n".join(lines[block["startLine"] - 1:block["endLine"]])
            symbols = [{"name": name, "kind": kind, "startLine": start, "endLine": end}
                       for name, kind, start, end in sorted(block["symbols"], key=lambda s: (s[2], s[3], s[0], s[1]))]
            blocks.append({**block, "reasons": sorted(block["reasons"]), "symbols": symbols, "filePath": rel,
                           "fileSha256": file["fileSha256"], "content": content,
                           "contentSha256": hashlib.sha256(content.encode("utf-8")).hexdigest()})
    blocks.sort(key=lambda x: (-x["priority"], x["filePath"].casefold(), x["startLine"]))
    return blocks, list(dict.fromkeys(warnings)), list(files.values())
