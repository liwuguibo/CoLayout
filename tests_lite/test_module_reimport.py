"""Behavioral and Qt UI tests for single-region in-place re-import and single-instance re-import."""

from __future__ import annotations

from copy import deepcopy
import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from colayout_lite.adapter import Adapter
from colayout_lite.circuit.models import Terminal
from colayout_lite.document import save_document
from colayout_lite.editor import Editor, projected
from colayout_lite.model import LiteError, Placement, Shape, Workspace
from colayout_lite.regions.actions import RegionActions
from colayout_lite.studio_window import StudioWindow
from tests_lite.test_cooperative_sync import (
    FakeCoopNative,
    _coop_profile,
    _initial_snapshot_and_context,
    _rect_obj,
)


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def _make_adapter(tmp_path, snapshot, prof, circuit, connectivity):
    native = FakeCoopNative(tmp_path, snapshot, prof, circuit, connectivity)
    adapter = Adapter(native)

    def fake_read(library, cell):
        assert (library, cell) == (native.current.library, native.current.cell)
        return native.current, native.profile

    def fake_read_pair(library, cell, *, schematic=None):
        assert (library, cell) == (native.current.library, native.current.cell)
        conn = native.connectivity.model_copy(
            update={'source': native.connectivity.source.model_copy(update={'counter': native.current.counter})}
        )
        return native.current, native.profile, native.circuit, conn

    native.read_pair = lambda lib, cell, schematic=None: None
    adapter.read = fake_read
    adapter.read_pair = fake_read_pair
    return adapter, native


def _setup_two_regions(tmp_path):
    prof = _coop_profile()
    snap, circuit, connectivity = _initial_snapshot_and_context(prof)
    adapter, native = _make_adapter(tmp_path, snap, prof, circuit, connectivity)
    w = Workspace(
        baseline=snap,
        circuit=circuit,
        layout_connectivity=connectivity,
        profile_id=prof.id,
        connection_config=str(native.config_path),
    )
    editor = Editor(w, prof)
    actions = RegionActions(editor)
    r_a = actions.create((0, 0, 5000, 5000), name='MOD_A')
    r_b = actions.create((12000, 0, 17000, 5000), name='MOD_B')
    return prof, adapter, native, editor, r_a, r_b


def test_reimport_region_resets_target_in_place_and_preserves_other_region_drafts(tmp_path):
    prof, adapter, native, editor, r_a, r_b = _setup_two_regions(tmp_path)

    # Local drafts in both MOD_A and MOD_B.
    editor.scope_id = r_a
    draft_a = editor.create(Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((200, 200), (800, 800)), net_intent='NET_M_A'))
    editor.place('inst-M_A', (1200, 1200), 'R0')
    editor.scope_id = r_b
    draft_b = editor.create(Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((12200, 200), (12800, 800)), net_intent='NET_M_B'))

    # Virtuoso edits inside MOD_A: move inst-M_A, add a new rect, and change M_A's net.
    v_objs = dict(native.current.objects)
    v_objs['inst-M_A'] = v_objs['inst-M_A'].model_copy(
        update={'placement': Placement(origin=(1500, 1500)), 'bbox': ((1500, 1500), (3500, 3500))}
    )
    v_objs['v_new_a'] = _rect_obj('v_new_a', 3600, 200, 4400, 800, net='NET_M_A_NEW', name='V_NEW_A')
    native.current = native.current.model_copy(update={'counter': '2', 'objects': v_objs})

    new_terms = {'S': Terminal(name='S', net='NET_M_A_NEW', members={'S': 'NET_M_A_NEW'})}
    new_phys = dict(native.connectivity.instances)
    new_phys['inst-M_A'] = new_phys['inst-M_A'].model_copy(update={'terminals': new_terms})
    native.connectivity = native.connectivity.model_copy(update={'instances': new_phys})
    new_logical = dict(native.circuit.instances)
    new_logical['M_A'] = new_logical['M_A'].model_copy(update={'terminals': new_terms})
    new_ports = dict(native.circuit.ports)
    new_ports['P_A'] = Terminal(name='P_A', net='NET_M_A_NEW')
    native.circuit = native.circuit.model_copy(update={'instances': new_logical, 'ports': new_ports})

    merged, _ = adapter.reimport_region(editor.w, r_a)

    # Target region frame preserved; its local draft discarded and Virtuoso state adopted.
    assert r_a in merged.local_data.regions
    reg_a = merged.local_data.regions[r_a]
    assert reg_a.name == 'MOD_A' and reg_a.bbox == ((0, 0), (5000, 5000))
    assert 'v_new_a' in reg_a.object_uids and 'inst-M_A' in reg_a.object_uids
    assert draft_a not in reg_a.object_uids
    objs = projected(merged)
    assert draft_a not in objs
    assert objs['inst-M_A'].placement == Placement(origin=(1500, 1500))
    assert {p.net for p in reg_a.pins.values()} == {'NET_M_A_NEW'}

    # Non-target region MOD_B draft and pins remain untouched.
    assert draft_b in objs
    assert draft_b in merged.local_data.regions[r_b].object_uids
    assert any(op.uid == draft_b for op in merged.operations)
    assert not any(op.uid == draft_a for op in merged.operations)
    assert merged.last_result['status'] == 'region_reimported'


def test_reimport_region_still_blocks_virtuoso_intrusion_in_other_region(tmp_path):
    _, adapter, native, editor, r_a, r_b = _setup_two_regions(tmp_path)

    v_objs = dict(native.current.objects)
    v_objs['v_in_a'] = _rect_obj('v_in_a', 3600, 200, 4400, 800, net='NET_M_A')
    v_objs['v_in_b'] = _rect_obj('v_in_b', 15600, 200, 16400, 800, net='NET_M_B')
    native.current = native.current.model_copy(update={'counter': '2', 'objects': v_objs})

    with pytest.raises(LiteError) as exc:
        adapter.reimport_region(editor.w, r_a)
    assert exc.value.code == 'VIRTUOSO_EDIT_IN_REGION'
    assert all(row['region_id'] == r_b for row in exc.value.details['intrusions'])


def test_reimport_region_rejects_straddling_object_with_region_cuts_objects(tmp_path):
    _, adapter, native, editor, r_a, _ = _setup_two_regions(tmp_path)

    v_objs = dict(native.current.objects)
    v_objs['v_straddle'] = _rect_obj('v_straddle', 4500, 1000, 6000, 2000, net='NET_M_A')
    native.current = native.current.model_copy(update={'counter': '2', 'objects': v_objs})

    with pytest.raises(LiteError) as exc:
        adapter.reimport_region(editor.w, r_a)
    assert exc.value.code == 'REGION_CUTS_OBJECTS'
    assert 'v_straddle' in exc.value.details['uids']


def test_reimport_instance_updates_single_module_and_retains_unchanged_display_cache(tmp_path):
    prof = _coop_profile()
    snap, circuit, connectivity = _initial_snapshot_and_context(prof)

    # Give M_A and M_B distinct master keys and cached expanded display nodes.
    objs = dict(snap.objects)
    objs['inst-M_A'] = objs['inst-M_A'].model_copy(
        update={'attributes': {**objs['inst-M_A'].attributes, 'master_key': 'mod_a'}}
    )
    objs['inst-M_B'] = objs['inst-M_B'].model_copy(
        update={'attributes': {**objs['inst-M_B'].attributes, 'master_key': 'mod_b'}}
    )
    display = deepcopy(snap.display)
    display['nodes']['mod_a'] = ['mod_a', 'LIB', 'mod_a', 'layout', '1000', None, [], [], [], [['old_a']], []]
    display['nodes']['mod_b'] = ['mod_b', 'LIB', 'mod_b', 'layout', '1000', None, [], [], [], [['cached_b']], []]
    display['expanded_roots'] = ['mod_a', 'mod_b']
    snap = snap.model_copy(
        update={
            'objects': objs,
            'display': display,
            'dependencies': [['mod_a', 'v1'], ['mod_b', 'v1']],
            'dependency_scheme': 'geometry',
            'dependency_digest': 'dep-v1',
        }
    )

    adapter, native = _make_adapter(tmp_path, snap, prof, circuit, connectivity)
    w = Workspace(
        baseline=snap,
        circuit=circuit,
        layout_connectivity=connectivity,
        profile_id=prof.id,
        connection_config=str(native.config_path),
    )
    editor = Editor(w, prof)
    actions = RegionActions(editor)
    r_a = actions.create((0, 0, 5000, 5000), name='MOD_A')
    r_b = actions.create((12000, 0, 17000, 5000), name='MOD_B')

    # Local placement draft on inst-M_A and unrelated draft in MOD_B.
    editor.scope_id = r_a
    editor.place('inst-M_A', (1100, 1100), 'R0')
    editor.scope_id = r_b
    draft_b = editor.create(Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((12200, 200), (12800, 800)), net_intent='NET_M_B'))

    # In Virtuoso, mod_a's internal layout (dependencies) and inst-M_A's placement changed; mod_b unchanged.
    v_objs = dict(native.current.objects)
    v_objs['inst-M_A'] = v_objs['inst-M_A'].model_copy(
        update={'placement': Placement(origin=(1400, 1400)), 'bbox': ((1400, 1400), (3400, 3400))}
    )
    v_display = deepcopy(native.current.display)
    v_display['nodes']['mod_a'] = ['mod_a', 'LIB', 'mod_a', 'layout', '1000', None, [], [], [], [['fresh_a']], []]
    v_display['nodes']['mod_b'] = ['mod_b', 'LIB', 'mod_b', 'layout', '1000', None, [], [], [], [['collapsed_b']], []]
    v_display['expanded_roots'] = []
    native.current = native.current.model_copy(
        update={
            'counter': '2',
            'objects': v_objs,
            'display': v_display,
            'dependencies': [['mod_a', 'v2'], ['mod_b', 'v1']],
            'dependency_digest': 'dep-v2',
        }
    )

    merged, _ = adapter.reimport_instance(editor.w, 'inst-M_A')

    assert merged.last_result['status'] == 'instance_reimported'
    assert merged.last_result['instance_uid'] == 'inst-M_A'
    # inst-M_A takes Virtuoso's latest placement and fresh display node.
    assert projected(merged)['inst-M_A'].placement == Placement(origin=(1400, 1400))
    assert merged.baseline.display['nodes']['mod_a'][9] == [['fresh_a']]
    # Unchanged mod_b keeps its cached expanded display node.
    assert 'mod_b' in merged.baseline.display.get('expanded_roots', [])
    assert merged.baseline.display['nodes']['mod_b'][9] == [['cached_b']]
    # Unrelated draft in MOD_B is preserved.
    assert draft_b in projected(merged)
    assert any(op.uid == draft_b for op in merged.operations)


def test_reimport_instance_rejects_non_instance_shape(tmp_path):
    _, adapter, _, editor, _, _ = _setup_two_regions(tmp_path)
    with pytest.raises(LiteError) as exc:
        adapter.reimport_instance(editor.w, 'ext_keep')
    assert exc.value.code == 'EXPECTED_NATIVE_INSTANCE'


def test_qt_ui_reimport_region_and_instance_respect_agent_leases_and_update_window(qapp, tmp_path):
    prof, adapter, native, editor, r_a, r_b = _setup_two_regions(tmp_path)

    # Add drafts in both regions before installing into StudioWindow.
    editor.scope_id = r_a
    draft_a = editor.create(Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((200, 200), (800, 800)), net_intent='NET_M_A'))
    editor.scope_id = r_b
    draft_b = editor.create(Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((12200, 200), (12800, 800)), net_intent='NET_M_B'))

    doc_path = tmp_path / 'reimport.colayout.json'
    save_document(doc_path, editor.w, prof)
    window = StudioWindow(doc_path)
    window.native = lambda: adapter
    window.install(editor.w, prof)
    window.region_panel.selected_id = r_a
    window.human.select(r_a)
    window.region_panel.refresh()

    # While an Agent holds a lease on MOD_A, region and owned-instance re-import must be disabled.
    lease = window.editor.work_sessions.start(
        r_a, 'agent-test', expected_revision=window.editor.w.revision
    )
    window.region_panel.refresh()
    window.studio.commands.refresh()
    assert not window.region_panel.reimport_button.isEnabled()
    assert not window.studio.commands.actions['reimport_region'].isEnabled()

    window.editor.work_sessions.release(lease.id)
    window.region_panel.refresh()
    window.studio.commands.refresh()
    assert window.region_panel.reimport_button.isEnabled()
    assert window.studio.commands.actions['reimport_region'].isEnabled()

    # Virtuoso updates inst-M_A; run reimport_region via SyncController + QEventLoop.
    v_objs = dict(native.current.objects)
    v_objs['inst-M_A'] = v_objs['inst-M_A'].model_copy(
        update={'placement': Placement(origin=(1600, 1600)), 'bbox': ((1600, 1600), (3600, 3600))}
    )
    native.current = native.current.model_copy(update={'counter': '2', 'objects': v_objs})

    def wait_idle():
        loop = QEventLoop()
        timer = QTimer()
        timer.setInterval(20)
        timer.timeout.connect(lambda: loop.quit() if not window.busy else None)
        timer.start()
        QTimer.singleShot(5000, loop.quit)
        loop.exec()
        timer.stop()

    window.communication.reimport_region(r_a, confirm=False)
    wait_idle()
    assert not window.busy
    objs = projected(window.editor.w)
    assert draft_a not in objs
    assert draft_b in objs
    assert objs['inst-M_A'].placement == Placement(origin=(1600, 1600))
    assert '原地重置并重导操作区' in window.status.text()

    # Now Virtuoso updates inst-M_B; run reimport_instance via SyncController + QEventLoop.
    v_objs2 = dict(native.current.objects)
    v_objs2['inst-M_B'] = v_objs2['inst-M_B'].model_copy(
        update={'placement': Placement(origin=(13400, 1400)), 'bbox': ((13400, 1400), (15400, 3400))}
    )
    native.current = native.current.model_copy(update={'counter': '3', 'objects': v_objs2})

    window.communication.reimport_instance('inst-M_B', confirm=False)
    wait_idle()
    assert not window.busy
    objs2 = projected(window.editor.w)
    assert objs2['inst-M_B'].placement == Placement(origin=(13400, 1400))
    assert draft_b in objs2
    assert '重新导入原生实例' in window.status.text()

    window.close()


def test_tool_popover_uses_embedded_overlay_on_wayland(qapp, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMainWindow, QWidget, QPushButton
    from colayout_lite import tool_popover

    class _DummyCanvas:
        def __init__(self, parent):
            self._vp = QWidget(parent)
            self._vp.resize(400, 300)
            self.region_select = False

        def viewport(self):
            return self._vp

    win = QMainWindow()
    win.resize(800, 600)
    win.canvas = _DummyCanvas(win)
    btn = QPushButton('Wire', win)
    btn.setGeometry(40, 20, 60, 28)

    monkeypatch.setattr(tool_popover, '_is_wayland', lambda: True)
    pop = tool_popover.ToolPopover(win, '画线', QWidget(), lambda: None)
    assert pop._embedded is True
    assert not pop.isWindow()
    pop.show_near(btn)
    assert not pop.isHidden() and pop.isVisibleTo(win)
    assert 0 <= pop.x() <= win.width() - pop.width()
    assert 0 <= pop.y() <= win.height() - pop.height()
    pop.hide()
    win.close()
