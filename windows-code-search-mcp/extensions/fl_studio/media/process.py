"""Own the analysis or render subprocess and handle cancellation and timeouts."""
from pathlib import Path
import json
import os
import subprocess
import tempfile
import time

from ..locking import current_dispatch, studio_launch

ANALYSIS_PYTHON = Path(os.getenv("FL_MCP_ANALYSIS_PYTHON", r"E:\Software\Music\MCP analysis\venv\Scripts\python.exe"))
FL_EXE = Path(os.getenv("FL_MCP_EXECUTABLE", r"E:\Software\FLStudio\FL64.exe"))


def run_owned(args, timeout, cwd=None):
    dispatch = current_dispatch.get()
    if dispatch and dispatch.cancelled.is_set():
        raise RuntimeError("Cancelled before launch")
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen([str(a) for a in args], cwd=cwd, stdout=out, stderr=err, shell=False)
        start = time.monotonic()
        try:
            while process.poll() is None:
                if (dispatch and dispatch.cancelled.is_set()) or time.monotonic()-start >= timeout:
                    raise TimeoutError("Request cancelled or timed out; inspect output before retrying.")
                time.sleep(.1)
            out.seek(0)
            err.seek(0)
            if process.returncode:
                raise RuntimeError("Process failed: " + err.read(3000).decode("utf-8","replace"))
            data = out.read(1_000_001)
            if len(data) > 1_000_000:
                raise RuntimeError("Subprocess output exceeded the supported limit")
            return data.decode("utf-8", "strict")
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


def analyze_file(path, seconds, musical):
    if not 1 <= seconds <= 300:
        raise ValueError("Analyze 1-300 seconds per call")
    if not ANALYSIS_PYTHON.is_file():
        raise RuntimeError("Install the isolated audio-analysis environment or configure FL_MCP_ANALYSIS_PYTHON.")
    args = [ANALYSIS_PYTHON, Path(__file__).with_name("analysis_worker.py"), path, "--seconds", str(seconds)]
    if not musical:
        args.append("--levels-only")
    return json.loads(run_owned(args, 180))


def render_file(path, timeout):
    with studio_launch():
        return _render_file(path, timeout)


def _render_file(path, timeout):
    import psutil
    if not 5 <= timeout <= 300:
        raise ValueError("Render timeout must be 5-300 seconds")
    if not FL_EXE.is_file():
        raise RuntimeError("Configure FL_MCP_EXECUTABLE to the installed FL64.exe.")
    if any(p.info["name"] and p.info["name"].casefold() in ("fl64.exe","fl64 (scaled).exe","fl.exe") for p in psutil.process_iter(["name"])):
        raise RuntimeError("Close the running FL Studio instance before command-line rendering a saved project.")
    target = path.with_suffix(".wav")
    if target.exists():
        raise FileExistsError(f"Output already exists: {target}")
    # Render in a private sibling directory, not directly into the caller's
    # destination. Another process may create the requested output after preflight.
    staging = Path(tempfile.mkdtemp(prefix=".mcp-render-", dir=path.parent))
    rendered = staging / path.with_suffix(".wav").name
    try:
        run_owned([FL_EXE, "/Ewav", "/R", "/O"+str(staging), path], timeout, cwd=FL_EXE.parent)
        if not rendered.is_file() or rendered.stat().st_size <= 44:
            raise RuntimeError("FL Studio did not produce a nonempty WAV")
        with rendered.open("rb") as wav:
            header = wav.read(12)
        if header[:4] not in (b"RIFF", b"RF64") or header[8:] != b"WAVE":
            raise RuntimeError("FL Studio export was not a valid WAV container")
        # On Windows os.rename fails if target already exists; never replace.
        if os.name == "nt":
            rendered.rename(target)
        else:
            os.link(rendered, target)
            rendered.unlink()
        if not any(staging.iterdir()):
            staging.rmdir()
        return {"path": str(target), "bytes": target.stat().st_size, "source": str(path)}
    except Exception as exc:
        # Retain staging for diagnosis, particularly if a plugin host still holds
        # an output file after a timeout. Never delete caller data.
        raise RuntimeError(f"Render did not complete safely. Inspect {staging}: {exc}") from exc
