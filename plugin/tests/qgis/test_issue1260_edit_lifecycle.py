"""Research-only native editing lifecycle checks against the disposable CI database."""
import pytest
from qgis.core import Qgis, QgsApplication, QgsFeatureRequest, QgsProject, QgsVectorLayer

from qgis.testing import start_app
from teksi_wastewater.utils.database_utils import DatabaseUtils

MODES = [
    Qgis.TransactionMode.Disabled,
    Qgis.TransactionMode.AutomaticGroups,
    Qgis.TransactionMode.BufferedGroups,
]


@pytest.fixture(scope="session")
def qgis_app():
    app = start_app()
    config = DatabaseUtils.databaseConfig
    config.PGHOST, config.PGDATABASE = "db", "tww"
    config.PGUSER, config.PGPASS, config.PGPORT = "postgres", "postgres", "5432"
    print("QGIS", Qgis.QGIS_VERSION, "DATABASE",
          DatabaseUtils.fetchone("SELECT version(), postgis_full_version()"), flush=True)
    return app


@pytest.fixture(scope="module")
def edit_tables(qgis_app):
    for table in ("research_edit_a", "research_edit_b"):
        DatabaseUtils.execute(
            f"CREATE TABLE public.{table} (id integer PRIMARY KEY, label text NOT NULL, "
            "geom geometry(LineString,2056) NOT NULL)"
        )
        DatabaseUtils.execute(
            f"INSERT INTO public.{table} "
            "SELECT i, 'original', ST_MakeLine(ST_SetSRID(ST_MakePoint(2600000,1200000+i),2056),"
            "ST_SetSRID(ST_MakePoint(2600100,1200000+i),2056)) "
            "FROM generate_series(1,2501) i"
        )


def make_layer(table):
    return QgsVectorLayer(
        f"service='pg_tww' key='id' srid=2056 table=\"public\".\"{table}\" (geom)",
        table, "postgres"
    )


def stored_labels():
    return tuple(DatabaseUtils.fetchall(
        "SELECT id,label FROM public.research_edit_a WHERE id IN (1,2) ORDER BY id"
    ))


def visible_label(layer, fid):
    feature = layer.getFeature(fid)
    assert feature.isValid(), "FEATURE_NOT_VISIBLE"
    return feature["label"]


def edit_label(layer, fid, value):
    layer.beginEditCommand("Research: edit label")
    if layer.changeAttributeValue(fid, layer.fields().indexOf("label"), value):
        layer.endEditCommand()
    else:
        layer.destroyEditCommand()
        pytest.fail("NATIVE_EDIT_FAILED")


@pytest.mark.parametrize("mode", MODES, ids=lambda mode: mode.name)
@pytest.mark.parametrize("reader", ["none", "finished", "active"])
@pytest.mark.parametrize("finish", ["rollback", "commit"])
def test_edit_lifecycle(edit_tables, mode, reader, finish):
    DatabaseUtils.execute("UPDATE public.research_edit_a SET label='original' WHERE id IN (1,2)")
    before = ((1, "original"), (2, "original"))
    assert stored_labels() == before
    project = QgsProject.instance()
    project.clear()
    project.setTransactionMode(mode)
    a = make_layer("research_edit_a")
    b = make_layer("research_edit_b")
    assert a.isValid() and b.isValid(), "FIXTURE_ERROR"
    project.addMapLayers([a, b])
    messages = []
    log = QgsApplication.messageLog()

    def record(message, tag, level):
        messages.append((tag, str(level), message))

    log.messageReceived.connect(record)
    iterator = None
    try:
        assert a.startEditing(), "EDIT_START_FAILED"
        edit_label(a, 1, "pending")
        edit_label(a, 2, "second")
        assert stored_labels() == before, "UNSAVED_EDITS_VISIBLE_EXTERNALLY"
        if reader != "none":
            iterator = a.getFeatures(QgsFeatureRequest())
            assert next(iterator).isValid(), "READER_START_FAILED"
            if reader == "finished":
                iterator.close()
                iterator = None
        a.undoStack().undo()
        if iterator is not None:
            # Reading may legitimately be invalidated by an edit. Close it
            # before checking subsequent independent reads and edit state.
            iterator.close()
            iterator = None
        assert visible_label(a, 1) == "pending", "EARLIER_EDIT_NOT_PRESERVED"
        assert visible_label(a, 2) == "original", "UNDO_VALUE_MISMATCH"
        assert stored_labels() == before, "UNDO_CHANGED_COMMITTED_DATA"
        a.undoStack().redo()
        assert visible_label(a, 1) == "pending", "REDO_LOST_EARLIER_EDIT"
        assert visible_label(a, 2) == "second", "REDO_VALUE_MISMATCH"
        assert stored_labels() == before, "REDO_CHANGED_COMMITTED_DATA"
        assert sum(1 for _ in b.getFeatures()) == 2501, "RELATED_READ_INCOMPLETE"
        if finish == "commit":
            assert a.commitChanges(), "COMMIT_FAILED"
            assert stored_labels() == ((1, "pending"), (2, "second")), "COMMIT_CONTENT_MISMATCH"
        else:
            assert a.rollBack(), "ROLLBACK_FAILED"
            assert stored_labels() == before, "ROLLBACK_CONTENT_MISMATCH"
        print("EDIT_LIFECYCLE", mode.name, reader, finish, "PASS", flush=True)
    finally:
        if iterator is not None:
            iterator.close()
        if a.isEditable():
            a.rollBack()
        log.messageReceived.disconnect(record)
        for message in messages:
            print("QGIS_LIFECYCLE_LOG", *message, flush=True)
        project.clear()
    assert not any("SAVEPOINT can only be used in transaction blocks" in m[2]
                   for m in messages), "SAVEPOINT_FAILED"
