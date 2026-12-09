"""Verify the #373 network-following report against the #974 fix.

Exercise the production SQL toolbar callback and actual map-tool click path
with a native QGIS PostgreSQL provider, without changing network objects.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from qgis.core import QgsApplication, QgsPointXY
from qgis.PyQt.QtCore import QPoint
from qgis.PyQt.QtWidgets import QAction, QApplication

from .test_topology_refresh_974 import reach  # noqa: F401
from .test_topology_refresh_974_acceptance import network, _assert_consistent  # noqa: F401


@pytest.mark.qgis
@pytest.mark.parametrize("warmed", [
    (), ("upstream",), ("downstream",), ("upstream", "downstream"),
])
def test_sql_button_preserves_existing_network_following(network, warmed):
    app, manager, node, edge, tool_list, reach_id, from_id, to_id = network
    # Standalone PyQGIS does not add the desktop processing plugin path.
    sys.path.insert(0, str(Path(QgsApplication.pkgDataPath()) / "python" / "plugins"))
    from teksi_wastewater.teksi_wastewater_plugin import TeksiWastewaterPlugin
    tools = dict(zip(("downstream", "upstream"), tool_list))
    points = {
        "downstream": QgsPointXY(2600000, 1200000),
        "upstream": QgsPointXY(2600100, 1200000),
    }
    received = {direction: [] for direction in tools}
    for direction, tool in tools.items():
        tool.setDirection(direction)
        tool.treeChanged.connect(
            lambda nodes, edges, d=direction: received[d].append((nodes, edges))
        )

    def click(direction):
        tool = tools[direction]
        received[direction].clear()
        pixel = tool.canvas.getCoordinateTransform().transform(points[direction])
        event = SimpleNamespace(pos=lambda: QPoint(round(pixel.x()), round(pixel.y())))
        try:
            tool.leftClicked(event)
        finally:
            # The current production tool leaves an override cursor on exceptions.
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        assert len(received[direction]) == 1, (warmed, direction, received)
        nodes, edges = received[direction][0]
        assert {n["objId"] for n in nodes} == {from_id, to_id}
        assert [e[2]["baseFeature"] for e in edges] == [reach_id]

    messages = []
    manager.message_emitted.connect(lambda *args: messages.append(args))
    plugin = SimpleNamespace(
        network_analyzer=manager,
        iface=SimpleNamespace(messageBar=lambda: SimpleNamespace(
            pushMessage=lambda *args, **kwargs: pytest.fail(str((args, kwargs)))
        )),
    )
    plugin._check_layers_in_edit_mode = (
        lambda: TeksiWastewaterPlugin._check_layers_in_edit_mode(plugin)
    )
    action = QAction("SQL")
    action.triggered.connect(
        lambda: TeksiWastewaterPlugin.refreshNetworkTopologyActionClicked(plugin)
    )

    before = _assert_consistent(manager, node, edge)
    for direction in warmed:
        click(direction)
    old_snappers = {d: tools[d].snapper for d in warmed}

    # First refresh reproduces each original warm/cold combination. Repeat
    # without editing data, after both tools have been used.
    for _ in range(3):
        messages.clear()
        action.trigger()
        app.processEvents()
        assert len(messages) == 2 and all(m[0] == "Success" for m in messages), messages
        after = _assert_consistent(manager, node, edge)
        assert set(before) == set(after)
        assert set(before.values()).isdisjoint(after.values())
        for direction in tools:
            click(direction)
        for direction, snapper in old_snappers.items():
            assert tools[direction].snapper is snapper
        old_snappers = {d: tool.snapper for d, tool in tools.items()}
        before = after
