"""Install the FL Studio scripts in the current Windows user's FL settings."""

from pathlib import Path
from shutil import copyfile

ROOT = Path(__file__).resolve().parent
SETTINGS = Path.home() / "Documents/Image-Line/FL Studio/Settings"


def install(settings: Path = SETTINGS) -> list[Path]:
    if not settings.is_dir():
        raise FileNotFoundError(f"Open FL Studio once and check the user data path: {settings}")
    hardware = settings / "Hardware" / "FLStudioMCP"
    piano = settings / "Piano roll scripts"
    scripts = ROOT / "scripts"
    sources = {
        hardware / src.name: src
        for src in (scripts / "FLStudioMCP").glob("*.py")
    }
    sources[hardware / "LICENSE"] = ROOT / "LICENSE"
    sources[piano / "ComposeWithLLM.pyscript"] = scripts / "ComposeWithLLM.pyscript"
    conflicts = [
        str(dst) for dst, src in sources.items()
        if dst.exists() and dst.read_bytes() != src.read_bytes()
    ]
    if conflicts:
        raise FileExistsError("Back up and move conflicting FL scripts first: " + ", ".join(conflicts))
    for dst, src in sources.items():
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            copyfile(src, dst)
    return list(sources)


if __name__ == "__main__":
    for path in install():
        print(path)
