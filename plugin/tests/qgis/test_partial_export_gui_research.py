"""Exercise the existing GUI action on the frozen staging production code."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from qgis.core import Qgis, QgsFeature, QgsVectorLayer
from qgis.gui import QgsMessageBar
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QApplication, QDialog, QFileDialog, QMainWindow, QPushButton, QVBoxLayout, QWidget

from .test_interlis import TestInterlis, TEST_DATASET_DSS, TEST_DATASET_ORGANISATIONS
from teksi_wastewater.interlis import config
from teksi_wastewater.interlis.gui import interlis_importer_exporter_gui as gui_module
from teksi_wastewater.interlis.gui.interlis_export_settings_dialog import InterlisExportSettingsDialog
from teksi_wastewater.interlis.interlis_importer_exporter import InterlisImporterExporter
from teksi_wastewater.utils.database_utils import DatabaseUtils
from teksi_wastewater.utils.twwlayermanager import TwwLayerManager


class TestPartialExportGUI(TestInterlis):
    def test_real_gui_action(self):
        io = InterlisImporterExporter()
        for name in (TEST_DATASET_ORGANISATIONS, TEST_DATASET_DSS):
            io.interlis_import(xtf_file_input=self._get_data_filename(name))
        seed = "ch080qwzAK000001"
        card = "ch080qwzSK000002"
        selection = [seed, "ch080qwzAK000037", "ch080qwzAK000043",
                     "ch080qwzAK001117", "ch080qwzAK001206"]
        with DatabaseUtils.PsycopgConnection() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE tww_od.catchment_area SET fk_wastewater_networkelement_rw_planned=%s, "
                "fk_special_building_rw_planned=%s, fk_special_building_rw_current=%s, "
                "fk_special_building_ww_planned=%s, fk_special_building_ww_current=%s "
                "WHERE obj_id=%s",
                (seed, card, card, card, card, "ch080qwzEZ001008"),
            )
            assert cur.rowcount == 1
            conn.commit()

        # Real selected features and real Qt settings dialog. Only desktop
        # iface access and file picker are substituted for a test host.
        layer = QgsVectorLayer("None?field=wn_obj_id:string", "Selected structures", "memory")
        features = []
        for obj_id in selection:
            feature = QgsFeature(layer.fields())
            feature.setAttributes([obj_id])
            features.append(feature)
        ok, features = layer.dataProvider().addFeatures(features)
        assert ok
        ids = {feature["wn_obj_id"]: feature.id() for feature in features}
        host = QMainWindow()
        central = QWidget()
        layout = QVBoxLayout(central)
        bar = QgsMessageBar(central)
        layout.addWidget(bar)
        layout.addStretch()
        host.setCentralWidget(central)
        host.resize(1280, 720)
        host.show()
        QApplication.processEvents()
        iface = SimpleNamespace(messageBar=lambda: bar)
        native_exec = InterlisExportSettingsDialog.exec

        def accept_settings(dialog):
            dialog.limit_checkbox.setChecked(True)
            dialog.labels_groupbox.setChecked(False)
            dialog.save_logs_next_to_file_checkbox.setChecked(True)
            QTimer.singleShot(0, dialog.accept)
            return native_exec(dialog)

        def run(label, selected):
            layer.selectByIds([ids[obj_id] for obj_id in selected])
            bar.clearWidgets()
            request = Path(self._get_output_filename(f"issue745-gui-{label}.xtf"))
            output = request.with_name(f"{request.stem}_{config.MODEL_NAME_DSS}.xtf")
            output.unlink(missing_ok=True)
            gui = gui_module.InterlisImporterExporterGui()
            with patch.object(gui_module, "iface", iface), patch.object(
                TwwLayerManager, "layer", side_effect=lambda name: layer if name == "vw_tww_wastewater_structure" else None
            ), patch.object(
                InterlisExportSettingsDialog, "exec", accept_settings
            ), patch.object(
                QFileDialog, "getSaveFileName", return_value=(str(request), "")
            ):
                gui.action_export()
            QApplication.processEvents()
            return gui, output, bar.currentItem()

        try:
            gui, output, item = run("invalid", [seed])
            assert not output.exists()
            assert item is not None
            assert item.level() == Qgis.Warning
            message = item.text()
            assert "missing export dependencies" in message, message
            assert "Extend the selection and retry" in message
            assert card in message
            assert "einzugsgebiet.sbw_rw_geplantref" in message
            assert "ueberlauf.ueberlaufnachref" in message
            assert not gui.progress_dialog.isVisible()
            assert item.isVisible(), "Warning item not visible"
            buttons = [b for b in item.findChildren(QPushButton) if b.text() == "Show logs"]
            assert len(buttons) == 1
            assert buttons[0].isVisible()
            assert buttons[0].isEnabled()
            image_path = self._get_output_filename("issue745-gui-warning.png")
            assert bar.grab().save(image_path)
            with patch.object(gui_module.webbrowser, "open", return_value=True) as open_log:
                QTest.mouseClick(buttons[0], Qt.MouseButton.LeftButton)
                open_log.assert_called_once()
                log_path = Path(open_log.call_args.args[0])
                assert log_path.is_file()
                log = log_path.read_text(encoding="utf-8")
                assert card in log and "Missing export dependency" in log
            print("ISSUE745_GUI_WARNING_VISIBLE", item.title(), message, flush=True)
            print("ISSUE745_GUI_LOG_BUTTON_VERIFIED", flush=True)

            gui, output, item = run("valid", selection)
            assert output.is_file()
            assert item is not None
            assert item.level() == Qgis.Success
            assert "successfully exported" in item.text()
            assert item.isVisible()
            assert bar.grab().save(self._get_output_filename("issue745-gui-success.png"))
            print("ISSUE745_GUI_SUCCESS_VISIBLE", item.text(), flush=True)
            print("ISSUE745_GUI_VERIFIED", flush=True)
        finally:
            host.close()
