"""Exercise native DSS fixture and compare each INTERLIS context file against its records."""
import logging
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from qgis.PyQt.QtCore import QSettings
from qgis.core import QgsApplication

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "plugin/tests/qgis"))
sys.path.insert(0, str(ROOT / "plugin"))
from test_interlis import TestInterlis

sys.path.insert(0, str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins"))
from teksi_wastewater.interlis.utils import various
from teksi_wastewater.teksi_wastewater_plugin import TeksiWastewaterPlugin
from teksi_wastewater.utils.twwlogging import remove_owned_handler

class Capture(logging.Handler):
    def __init__(self, target):
        super().__init__(target.level)
        self.setFormatter(target.formatter)
        self.lines = []
    def emit(self, record):
        self.lines.append(self.format(record) + "\n")

results = []
enter = various.LoggingHandlerContext.__enter__
exit_ = various.LoggingHandlerContext.__exit__
def checked_enter(self):
    result = enter(self)
    self.capture = Capture(self.handler)
    various.logger.addHandler(self.capture)
    return result

def checked_exit(self, et, ev, tb):
    try:
        result = exit_(self, et, ev, tb)
        assert self.handler not in various.logger.handlers
        assert self.handler.stream is None
        if et is None:
            expected = "".join(self.capture.lines)
            assert expected.strip(), self.handler.baseFilename
            actual = Path(self.handler.baseFilename).read_text(encoding="utf-8")
            assert actual == expected, self.handler.baseFilename
            results.append((Path(self.handler.baseFilename).name, len(self.capture.lines)))
        return result
    finally:
        various.logger.removeHandler(self.capture)
        self.capture.close()

with tempfile.TemporaryDirectory() as tmp:
    settings = QSettings()
    settings.setValue("/TWW/LogLevel", "Info")
    settings.setValue("/TWW/LogFile", str(Path(tmp) / "general.log"))
    owner = SimpleNamespace()
    TeksiWastewaterPlugin.initLogger(owner)
    general = owner.logger.twwFileHandler
    prefix = Path(general.baseFilename).read_text()
    capture = Capture(general)
    owner.logger.addHandler(capture)
    try:
        test = TestInterlis("test_dss_dataset_import_export")
        test.setUp()
        with patch.object(various.LoggingHandlerContext, "__enter__", checked_enter), patch.object(various.LoggingHandlerContext, "__exit__", checked_exit):
            test.test_dss_dataset_import_export()
        assert sum("tww2ili-import" in name for name, _ in results) >= 2, results
        assert sum("tww2ili-export" in name for name, _ in results) >= 1, results
        assert Path(general.baseFilename).read_text() == prefix + "".join(capture.lines)
        for name, count in results:
            print(f"INTERLIS LOG EXACT MATCH {name}: {count} records", flush=True)
        print(f"GENERAL LOG EXACT MATCH: {len(capture.lines)} records", flush=True)
        print("INTERLIS LOG PARITY PASS", flush=True)
    finally:
        owner.logger.removeHandler(capture)
        capture.close()
        remove_owned_handler(owner.logger, "twwFileHandler")
        remove_owned_handler(owner.logger, "twwQgsLogHandler")
        settings.remove("/TWW/LogFile")
        settings.remove("/TWW/LogLevel")
