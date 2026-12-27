"""Test scan-catalog pagination without a running FL Studio instance."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from extensions.fl_studio.media.plugin_catalog import list_plugins


class CatalogTests(TestCase):
    def test_filter_pagination_and_new_duplicates(self):
        with TemporaryDirectory() as temp, patch.dict("os.environ", {}, clear=True):
            data = Path(temp)
            root = data / "Presets/Plugin database/Installed"
            for relative in ("Generators/VST3/Surge XT.fst",
                             "Generators/New/Surge XT.fst",
                             "Effects/VST3/Surge XT Effects.fst",
                             "Effects/Fruity/Fruity Limiter.fst"):
                entry = root / relative
                entry.parent.mkdir(parents=True, exist_ok=True)
                entry.touch()
            page = list_plugins(data, "surge", limit=1)
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["next_offset"], 1)
            other = list_plugins(data, "surge", limit=1, offset=1)
            self.assertIsNone(other["next_offset"])
            self.assertEqual(other["plugins"][0]["name"], "Surge XT Effects")
            self.assertEqual(list_plugins(data, kind="instrument")["total"], 1)
            with self.assertRaises(ValueError):
                list_plugins(data, limit=51)

    def test_missing_database_and_invalid_kind(self):
        with TemporaryDirectory() as temp, patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(FileNotFoundError):
                list_plugins(Path(temp))
            with self.assertRaises(ValueError):
                list_plugins(Path(temp), kind="unknown")

    def test_plugin_parameter_page(self):
        from unittest.mock import Mock
        from importlib.util import spec_from_file_location, module_from_spec
        import sys
        api = Mock()
        api.getParamCount.return_value = 125
        api.getParamName.side_effect = lambda i, *args: f"param-{i}"
        api.getParamValue.return_value = 0.5
        api.getParamValueString.return_value = "50%"
        path = Path(__file__).resolve().parents[1] / "extensions/fl_studio/scripts/FLStudioMCP/fl_mcp_plugins.py"
        spec = spec_from_file_location("plugin_catalog_test_handler", path)
        module = module_from_spec(spec)
        with patch.dict(sys.modules, {"plugins": api, "midi": Mock()}):
            spec.loader.exec_module(module)
        page = module.handle_plugins_get_params({"offset": 100, "max_params": 50})["params"]
        self.assertEqual([param["index"] for param in page], list(range(100, 125)))
        self.assertEqual(module.handle_plugins_get_params({"offset": 125})["params"], [])
        with self.assertRaises(ValueError):
            module.handle_plugins_get_params({"offset": -1})

    def test_project_tempo_millibpm(self):
        from unittest.mock import Mock
        from importlib.util import spec_from_file_location, module_from_spec
        import sys
        modules = {name: Mock() for name in ("arrangement", "channels", "general", "mixer", "patterns", "plugins", "ui")}
        mixer = modules["mixer"]
        mixer.getCurrentTempo.return_value = 140000
        mixer.setCurrentTempo.side_effect = lambda raw, as_int: setattr(mixer.getCurrentTempo, "return_value", raw)
        path = Path(__file__).resolve().parents[1] / "extensions/fl_studio/scripts/FLStudioMCP/fl_mcp_project.py"
        spec = spec_from_file_location("project_tempo_test_handler", path)
        module = module_from_spec(spec)
        with patch.dict(sys.modules, modules):
            spec.loader.exec_module(module)
        self.assertEqual(module.dispatch("project.inspect", {})["tempo"], 140.0)
        self.assertEqual(module.dispatch("project.tempo", {"bpm": 123.5})["tempo"], 123.5)
        mixer.setCurrentTempo.assert_called_once_with(123500, False)
