"""Research harness: actual production methods, real Python logging, mocked Qt/QGIS."""
import ast
import io
import logging
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock

ROOT = Path(os.environ.get("TEKSI_SOURCE", Path(__file__).resolve().parents[2]))
SRC = ROOT / "plugin/teksi_wastewater"
NAME = "teksi_wastewater"
events = []
settings = {}

class Settings:
    Format = types.SimpleNamespace(IniFormat=0)
    def __init__(self, *args):
        pass
    def value(self, key, default=None):
        return "test" if key == "version" else settings.get(key, default)
    def setValue(self, key, value):
        settings[key] = value
    def remove(self, key):
        settings.pop(key, None)

if os.environ.get("TEKSI_REAL_QGIS") == "1":
    from qgis import core
    app = core.QgsApplication([], False)
    app.initQgis()
    app.messageLog().messageReceived.connect(lambda message, tag, level: events.append((message, tag, level)))
else:
    qgis = types.ModuleType("qgis")
    core = types.ModuleType("qgis.core")
    core.Qgis = types.SimpleNamespace(MessageLevel=types.SimpleNamespace(Info=0, Warning=1, Critical=2))
    core.QgsApplication = MagicMock()
    core.QgsMessageLog = types.SimpleNamespace(logMessage=lambda *args: events.append(args))
    sys.modules["qgis"] = qgis
    sys.modules["qgis.core"] = core

def load_handlers():
    ns = {"__package__": NAME + ".utils"}
    exec(compile((SRC / "utils/twwlogging.py").read_text(), "twwlogging.py", "exec"), ns)
    return ns

def extract_class(path, name, methods, ns):
    tree = ast.parse((SRC / path).read_text())
    source = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
    source.bases, source.keywords, source.decorator_list = [], [], []
    source.body = [n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in methods]
    for n in source.body:
        n.decorator_list = []
    exec(compile(ast.fix_missing_locations(ast.Module(body=[source], type_ignores=[])), path, "exec"), ns)
    return ns[name]

def plugin_class():
    ns = load_handlers()
    ns.update(__package__=NAME, QSettings=Settings, QgsApplication=MagicMock(),
              os=os, __file__=str(SRC / "teksi_wastewater_plugin.py"),
              LOGFORMAT="%(asctime)s:%(levelname)s:%(module)s:%(message)s")
    return extract_class("teksi_wastewater_plugin.py", "TeksiWastewaterPlugin", {"initLogger", "unload", "_unloadGui", "_cleanupLogger", "initGui", "_initGui"}, ns)

def make_plugin():
    obj = plugin_class()()
    obj.initLogger()
    obj.toolbar = MagicMock()
    obj.toolbar.actions.return_value = []
    obj.iface = MagicMock()
    obj.selectionExtenderWidget = None
    obj.main_menu_name = "TWW"
    for name in ("upstream downstream wizard refreshNetworkTopology connectNetworkElements selectionExtender import export updateSymbology validityCheck settings about enableSymbologyTriggers disableSymbologyTriggers refreshmaterializedViews").split():
        setattr(obj, name + "Action", object())
    obj.processing_provider = object()
    return obj

def apply_settings(path, level="Debug"):
    ns = load_handlers()
    ns.update(__package__=NAME + ".gui", QgsProject=MagicMock(),
              LOGFORMAT="%(asctime)s:%(levelname)s:%(module)s:%(message)s")
    cls = extract_class("gui/twwsettingsdialog.py", "TwwSettingsDialog", {"onAccept"}, ns)
    dialog = cls()
    dialog.settings = Settings()
    dialog.tr = lambda text: text
    for name in ("mGbOverrideDefaultProfileTemplate mCbDevelMode mCbAdminMode mCbOrgImportMode mCbOrgExportMode mCbAg6496Extension mGbLogToFile mGbOverrideSRID mLogFile mCbLogLevel mHelperLineColorButton mHighlightColorButton mCurrentProfileColorButton mCbSpecialStructures mCbGraphEdges mCbGraphNodes").split():
        mock = MagicMock()
        mock.isChecked.return_value = False
        setattr(dialog, name, mock)
    dialog.mGbLogToFile.isChecked.return_value = path is not None
    dialog.mLogFile.text.return_value = str(path) if path is not None else ""
    dialog.mCbLogLevel.currentText.return_value = level
    dialog.onAccept()

class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.logger = logging.getLogger(NAME)
        self.original_level = self.logger.level
        self.original_propagate = self.logger.propagate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a = Path(self.tmp.name) / "a.log"
        self.b = Path(self.tmp.name) / "b.log"
        settings.clear()
        settings.update({"/TWW/LogLevel": "Warning", "/TWW/LogFile": str(self.a)})
        events.clear()
    def tearDown(self):
        for logger in (self.logger, logging.getLogger("tww"), logging.getLogger(NAME + ".utils")):
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()
            for name in ("twwFileHandler", "twwQgsLogHandler", "fileHandler"):
                if hasattr(logger, name):
                    delattr(logger, name)
        self.logger.setLevel(self.original_level)
        self.logger.propagate = self.original_propagate
    def emit(self, token):
        events.clear()
        logging.getLogger(NAME + ".utils").warning(token)
    def test_100_reloads(self):
        for i in range(100):
            plugin = make_plugin()
            self.emit(f"unique-{i:03}")
            self.assertEqual(len(events), 1)
            self.assertEqual(self.a.read_text().count(f"unique-{i:03}"), 1)
            plugin.unload()
            self.assertEqual(len(self.logger.handlers), 0)
    def test_reinitialization_with_reimported_class(self):
        p1 = make_plugin()
        p2 = make_plugin()
        self.assertIsNot(type(p1), type(p2))
        self.emit("reinit-token")
        self.assertEqual(len(events), 1)
        self.assertEqual(self.a.read_text().count("reinit-token"), 1)
        p2.unload()
    def test_settings_switch_and_disable(self):
        plugin = make_plugin()
        old = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler))
        apply_settings(self.b, "Debug")
        self.assertIsNone(old.stream)
        self.assertEqual(self.logger.level, logging.DEBUG)
        self.emit("switched-token")
        self.assertNotIn("switched-token", self.a.read_text())
        self.assertEqual(self.b.read_text().count("switched-token"), 1)
        current = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler))
        apply_settings(None, "Error")
        self.assertIsNone(current.stream)
        self.assertEqual(self.logger.level, logging.ERROR)
        self.assertFalse(any(isinstance(h, logging.FileHandler) for h in self.logger.handlers))
        plugin.unload()
    def test_preserve_external_and_child_context(self):
        stream = io.StringIO()
        external = logging.StreamHandler(stream)
        self.logger.addHandler(external)
        child = logging.getLogger(NAME + ".utils")
        ns = {"logger": child}
        ctx = extract_class("interlis/utils/various.py", "LoggingHandlerContext", {"__init__", "__enter__", "__exit__"}, ns)
        export = logging.FileHandler(self.b)
        with ctx(export):
            plugin = make_plugin()
            self.emit("interlis-token")
            plugin.unload()
            self.assertIn(export, child.handlers)
            self.assertIsNotNone(export.stream)
            self.assertIn(external, self.logger.handlers)
            self.assertFalse(external._closed)
        self.assertIsNone(export.stream)
        self.assertEqual(self.b.read_text().count("interlis-token"), 1)
        self.assertEqual(stream.getvalue().count("interlis-token"), 1)
        self.assertEqual(self.logger.propagate, self.original_propagate)
    def test_invalid_replacement_preserves_existing(self):
        plugin = make_plugin()
        old = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler))
        with self.assertRaises(OSError):
            apply_settings(Path(self.tmp.name) / "missing" / "log.txt")
        self.assertIn(old, self.logger.handlers)
        self.assertIsNotNone(old.stream)
        self.emit("after-failure")
        self.assertEqual(self.a.read_text().count("after-failure"), 1)
        plugin.unload()
    def test_format_and_qgis_severity(self):
        plugin = make_plugin()
        self.logger.setLevel(logging.DEBUG)
        events.clear()
        self.logger.debug("debug-token")
        self.logger.error("error-token")
        self.logger.critical("critical-token")
        levels = core.Qgis.MessageLevel
        self.assertEqual([entry[2] for entry in events], [levels.Info, levels.Warning, levels.Critical])
        self.assertTrue(all(entry[1] == "tww" for entry in events))
        self.assertRegex(self.a.read_text(), r"\d{4}-\d{2}-\d{2} .*:DEBUG:.*:debug-token")
        plugin.unload()
    def test_empty_enabled_path_preserves_existing(self):
        plugin = make_plugin()
        old = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler))
        with self.assertRaises(OSError):
            apply_settings("")
        self.assertIn(old, self.logger.handlers)
        self.assertIsNotNone(old.stream)
        plugin.unload()
    def test_unload_closes_file_and_preserves_external_file(self):
        external = logging.FileHandler(self.b)
        self.logger.addHandler(external)
        plugin = make_plugin()
        managed = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler) and h is not external)
        plugin.unload()
        self.assertIsNone(managed.stream)
        self.assertIsNotNone(external.stream)
        self.assertEqual(self.logger.handlers, [external])
        self.a.rename(self.a.with_suffix(".old"))
    def test_disable_from_start(self):
        settings["/TWW/LogFile"] = None
        plugin = make_plugin()
        self.emit("no-file")
        self.assertEqual(len(events), 1)
        self.assertFalse(self.a.exists())
        plugin.unload()
        self.assertFalse(self.logger.handlers)

    def test_unload_exception_releases_owned_handlers(self):
        plugin = make_plugin()
        owned = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler))
        external = logging.StreamHandler(io.StringIO())
        self.logger.addHandler(external)
        plugin.toolbar.removeAction.side_effect = RuntimeError("unload fault")
        with self.assertRaisesRegex(RuntimeError, "unload fault"):
            plugin.unload()
        self.assertEqual(self.logger.handlers, [external])
        self.assertIsNone(owned.stream)

    def test_gui_init_exception_releases_owned_handlers(self):
        plugin = make_plugin()
        owned = next(h for h in self.logger.handlers if isinstance(h, logging.FileHandler))
        plugin._initGui = MagicMock(side_effect=RuntimeError("startup fault"))
        with self.assertRaisesRegex(RuntimeError, "startup fault"):
            plugin.initGui()
        self.assertFalse(self.logger.handlers)
        self.assertIsNone(owned.stream)

if __name__ == "__main__":
    unittest.main(verbosity=2)
