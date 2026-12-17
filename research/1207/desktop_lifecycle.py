"""Run inside a fresh QGIS desktop process (qgis --code), not qgis.testing."""
import logging
import os
from pathlib import Path
import sys
import tempfile
import traceback
from unittest.mock import patch

from qgis import utils
from qgis.core import QgsApplication, Qgis
from qgis.PyQt.QtCore import QSettings, QTimer

NAME = "teksi_wastewater"
def run():
    try:
        assert utils.iface is not None
        logger = logging.getLogger(NAME)
        settings = QSettings()
        events = []
        QgsApplication.messageLog().messageReceived.connect(
            lambda message, tag, level: events.append((message, tag, level))
        )
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "plugin.log"
            other = Path(tmp) / "other.log"
            settings.setValue("/TWW/LogLevel", "Warning")
            settings.setValue("/TWW/LogFile", str(log))
            settings.setValue("/TWW/DeveloperMode", False)
            settings.setValue("/TWW/AGxxExtensions", False)
            settings.setValue("/TWW/AdminMode", False)
            external = logging.FileHandler(Path(tmp) / "external.log")
            logger.addHandler(external)
            utils.updateAvailablePlugins()
            assert NAME in utils.available_plugins, utils.available_plugins
            if os.environ.get("TEKSI_STARTUP_ONLY") == "1":
                assert utils.loadPlugin(NAME), "baseline load"
                from teksi_wastewater import teksi_wastewater_plugin as module
                print(f"STARTUP SOURCE {module.__file__}", flush=True)
                expected = Path(os.environ["TEKSI_EXPECTED_PLUGIN"]).resolve()
                assert Path(module.__file__).resolve().is_relative_to(expected)
                assert utils.startPlugin(NAME), "baseline start"
                assert NAME in utils.plugins
                print("STARTUP PASS", flush=True)
                os._exit(0)
            for i in range(10):
                assert utils.loadPlugin(NAME), f"load {i}"
                if os.environ.get("TEKSI_TEST_TRANSLATION_SHIM") == "1":
                    from teksi_wastewater.interlis.processing_algs.extractlabels_interlis import ExtractlabelsInterlisAlgorithm
                    ExtractlabelsInterlisAlgorithm.tr = staticmethod(ExtractlabelsInterlisAlgorithm.__dict__["tr"])
                    print("TEST-ONLY translation shim active", flush=True)
                assert utils.startPlugin(NAME), f"start {i}"
                assert NAME in utils.plugins
                plugin = utils.plugins[NAME]
                assert len(logger.handlers) == 3, logger.handlers
                marker = f"desktop-marker-{i:02d}"
                logger.warning(marker)
                assert sum(marker in msg and tag == "tww" for msg, tag, _ in events) == 1
                assert log.read_text().count(marker) == 1
                owned = logger.twwFileHandler
                if i == 0:
                    from teksi_wastewater.gui.twwsettingsdialog import TwwSettingsDialog
                    dialog = TwwSettingsDialog(utils.iface.mainWindow())
                    dialog.mGbLogToFile.setChecked(True)
                    dialog.mLogFile.setText(str(other))
                    dialog.mCbLogLevel.setCurrentIndex(dialog.mCbLogLevel.findText(dialog.tr("Debug")))
                    dialog.accept()
                    assert owned.stream is None
                    assert logger.level == logging.DEBUG
                    logger.debug("desktop-settings-marker")
                    assert "desktop-settings-marker" in other.read_text()
                    dialog = TwwSettingsDialog(utils.iface.mainWindow())
                    dialog.mGbLogToFile.setChecked(False)
                    dialog.accept()
                    assert not hasattr(logger, "twwFileHandler")
                    assert len(logger.handlers) == 2
                    settings.setValue("/TWW/LogFile", str(log))
                    settings.setValue("/TWW/LogLevel", "Warning")
                assert utils.unloadPlugin(NAME), f"unload {i}"
                QgsApplication.processEvents()
                assert NAME not in utils.plugins
                assert logger.handlers == [external], logger.handlers
                assert owned.stream is None
                print(f"DESKTOP CYCLE {i+1}/10 PASS", flush=True)
            # Use actual constructor and Qt/QGIS interface; inject only translation failure.
            from teksi_wastewater import teksi_wastewater_plugin as module
            with patch.object(module, "setup_i18n", side_effect=RuntimeError("translation fault")):
                try:
                    module.TeksiWastewaterPlugin(utils.iface)
                except RuntimeError as exc:
                    assert str(exc) == "translation fault"
                else:
                    raise AssertionError("constructor did not propagate failure")
            assert logger.handlers == [external]
            plugin = module.TeksiWastewaterPlugin(utils.iface)
            plugin._cleanupLogger()
            assert logger.handlers == [external]
            logger.removeHandler(external)
            external.close()
            log.rename(log.with_suffix(".closed"))
        print("DESKTOP LIFECYCLE PASS", flush=True)
    except BaseException:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)

QTimer.singleShot(1000, run)
