"""Discover scanned plugins and the isolated audio-analysis runtime."""
import json
from ..media.plugin_catalog import list_plugins
from ..media.process import ANALYSIS_PYTHON, run_owned


def register_catalog_tools(tools, data_dir):
    @tools.tool()
    def fl_get_installed_plugins(query: str = "", kind: str = "all",
                                 offset: int = 0, limit: int = 25) -> dict:
        """Find scanned FL plugins (e.g. Surge XT, FLEX, Sakura) by name and instrument/effect type.
        Catalog presence is not proof of activation. Load via FL's plugin picker, then use parameter tools.
        """
        return list_plugins(data_dir, query, kind, offset, limit)

    @tools.tool()
    def fl_get_audio_analysis_runtime() -> dict:
        """Report installed librosa and audio-analysis dependencies in the configured isolated environment."""
        packages = ["librosa", "numpy", "soundfile", "scipy", "pyloudnorm"]
        if not ANALYSIS_PYTHON.is_file():
            return {"ready": False, "python": str(ANALYSIS_PYTHON), "packages": {},
                    "missing": packages}
        script = (
            "import importlib.metadata as m, json, sys;"
            "versions={d.metadata['Name'].lower():d.version for d in m.distributions()};"
            "print(json.dumps({n:versions.get(n) for n in sys.argv[1:]}))"
        )
        versions = json.loads(run_owned([ANALYSIS_PYTHON, "-c", script, *packages], 15))
        missing = [name for name, version in versions.items() if not version]
        return {"ready": not missing, "python": str(ANALYSIS_PYTHON),
                "packages": versions, "missing": missing}
