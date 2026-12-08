"""Physical geometry exemption and unconditional human region dissolution."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

from colayout_lite.agent_tools import child_regions as agent_child_regions
from colayout_lite.agent_tools.inspection import layout as inspect_layout
from colayout_lite.agent_tools.region_edits import apply_operation
from colayout_lite.agent_tools.contract import Operation as AgentOperation
from colayout_lite.circuit.models import (
    CircuitContext,
    LayoutConnectivity,
    LayoutInstance,
    NativeCheck,
    Terminal,
    ViewRef,
)
from colayout_lite.drc.blackboxes import server_scope
from colayout_lite.region_tools import can_human_dissolve, human_dissolve_region, human_set_exempt
from colayout_lite.document import load_document, save_document
from colayout_lite.drc.local import run as drc_run
from colayout_lite.drc.models import DrcProfile, Region as DrcRegion, Rule
from colayout_lite.cooperative_sync import (
    analyze_virtuoso_delta,
    rebase_workspace_onto_virtuoso,
)
from colayout_lite.editor import Editor, projected
from colayout_lite.frame_edit import FrameEdit
from colayout_lite.human_edit import HumanEdit
from colayout_lite.layout_helpers.service import execute as layout_execute
from colayout_lite.local_models import LocalData
from colayout_lite.model import LiteError, Object, Operation, Placement, Shape, Snapshot, Workspace
from colayout_lite.regions.actions import RegionActions
from colayout_lite.regions.exempt_dialog import ExemptObjectsDialog
from colayout_lite.regions.import_ownership import assign_unowned
from colayout_lite.model import MultipartPath
from colayout_lite.regions.models import OperationRegion, contains
from colayout_lite.regions.query import all_exempt_uids, owner_map, scope_exempt_uids
from colayout_lite.regions.constraints import validate_workspace
from colayout_lite.scope_state import fingerprint
from colayout_lite.studio_window import StudioWindow
from colayout_lite.technology import TechnologyProfile
from colayout_lite.view_scope import visible_geometry
from colayout_lite.workspace_storage import WorkspaceStorage

from tests_lite.test_kernel import profile


@pytest.fixture
def ex(profile):
    """Editor with a parent region holding one object of every physical kind."""
    e = _make_editor(profile)
    a = RegionActions(e)
    uids = {}
    uids['rect'] = e.create(
        Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((22000, 1000), (24000, 3000)), net_intent='N')
    )
    uids['polygon'] = e.create(
        Shape(kind='polygon', lpp=('wire_a', 'drawing'), points=((22000, 3500), (23500, 3500), (23500, 4500)), net_intent='N')
    )
    uids['path'] = e.create(
        Shape(kind='path', lpp=('wire_a', 'drawing'), points=((22000, 5000), (24000, 5000)), width=200, net_intent='X')
    )
    uids['pathSeg'] = e.create(
        Shape(kind='pathSeg', lpp=('wire_a', 'drawing'), points=((22000, 6000), (23000, 7000)),
              width=200, width_basis='oa_diagonal', net_intent='X')
    )
    uids['stdVia'] = e.create(
        Shape(kind='stdVia', origin=(23500, 6500), via_definition='JOIN', net_intent='X')
    )
    base = dict(e.w.baseline.objects)
    base['inst1'] = Object(uid='inst1', native_id='i1', kind='inst',
        bbox=((22000, 7500), (24000, 9500)), placement=Placement(origin=(22000, 7500)), attributes={'name': 'inst1'})
    base['mosaic1'] = Object(uid='mosaic1', native_id='m1', kind='mosaic',
        bbox=((22000, 10000), (23500, 12000)), placement=Placement(origin=(22000, 10000)), attributes={'name': 'mosaic1'})
    base['mpp1'] = Object(uid='mpp1', native_id='m2', kind='mpp',
        bbox=((23600, 10000), (24600, 12000)), placement=Placement(origin=(23600, 10000)), attributes={'name': 'mpp1'},
        mpp=MultipartPath(master=Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (1000, 2000)))))
    e.w = e.w.model_copy(update={'baseline': e.w.baseline.model_copy(update={'objects': base})})
    parent = a.create((21000, 0, 25000, 13000), 'parent')
    e.scope_id = parent
    return e, parent, uids


def _make_editor(profile):
    source = ViewRef(library='L', cell='C', view='schematic', session='s', counter='1')
    reference = CircuitContext(source=source, pair_id='pair', instances={}, ports={},
                               bindings=(), native_check=NativeCheck(report='synthetic fixture'))
    connectivity = LayoutConnectivity(source=source.model_copy(update={'view': 'layout'}),
                                      pair_id='pair', instances={}, ports={})
    snap = Snapshot(library='L', cell='C', library_path='/test/L', session='s', counter='1',
                    dirty=False, dbu_per_micron=profile.dbu_per_micron, grid=profile.grid,
                    objects={}, technology_fingerprint=profile.native_fingerprint)
    return Editor(Workspace(baseline=snap, profile_id=profile.id,
                            circuit=reference, layout_connectivity=connectivity), profile)


def test_region_model_rejects_owned_and_exempt_overlap(profile):
    r = OperationRegion(id='r', name='r', bbox=((0, 0), (1000, 1000)),
                        object_uids=('a',), exempt_uids=('a',))
    with pytest.raises(ValueError, match='both owned and exempt'):
        LocalData(regions={'r': r})


def test_local_data_rejects_duplicate_exempt_uids(profile):
    with pytest.raises(ValueError, match='Duplicate workspace exempt UID'):
        LocalData(exempt_uids=('a', 'a'))


def test_all_physical_kinds_can_be_exempted(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    for uid in uids.values():
        a.set_exempt([uid], exempt=True)
        assert uid in e.w.local_data.regions[parent].exempt_uids
        assert uid not in e.w.local_data.regions[parent].object_uids
        assert uid in e.w.local_data.exempt_uids


def test_create_region_with_explicit_exempt_uids_avoids_cuts(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    wire = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'),
                          bbox=((21200, 3050), (24800, 3150)), net_intent=None))
    with pytest.raises(LiteError, match='REGION_CUTS_OBJECTS'):
        a.create((21000, 3000, 23000, 3200), 'child', parent_id=parent)
    child = a.create((21000, 3000, 23000, 3200), 'child', parent_id=parent, exempt_uids=[wire])
    assert wire in e.w.local_data.regions[child].exempt_uids
    assert wire not in e.w.local_data.regions[child].object_uids
    assert wire in e.w.local_data.exempt_uids


def test_exempt_object_can_be_shared_by_sibling_regions(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    wire = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'),
                          bbox=((21500, 12500), (24500, 12600)), net_intent=None))
    left = a.create((21000, 12400, 23000, 12900), 'left', parent_id=parent, exempt_uids=[wire])
    right = a.create((23000, 12400, 25000, 12900), 'right', parent_id=parent, exempt_uids=[wire])
    a.set_exempt([wire], exempt=True)
    assert wire in e.w.local_data.regions[left].exempt_uids
    assert wire in e.w.local_data.regions[right].exempt_uids
    assert wire in e.w.local_data.exempt_uids
    assert wire not in e.w.local_data.regions[parent].object_uids


def test_assign_unowned_skips_exempt_objects(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    a.set_exempt([uids['rect']], exempt=True)
    candidate, assigned = assign_unowned(e.w, e.profile, [uids['rect']])
    assert not assigned


def test_scope_exempt_uids_uses_ancestor_exemptions(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    a.set_exempt([uids['rect']], exempt=True)
    assert uids['rect'] in scope_exempt_uids(e.w, e.profile, child)


def test_visible_geometry_includes_exempt_context(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    a.set_exempt([uids['rect']], exempt=True)
    view, visible, context = visible_geometry(e.w, e.profile, child)
    assert uids['rect'] in context
    assert uids['rect'] in visible


def test_fingerprint_includes_exempt_objects(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    a.update_details(parent, 'parent', '', ())
    a.set_exempt([uids['rect']], exempt=True)
    fp1 = fingerprint(e.w, parent)
    rect_obj = projected(e.w)[uids['rect']]
    updated_rect = rect_obj.model_copy(
        update={'shape': rect_obj.shape.model_copy(update={'bbox': ((22000, 1000), (24100, 3000))})}
    )
    e.w = e.w.model_copy(update={
        'baseline': e.w.baseline.model_copy(update={'objects': {**e.w.baseline.objects, uids['rect']: updated_rect}}),
        'operations': tuple(o for o in e.w.operations if o.uid != uids['rect']),
    })
    fp2 = fingerprint(e.w, parent)
    assert fp1 != fp2


def test_agent_editor_blocks_exempt_deletes(ex):
    e, parent, uids = ex
    RegionActions(e).set_exempt([uids['rect']], exempt=True)
    ws = e.work_sessions
    sess = ws.start(parent, 'agent', expected_revision=e.w.revision)
    with ws.actor(sess.id, expected_revision=e.w.revision, expected_pose_revision=0):
        with pytest.raises(LiteError, match='EXEMPT_OBJECT_READ_ONLY'):
            e.delete(uids['rect'])
    ws.finish(sess.id)


def test_agent_set_exempt_is_rejected(ex):
    e, parent, uids = ex
    ws = e.work_sessions
    sess = ws.start(parent, 'agent', expected_revision=e.w.revision)
    with ws.actor(sess.id, expected_revision=e.w.revision, expected_pose_revision=0):
        with pytest.raises(LiteError, match='EXEMPT_OBJECT_READ_ONLY'):
            RegionActions(e).set_exempt([uids['rect']], exempt=True)
    ws.finish(sess.id)


def test_human_delete_of_exempt_object_is_rejected(ex):
    e, parent, uids = ex
    RegionActions(e).set_exempt([uids['rect']], exempt=True)
    with pytest.raises(LiteError, match='LOCAL_OBJECT_REFERENCED'):
        e.delete(uids['rect'])


def test_frame_resize_preserves_exempt_objects(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    # child contains the exempted inst1; pathSeg ends at ~7070 so start above 7200
    child = a.create((22000, 7200, 23500, 9500), 'child', parent_id=parent, exempt_uids=['inst1'])
    assert 'inst1' in e.w.local_data.regions[child].exempt_uids
    # expand east over the rest of the exempt inst1
    FrameEdit(e).resize(child, ((22000, 7200), (24200, 9500)))
    assert 'inst1' in e.w.local_data.regions[child].exempt_uids
    # also keep non-instance exempt shapes across resize (child overlaps mpp1 at x>=23600 without hitting mosaic1 at x<=23500)
    a.set_exempt(['mpp1'], exempt=True)
    FrameEdit(e).resize(child, ((23550, 7200), (24200, 10500)))
    assert 'mpp1' in e.w.local_data.regions[child].exempt_uids
    # expand north+west over the non-exempt mosaic1 -> blocked
    with pytest.raises(LiteError, match='RESIZE_OVERLAPS_OBJECT'):
        FrameEdit(e).resize(child, ((22000, 7200), (24200, 12500)))


def test_rigid_transform_blocked_when_region_has_exempt(ex):
    e, parent, uids = ex
    RegionActions(e).set_exempt([uids['rect']], exempt=True)
    e.scope_id = None
    with pytest.raises(LiteError, match='REGION_HAS_EXEMPT_OBJECTS'):
        HumanEdit(e).transform([parent], delta=(1000, 0))


def test_exempt_short_and_spacing_in_local_drc(profile):
    e = _make_editor(profile)
    a = RegionActions(e)
    # direct and exempt rectangles touch (gap = 0)
    direct = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (2000, 4000)), net_intent='N'))
    exempt = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2000, 0), (4000, 4000)), net_intent='X'))
    region = a.create((0, 0, 6000, 6000), 'r', exempt_uids=[exempt])
    drc_profile = DrcProfile(id='test', technology_fingerprint=profile.native_fingerprint,
                             rules=(Rule(id='sp', kind='spacing', layer='wire_a', value=1.0),))
    result = drc_run(e.w, profile, drc_profile, DrcRegion(bbox=((0, 0), (6000, 6000))), scope_id=region)
    assert any(m.rule_id == 'exempt.short' for m in result.markers)
    # same-net touching should not create exempt.short
    e2 = _make_editor(profile)
    a2 = RegionActions(e2)
    direct2 = e2.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (2000, 4000)), net_intent='N'))
    exempt2 = e2.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2000, 0), (4000, 4000)), net_intent='N'))
    region2 = a2.create((0, 0, 6000, 6000), 'r', exempt_uids=[exempt2])
    result2 = drc_run(e2.w, profile, drc_profile, DrcRegion(bbox=((0, 0), (6000, 6000))), scope_id=region2)
    assert not any(m.rule_id == 'exempt.short' for m in result2.markers)
    # spacing violation when separated by 0.5 um
    e3 = _make_editor(profile)
    a3 = RegionActions(e3)
    direct3 = e3.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (2000, 4000)), net_intent='N'))
    exempt3 = e3.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((3000, 0), (5000, 4000)), net_intent='X'))
    region3 = a3.create((0, 0, 6000, 6000), 'r', exempt_uids=[exempt3])
    result3 = drc_run(e3.w, profile, drc_profile, DrcRegion(bbox=((0, 0), (6000, 6000))), scope_id=region3)
    assert any(m.rule_id == 'sp' for m in result3.markers)


def test_pour_avoids_exempt_obstacles(profile):
    e = _make_editor(profile)
    a = RegionActions(e)
    target = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (2000, 2000)), net_intent='VSS'))
    obstacle = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((5000, 0), (7000, 2000)), net_intent='VDD'))
    region = a.create((0, 0, 10000, 10000), 'r', exempt_uids=[obstacle])
    e.scope_id = region
    result = layout_execute(e, 'create_pour', {
        'bounds_um': [0, 0, 5, 5], 'lpp': ['wire_a', 'drawing'], 'net_intent': 'VSS',
        'clearance': 1, 'targets': [target],
    })
    fill = unary_union([Polygon(projected(e.w)[u].shape.points) for u in result['created_uids']])
    assert fill.distance(box(5000, 0, 7000, 2000)) >= 2000 - 1e-6


def test_cooperative_sync_prunes_orphan_workspace_exempt_uids(profile):
    e = _make_editor(profile)
    a = RegionActions(e)
    e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2000, 2000), (4000, 4000)), net_intent='N'))
    orphan = Object(uid='orphan-wire', native_id='orphan-wire', kind='rect',
        shape=Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((20000, 0), (22000, 2000)), net_intent='ORPHAN'),
        bbox=((20000, 0), (22000, 2000)))
    e.w = e.w.model_copy(update={'baseline': e.w.baseline.model_copy(update={'objects': {**e.w.baseline.objects, 'orphan-wire': orphan}})})
    region = a.create((0, 0, 10000, 10000), 'r')
    e.w = e.w.model_copy(update={'local_data': e.w.local_data.model_copy(update={'exempt_uids': ('orphan-wire',)})})
    current = e.w.baseline.model_copy(update={'objects': {k: v for k, v in e.w.baseline.objects.items() if k != 'orphan-wire'}})
    rebased, _, _, _ = rebase_workspace_onto_virtuoso(e.w, current, e.profile)
    assert 'orphan-wire' not in rebased.local_data.exempt_uids


def test_cooperative_sync_detects_virtuoso_edit_in_region(profile):
    e = _make_editor(profile)
    a = RegionActions(e)
    e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (1500, 1500)), net_intent='N'))
    region = a.create((0, 0, 10000, 10000), 'r')
    e.scope_id = region
    obj = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2000, 2000), (4000, 4000)), net_intent='N'))
    base_objs = {**e.w.baseline.objects, obj: projected(e.w)[obj]}
    e.w = e.w.model_copy(update={'baseline': e.w.baseline.model_copy(update={'objects': base_objs}), 'operations': ()})
    modified = dict(e.w.baseline.objects)
    modified[obj] = modified[obj].model_copy(update={'shape': Shape(kind='rect', lpp=('wire_a', 'drawing'),
                                                                     bbox=((2000, 2000), (4500, 4500)), net_intent='N')})
    current = e.w.baseline.model_copy(update={'objects': modified})
    with pytest.raises(LiteError, match='VIRTUOSO_EDIT_IN_REGION'):
        analyze_virtuoso_delta(e.w, current, e.profile)


def test_dissolve_returns_objects_to_parent(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    before = e.w
    a.dissolve(child)
    assert child not in e.w.local_data.regions
    for uid in uids.values():
        assert uid in e.w.local_data.regions[parent].object_uids
    assert e.w.local_data.regions[parent].parent_id is None
    e.undo()
    assert child in e.w.local_data.regions


def test_dissolve_from_inside_scope_updates_scope(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    e.scope_id = child
    a.dissolve(child)
    assert e.scope_id == parent


def test_dissolve_preserves_conflict_state(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    e.w = e.w.model_copy(update={'state': 'conflict', 'last_result': {'error': 'x'}})
    a.dissolve(child)
    assert e.w.state == 'conflict'
    assert e.w.last_result == {'error': 'x'}


def test_dissolve_with_stale_interface_succeeds(profile):
    e = _make_editor(profile)
    ext_inst = Object(uid='ext1', native_id='e1', kind='inst',
        bbox=((20000, 0), (22000, 2000)), placement=Placement(origin=(20000, 0)), attributes={'name': 'ext1'})
    in_inst = Object(uid='in1', native_id='i1', kind='inst',
        bbox=((1000, 1000), (3000, 3000)), placement=Placement(origin=(1000, 1000)), attributes={'name': 'in1'})
    base = {**e.w.baseline.objects, 'ext1': ext_inst, 'in1': in_inst}
    conns = {
        'ext1': LayoutInstance(uid='ext1', name='ext1', master=('PDK', 'm', 'layout'),
            terminals={'A': Terminal(name='A', net='NET_SHARED', members={'A': 'NET_SHARED'})}, black_box=False),
        'in1': LayoutInstance(uid='in1', name='in1', master=('PDK', 'm', 'layout'),
            terminals={'A': Terminal(name='A', net='NET_SHARED', members={'A': 'NET_SHARED'})}, black_box=False),
    }
    e.w = e.w.model_copy(update={
        'baseline': e.w.baseline.model_copy(update={'objects': base}),
        'layout_connectivity': e.w.layout_connectivity.model_copy(update={'instances': conns}),
    })
    a = RegionActions(e)
    child = a.create((0, 0, 5000, 5000), 'child')
    assert e.w.local_data.regions[child].pins
    # wipe pins to make interface stale
    e.w = e.w.model_copy(update={'local_data': e.w.local_data.model_copy(update={
        'regions': {**e.w.local_data.regions, child: e.w.local_data.regions[child].model_copy(update={'pins': {}})}
    })})
    with pytest.raises(LiteError, match='REGION_INTERFACE_STALE'):
        validate_workspace(e.w, e.profile)
    a.dissolve(child)
    assert child not in e.w.local_data.regions


def test_dissolve_blocked_by_active_session_on_self(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    sess = e.work_sessions.start(child, 'agent', expected_revision=e.w.revision)
    try:
        with pytest.raises(LiteError, match='REGION_WORKING'):
            a.dissolve(child)
    finally:
        e.work_sessions.finish(sess.id)


def test_dissolve_blocked_by_active_session_on_parent(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    sess = e.work_sessions.start(parent, 'agent', expected_revision=e.w.revision)
    try:
        with pytest.raises(LiteError, match='REGION_WORKING'):
            a.dissolve(child)
    finally:
        e.work_sessions.finish(sess.id)


def test_dissolve_not_blocked_by_active_child_session(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    grand = a.create((21500, 1000, 24500, 3100), 'grand', parent_id=child)
    sess = e.work_sessions.start(grand, 'agent', expected_revision=e.w.revision)
    try:
        a.dissolve(child)
        assert child not in e.w.local_data.regions
        assert e.w.local_data.regions[grand].parent_id == parent
        assert e.work_sessions.for_region(grand) is not None
    finally:
        e.work_sessions.finish(sess.id)


def test_dissolve_not_blocked_by_sibling_session(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    left_w = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((21200, 12500), (22200, 12700)), net_intent='N'))
    right_w = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((23500, 12500), (24500, 12700)), net_intent='N'))
    left = a.create((21000, 12400, 23000, 12900), 'left', parent_id=parent)
    right = a.create((23000, 12400, 25000, 12900), 'right', parent_id=parent)
    assert left_w in e.w.local_data.regions[left].object_uids
    assert right_w in e.w.local_data.regions[right].object_uids
    sess = e.work_sessions.start(right, 'agent', expected_revision=e.w.revision)
    try:
        a.dissolve(left)
        assert left not in e.w.local_data.regions
    finally:
        e.work_sessions.finish(sess.id)


def test_dissolve_cleans_dead_exempt_references(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    a.set_exempt([uids['rect']], exempt=True)
    # simulate Virtuoso deleting the object while leaving stale exemption marks
    filtered_ops = tuple(o for o in e.w.operations if o.uid != uids['rect'])
    filtered_base = {k: v for k, v in e.w.baseline.objects.items() if k != uids['rect']}
    e.w = e.w.model_copy(update={
        'baseline': e.w.baseline.model_copy(update={'objects': filtered_base}),
        'operations': filtered_ops,
    })
    assert uids['rect'] in e.w.local_data.exempt_uids
    assert uids['rect'] in e.w.local_data.regions[child].exempt_uids
    a.dissolve(child)
    assert uids['rect'] not in e.w.local_data.exempt_uids
    assert all(uids['rect'] not in r.exempt_uids for r in e.w.local_data.regions.values())


def test_document_roundtrip_preserves_exempt_uids(ex, tmp_path):
    e, parent, uids = ex
    RegionActions(e).set_exempt([uids['rect']], exempt=True)
    path = tmp_path / 'exempt.colayout.json'
    save_document(path, e.w, e.profile)
    loaded, p = load_document(path)
    assert loaded.local_data == e.w.local_data
    assert p == e.profile


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def _make_studio_window(tmp_path, profile):
    e = _make_editor(profile)
    a = RegionActions(e)
    root = [None] * 12
    root[4] = 1
    root[5] = [[0, 0], [20000, 20000]]
    root[9] = []
    root[10] = []
    root[11] = []
    def style_row(layer, packet_name, priority, material, rgb):
        color = ['display', packet_name, *rgb]
        packet = ['display', packet_name, 'blank', 'solid', packet_name, packet_name, 'solid']
        return [
            f'{layer}/drawing',
            [[layer, 'drawing'], packet_name, priority, True, material, packet, color, color, None, None],
        ]
    styles = [
        style_row('wire_a', 'pa', 10, 'metal', [80, 170, 240]),
        style_row('wire_b', 'pb', 20, 'metal', [240, 140, 80]),
        style_row('cut', 'pc', 15, 'cut', [230, 220, 90]),
    ]
    display = {'version': 'colayout-display-0.1', 'root': 'root', 'nodes': {'root': root}, 'styles': styles}
    e.w = e.w.model_copy(update={'baseline': e.w.baseline.model_copy(update={'display': display})})
    wire = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2000, 2000), (8000, 8000)), net_intent='N'))
    cut = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((5000, 2000), (11000, 8000)), net_intent='N'))
    region = a.create((0, 0, 14000, 10000), 'amp')
    doc = tmp_path / 'ui.colayout.json'
    save_document(doc, e.w, e.profile)
    storage = WorkspaceStorage(tmp_path / 'runtime')
    win = StudioWindow(doc, shortcut_path=tmp_path / 'shortcuts.json', storage=storage)
    win.show()
    QApplication.processEvents()
    return win, wire, cut, region


def _scene_to_viewport(win, x_dbu, y_dbu):
    return win.canvas.mapFromScene(QPointF(x_dbu, -y_dbu))


def test_exempt_objects_dialog_returns_checked_uids(app, ex):
    e, parent, uids = ex
    objects = projected(e.w)
    dlg = ExemptObjectsDialog(None, [uids['rect']], [uids['polygon']], objects, e.profile)
    assert set(dlg.checked_uids()) == {uids['rect']}
    dlg._check_all()
    assert set(dlg.checked_uids()) == {uids['rect'], uids['polygon']}
    dlg._check_none()
    assert dlg.checked_uids() == []


def test_marquee_batch_exempt_via_ui(app, tmp_path, profile):
    win, wire, cut, region = _make_studio_window(tmp_path, profile)
    try:
        from colayout_lite.region_tools import human_set_exempt
        win.region_panel._set_scope(region)
        win.fit()
        QApplication.processEvents()
        # marquee across both rectangles
        p0 = QPointF(_scene_to_viewport(win, 1000, 9000))
        p1 = QPointF(_scene_to_viewport(win, 12000, 1000))
        press = QMouseEvent(QEvent.Type.MouseButtonPress, p0, p0,
                            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        assert win.selection_ui.begin(press)
        win.selection_ui._update_preview(p1)
        selected = set(win.selection_ui.ids())
        win.selection_ui.cancel()
        assert wire in selected and cut in selected
        # set exempt via the shared helper
        win.selection_ui.set_ids(list(selected))
        human_set_exempt(win, add=True)
        assert wire in win.editor.w.local_data.exempt_uids
        assert cut in win.editor.w.local_data.exempt_uids
    finally:
        win.close()


def test_studio_dissolve_from_inside_scope(app, tmp_path, profile):
    win, wire, cut, region = _make_studio_window(tmp_path, profile)
    try:
        win.region_panel._set_scope(region)
        QApplication.processEvents()
        assert win.editor.scope_id == region
        from colayout_lite.region_tools import can_human_dissolve, human_dissolve_region
        assert can_human_dissolve(win, region)
        human_dissolve_region(win, region)
        assert region not in win.editor.w.local_data.regions
        assert win.editor.scope_id is None
    finally:
        win.close()


def test_studio_hierarchy_dissolve_action(app, tmp_path, profile):
    win, wire, cut, region = _make_studio_window(tmp_path, profile)
    try:
        win.selection_ui.set_ids([region])
        QApplication.processEvents()
        action = win.studio.commands.actions['dissolve']
        assert action.isEnabled()
        action.trigger()
        QApplication.processEvents()
        assert region not in win.editor.w.local_data.regions
    finally:
        win.close()


def test_agent_inspect_edit_and_server_drc_exempt_contracts(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    rect_uid = uids['rect']
    a.set_exempt([rect_uid], exempt=True)
    # Mark inst1 as black_box and exempt it at parent level
    conn = e.w.layout_connectivity
    inst1_bb = LayoutInstance(uid='inst1', name='inst1', master=('PDK', 'bb', 'layout'), terminals={}, black_box=True)
    e.w = e.w.model_copy(update={'layout_connectivity': conn.model_copy(update={'instances': {**conn.instances, 'inst1': inst1_bb}})})
    a.set_exempt(['inst1'], exempt=True)

    # inspect_region(kind='layout') exposes exempt_objects as read-only context
    payload = inspect_layout(e.w, e.profile, child)
    assert rect_uid in payload['exempt_uids']
    ex_row = next(r for r in payload['exempt_objects'] if r['uid'] == rect_uid)
    assert ex_row['exempt'] is True and ex_row['actions'] == []
    by_uid = inspect_layout(e.w, e.profile, child, uids=[rect_uid])
    assert [r['uid'] for r in by_uid['exempt_objects']] == [rect_uid]

    # server_scope excludes exempted black_box instance overlapping parent
    windows, sc = server_scope(e.w, e.profile, DrcRegion(bbox=((21000, 0), (25000, 13000))), scope_id=parent)
    assert 'inst1' in sc['native_instance_ids'] and windows

    # Agent edit_region rejects edits/transforms/windows on exempt objects
    sess = e.work_sessions.start(parent, 'agent', expected_revision=e.w.revision)
    try:
        with e.work_sessions.actor(sess.id, expected_revision=e.w.revision, expected_pose_revision=0):
            for op in (
                AgentOperation(action='edit_rect', uid=rect_uid, params={'bbox': ((22000, 1000), (24200, 3000))}),
                AgentOperation(action='transform', params={'uids': ['inst1'], 'delta': [1, 0]}),
                AgentOperation(action='delete', uid=rect_uid, params={}),
                AgentOperation(action='set_native_blocked_layers', uid='inst1', params={'layers': ['wire_a']}),
                AgentOperation(action='create_native_routing_window', uid='inst1', params={'bounds_um': [11, 3.8, 12, 4.7], 'layers': ['wire_a']}),
            ):
                with pytest.raises(LiteError, match='EXEMPT_OBJECT_READ_ONLY'):
                    apply_operation(e, parent, op)
    finally:
        e.work_sessions.finish(sess.id)


def test_local_drc_allows_same_net_pin_on_exempt_instance_but_flags_other_net(profile):
    e = _make_editor(profile)
    pin_row = {
        'instance_uid': 'inst1', 'terminal': 'A', 'kind': 'rect',
        'lpp': ['wire_a', 'drawing'], 'local_bbox': [[1000, 1000], [2000, 2000]], 'transform': [1, 0, 0, 1, 0, 0],
    }
    inst = Object(uid='inst1', native_id='inst1', kind='inst', bbox=((0, 0), (3000, 3000)),
        placement=Placement(origin=(0, 0)), attributes={'name': 'inst1', 'master_key': 'inst_m'})
    figures = [['pin', 'pin', False, None, 'rect', 'wire_a/drawing', [[1000, 1000], [2000, 2000]], []]]
    styles = [[r['layer'] + '/drawing', [[r['layer'], 'drawing'], None, 1, True, r['material'], None, None, None, None, None]]
              for r in profile.layers if r['purpose'] == 'drawing']
    nodes = {
        'inst_m': ['inst_m', 'L', 'm', 'layout', str(profile.dbu_per_micron), [[0, 0], [3000, 3000]], [], [],
                   [['A', 'inputOutput', 'native', []]], figures, [], [['child_count', 0]]],
        'root': ['root', 'L', 'C', 'layout', str(profile.dbu_per_micron), [[0, 0], [5000, 5000]], [], [], [], [],
                 [['inst1', 'inst_m', 'inst', [0, 0], 'R0', '1']]],
    }
    base = e.w.baseline.model_copy(update={
        'objects': {'inst1': inst},
        'pins': [pin_row],
        'display': {'version': 'colayout-display-0.1', 'root': 'root', 'nodes': nodes, 'styles': styles, 'unsupported': []},
    })
    conn = e.w.layout_connectivity.model_copy(update={
        'instances': {'inst1': LayoutInstance(uid='inst1', name='inst1', master=('L', 'm', 'layout'),
            terminals={'A': Terminal(name='A', net='N', members={'A': 'N'})}, black_box=False)}
    })
    e.w = e.w.model_copy(update={'baseline': base, 'layout_connectivity': conn})
    wire_good = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (2000, 2000)), net_intent='N'))
    wire_bad = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (2000, 2000)), net_intent='OTHER'))
    r = RegionActions(e).create((0, 0, 5000, 5000), 'r', exempt_uids=['inst1'])
    drc_p = DrcProfile(id='t', technology_fingerprint=profile.native_fingerprint, rules=())
    res_all = drc_run(e.w, profile, drc_p, DrcRegion(bbox=((0, 0), (5000, 5000))), scope_id=r)
    assert any(m.rule_id == 'exempt.short' and m.details['direct_owner'] == wire_bad for m in res_all.markers)
    assert not any(m.rule_id == 'exempt.short' and m.details['direct_owner'] == wire_good for m in res_all.markers)


def test_inspector_exempt_box_drawn_dialog_and_conflict_dissolve_ui(app, tmp_path, profile, monkeypatch):
    win, wire, cut, region = _make_studio_window(tmp_path, profile)
    try:
        # 1. StudioInspector exempt_box visible & functional for single AND marquee multi-selection
        win.studio.set_panel_visible('inspector', True)
        win.region_panel._set_scope(region)
        QApplication.processEvents()
        win.selection_ui.set_ids([wire, cut])
        QApplication.processEvents()
        insp = win.studio.inspector
        assert insp.exempt_box.isVisible()
        assert insp.exempt_buttons_row.isVisible()
        assert insp.exempt_add.isEnabled()
        assert not insp.exempt_remove.isEnabled()
        assert '0 / 2' in insp.exempt_status.text()

        insp.exempt_add.click()
        QApplication.processEvents()
        assert wire in win.editor.w.local_data.exempt_uids and cut in win.editor.w.local_data.exempt_uids
        assert insp.exempt_remove.isEnabled()

        # Single selection on parent layer
        win.region_panel._set_scope(None)
        QApplication.processEvents()
        win.selection_ui.set_ids([wire])
        QApplication.processEvents()
        assert insp.exempt_box.isVisible() and insp.exempt_remove.isEnabled()
        insp.exempt_remove.click()
        QApplication.processEvents()
        assert wire not in win.editor.w.local_data.exempt_uids

        # 2. RegionPanel.drawn triggers ExemptObjectsDialog on REGION_CUTS_OBJECTS
        monkeypatch.setattr(ExemptObjectsDialog, 'exec', lambda self: 1)
        win.region_panel._set_scope(region)
        QApplication.processEvents()
        # Reset cut exemption so (2000..7000) cuts `cut` (`5000..11000`)
        RegionActions(win.editor).set_exempt([cut], exempt=False)
        win.region_panel.mode = 'region'
        win.region_panel.drawn((1500, 1500, 8500, 8500))
        QApplication.processEvents()
        child_rids = [rid for rid, r in win.editor.w.local_data.regions.items() if r.parent_id == region]
        assert len(child_rids) == 1 and cut in win.editor.w.local_data.regions[child_rids[0]].exempt_uids

        # 3. StudioHierarchy tree dissolve & RegionPanel.dissolve_button in conflict state
        win.studio.hierarchy.refresh()
        win.region_panel._set_scope(None)
        win.editor.w = win.editor.w.model_copy(update={'state': 'conflict', 'last_result': {'err': 1}})
        win.controls()
        QApplication.processEvents()
        assert can_human_dissolve(win, child_rids[0])
        assert not win.region_panel.draw_button.isEnabled()
        win.region_panel.selected_id = child_rids[0]
        win.region_panel.refresh_details()
        assert win.region_panel.dissolve_button.isEnabled()
        win.studio.hierarchy._dissolve_from_tree(child_rids[0])
        assert child_rids[0] not in win.editor.w.local_data.regions
        assert win.editor.w.state == 'conflict' and win.editor.w.last_result == {'err': 1}
    finally:
        win.close()


def test_parent_drc_exempt_in_child_no_self_short_and_no_exempt_only_violations_and_server_scope(profile):
    # 1. Object owned by parent and exempted in child must NOT cause self-short on parent DRC
    e = _make_editor(profile)
    a = RegionActions(e)
    parent_wire = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (4000, 1000)), net_intent='N'))
    dummy_in_child = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 2000), (3000, 3000)), net_intent='M'))
    parent = a.create((0, 0, 10000, 10000), 'parent')
    child = a.create((500, 0, 3500, 3500), 'child', parent_id=parent, exempt_uids=[parent_wire])
    assert parent_wire in e.w.local_data.regions[child].exempt_uids
    assert parent_wire in e.w.local_data.regions[parent].object_uids
    drc_p = DrcProfile(
        id='test',
        technology_fingerprint=profile.native_fingerprint,
        rules=(
            Rule(id='sp', kind='spacing', layer='wire_a', value=1.0),
            Rule(id='area', kind='area', layer='wire_a', value=10.0),
        ),
    )
    res_parent = drc_run(e.w, profile, drc_p, DrcRegion(bbox=((0, 0), (10000, 10000))), scope_id=parent)
    assert not any(m.rule_id == 'exempt.short' for m in res_parent.markers)

    # 2. Two exempt shapes close to each other with NO direct owned shape on that layer must not trigger exempt-only spacing/area
    e2 = _make_editor(profile)
    a2 = RegionActions(e2)
    ex1 = e2.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (2000, 2000)), net_intent='A'))
    ex2 = e2.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2500, 1000), (3500, 2000)), net_intent='B'))
    r2 = a2.create((0, 0, 6000, 6000), 'r2', exempt_uids=[ex1, ex2])
    res_ex_only = drc_run(e2.w, profile, drc_p, DrcRegion(bbox=((0, 0), (6000, 6000))), scope_id=r2)
    assert not any(m.rule_id in ('sp', 'area', 'exempt.short') for m in res_ex_only.markers)

    # 3. Out-of-scope exempt blackbox outside region must NOT appear in server_scope
    e3 = _make_editor(profile)
    a3 = RegionActions(e3)
    in_wire = e3.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (2000, 2000)), net_intent='N'))
    bb_out = Object(uid='bb_out', native_id='bb_out', kind='inst',
        bbox=((20000, 0), (22000, 2000)), placement=Placement(origin=(20000, 0)), attributes={'name': 'bb_out'})
    e3.w = e3.w.model_copy(update={
        'baseline': e3.w.baseline.model_copy(update={'objects': {**e3.w.baseline.objects, 'bb_out': bb_out}}),
        'layout_connectivity': e3.w.layout_connectivity.model_copy(update={
            'instances': {'bb_out': LayoutInstance(uid='bb_out', name='bb_out', master=('PDK', 'bb', 'layout'), terminals={}, black_box=True)}
        }),
    })
    r_in = a3.create((0, 0, 5000, 5000), 'r_in')
    r_other = a3.create((19000, 0, 23000, 3000), 'r_other', exempt_uids=['bb_out'])
    windows, sc = server_scope(e3.w, e3.profile, DrcRegion(bbox=((0, 0), (5000, 5000))), scope_id=r_in)
    assert 'bb_out' not in sc['native_instance_ids']


def test_partial_sync_with_exempted_deferred_created_object(profile):
    e = _make_editor(profile)
    a = RegionActions(e)
    w1 = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (2000, 2000)), net_intent='N'))
    r1 = a.create((0, 0, 5000, 5000), 'r1')
    w2 = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((10000, 1000), (12000, 2000)), net_intent='M'))
    r2 = a.create((9000, 0, 15000, 5000), 'r2')
    e.scope_id = r2
    deferred_obj = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((12500, 1000), (14000, 2000)), net_intent='K'))
    e.scope_id = None
    # Create an inner child inside r2 that exempts deferred_obj, and unblock its layers so deferred_obj on wire_a stays valid
    r2_child = a.create((12400, 900, 14100, 2100), 'r2_child', parent_id=r2, exempt_uids=[deferred_obj])
    a.update_details(r2_child, 'r2_child', '', ())
    assert deferred_obj in e.w.local_data.exempt_uids
    assert deferred_obj in e.w.local_data.regions[r2_child].exempt_uids

    full_w, tx_w, retained_ops, _ = rebase_workspace_onto_virtuoso(
        e.w, e.w.baseline, e.profile, scope_region_ids={r1}
    )
    assert deferred_obj in full_w.local_data.exempt_uids
    assert deferred_obj in full_w.local_data.regions[r2_child].exempt_uids
    assert deferred_obj not in tx_w.local_data.exempt_uids
    assert deferred_obj not in tx_w.local_data.regions[r2_child].exempt_uids
    assert any(op.uid == deferred_obj for op in retained_ops)


def test_agent_arrange_with_empty_slot_dict_succeeds_and_blocks_exempt(profile):
    e = _make_editor(profile)
    base = {
        'i1': Object(uid='i1', native_id='i1', kind='inst',
            bbox=((1000, 1000), (2000, 2000)), placement=Placement(origin=(1000, 1000)), attributes={'name': 'i1'}),
        'i2': Object(uid='i2', native_id='i2', kind='inst',
            bbox=((3000, 1000), (4000, 2000)), placement=Placement(origin=(3000, 1000)), attributes={'name': 'i2'}),
    }
    e.w = e.w.model_copy(update={'baseline': e.w.baseline.model_copy(update={'objects': base})})
    a = RegionActions(e)
    parent = a.create((0, 0, 20000, 20000), 'parent')
    sess = e.work_sessions.start(parent, 'agent', expected_revision=e.w.revision)
    try:
        with e.work_sessions.actor(sess.id, expected_revision=e.w.revision, expected_pose_revision=0):
            res = apply_operation(
                e,
                parent,
                AgentOperation(
                    action='arrange',
                    params={'uids': ['i1', {'width': 1.0, 'height': 1.0}, 'i2'], 'direction': 'horizontal', 'spacing': 0.5},
                ),
            )
            assert res['created_uids'] == []
            res_rows = apply_operation(
                e,
                parent,
                AgentOperation(
                    action='arrange',
                    params={'rows': [['i1', {'width': 0.5, 'height': 0.5}], ['i2']], 'spacing': 0.5, 'row_spacing': 0.5},
                ),
            )
            assert res_rows['created_uids'] == []
    finally:
        e.work_sessions.finish(sess.id)


def test_nested_unexempt_updates_ancestor_pins_and_session_lock(profile):
    e = _make_editor(profile)
    ext_inst = Object(uid='ext1', native_id='e1', kind='inst',
        bbox=((20000, 0), (22000, 2000)), placement=Placement(origin=(20000, 0)), attributes={'name': 'ext1'})
    in_inst = Object(uid='in1', native_id='i1', kind='inst',
        bbox=((2000, 2000), (3000, 3000)), placement=Placement(origin=(2000, 2000)), attributes={'name': 'in1'})
    base = {**e.w.baseline.objects, 'ext1': ext_inst, 'in1': in_inst}
    conns = {
        'ext1': LayoutInstance(uid='ext1', name='ext1', master=('PDK', 'm', 'layout'),
            terminals={'A': Terminal(name='A', net='NET_SHARED', members={'A': 'NET_SHARED'})}, black_box=False),
        'in1': LayoutInstance(uid='in1', name='in1', master=('PDK', 'm', 'layout'),
            terminals={'A': Terminal(name='A', net='NET_SHARED', members={'A': 'NET_SHARED'})}, black_box=False),
    }
    e.w = e.w.model_copy(update={
        'baseline': e.w.baseline.model_copy(update={'objects': base}),
        'layout_connectivity': e.w.layout_connectivity.model_copy(update={'instances': conns}),
    })
    keep_in_grand = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1500, 1500), (1800, 1800)), net_intent=None))
    a = RegionActions(e)
    parent = a.create((0, 0, 10000, 10000), 'parent', exempt_uids=['in1'])
    child = a.create((500, 500, 8000, 8000), 'child', parent_id=parent)
    grand = a.create((1000, 1000, 5000, 5000), 'grand', parent_id=child)
    assert 'in1' in e.w.local_data.regions[grand].exempt_uids
    assert not e.w.local_data.regions[child].pins

    # Active Agent session on child must block set_exempt even when editor.scope_id is parent
    e.scope_id = parent
    sess = e.work_sessions.start(child, 'agent', expected_revision=e.w.revision)
    try:
        with pytest.raises(LiteError, match='REGION_WORKING'):
            a.set_exempt(['in1'], exempt=False)
    finally:
        e.work_sessions.finish(sess.id)

    # Un-exempting from root into grand updates grand, child, and parent pins bottom-up without REGION_INTERFACE_STALE
    a.set_exempt(['in1'], exempt=False)
    assert 'in1' in e.w.local_data.regions[grand].object_uids
    assert any(p.net == 'NET_SHARED' for p in e.w.local_data.regions[grand].pins.values())
    assert any(p.net == 'NET_SHARED' for p in e.w.local_data.regions[child].pins.values())
    assert any(p.net == 'NET_SHARED' for p in e.w.local_data.regions[parent].pins.values())


def test_create_rejects_non_overlapping_exempt_and_propagates_to_adopted(ex):
    e, parent, uids = ex
    a = RegionActions(e)
    outside = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((24200, 100), (24800, 500)), net_intent='OUT'))
    e.scope_id = parent
    with pytest.raises(LiteError, match='INVALID_EXEMPT_OBJECT'):
        a.create((21000, 0, 23000, 4000), 'bad', parent_id=parent, exempt_uids=[outside])
    assert outside not in e.w.local_data.exempt_uids

    # Propagate newly exempted UID into adopted child region
    e2 = _make_editor(e.profile)
    a2 = RegionActions(e2)
    c_obj = e2.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((1000, 1000), (2000, 2000)), net_intent='N'))
    child2 = a2.create((500, 500, 3000, 3000), 'child2')
    a2.update_details(child2, 'child2', '', ())
    crossing = e2.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((2000, 2000), (5000, 2500)), net_intent='X'))
    wrapper = a2.create((0, 0, 6000, 6000), 'wrapper', exempt_uids=[crossing])
    assert e2.w.local_data.regions[child2].parent_id == wrapper
    assert crossing in e2.w.local_data.regions[wrapper].exempt_uids
    assert crossing in e2.w.local_data.regions[child2].exempt_uids


def test_dissolve_restores_scope_on_publish_failure_and_validate_edit_blocks_root_exempt(ex, monkeypatch):
    e, parent, uids = ex
    a = RegionActions(e)
    child = a.create((21000, 0, 25000, 7400), 'child', parent_id=parent)
    e.scope_id = child
    def boom(*args, **kwargs):
        raise LiteError('FORCED_FAIL', 'forced failure')
    monkeypatch.setattr(e, 'publish', boom)
    with pytest.raises(LiteError, match='FORCED_FAIL'):
        a.dissolve(child)
    assert e.scope_id == child
    monkeypatch.undo()

    # validate_edit rejects moving/modifying root-owned objects exempted in a region
    e.scope_id = None
    root_wire = e.create(Shape(kind='rect', lpp=('wire_a', 'drawing'), bbox=((0, 0), (3000, 1000)), net_intent='ROOT_ONLY'))
    r_root_ex = a.create((0, 0, 5000, 5000), 'r_root_ex', exempt_uids=[root_wire])
    assert root_wire in e.w.local_data.regions[r_root_ex].exempt_uids
    with pytest.raises(LiteError, match='EXEMPT_OBJECT_LOCKED_BY_REGION'):
        e.edit(root_wire, bbox=((0, 0), (3500, 1000)))


def test_ui_drc_detach_clears_region_and_busy_keeps_dissolve_enabled(app, tmp_path, profile):
    win, wire, cut, region = _make_studio_window(tmp_path, profile)
    try:
        # 1. DrcPanel.detach_region clears self.region, and poll() detaches missing region
        win.drc.bind_region(region)
        assert win.drc.bound_region_id == region
        assert win.drc.region is not None
        win.drc.detach_region(region)
        assert win.drc.bound_region_id is None
        assert win.drc.region is None

        win.drc.bind_region(region)
        assert win.drc.bound_region_id == region
        # Remove region directly from model to simulate external removal, then poll()
        win.editor.w = win.editor.w.model_copy(
            update={'local_data': win.editor.w.local_data.model_copy(update={'regions': {}})}
        )
        win.drc.poll()
        assert win.drc.bound_region_id is None
        assert win.drc.region is None

        # 2. RegionPanel.dissolve_button stays enabled when window.busy (local busy, not communication_active)
        win2, wire2, _, region2 = _make_studio_window(tmp_path / 'w2', profile)
        try:
            win2.region_panel._set_scope(region2)
            QApplication.processEvents()
            win2.busy = True
            win2.communication_active = False
            win2.controls()
            QApplication.processEvents()
            assert win2.region_panel.isEnabled()
            assert not win2.region_panel.draw_button.isEnabled()
            assert not win2.region_panel.save_button.isEnabled()
            assert not win2.region_panel.open_button.isEnabled()
            assert not win2.region_panel.up_button.isEnabled()
            assert win2.region_panel.dissolve_button.isEnabled()

            win2.communication_active = True
            win2.controls()
            QApplication.processEvents()
            assert not win2.region_panel.dissolve_button.isEnabled()

            # 3. Inspector and commands block exempt actions when child region has an active session
            win2.busy = False
            win2.communication_active = False
            win2.controls()
            win2.studio.set_panel_visible('inspector', True)
            RegionActions(win2.editor).set_exempt([wire2], exempt=True)
            win2.region_panel._set_scope(None)
            win2.selection_ui.set_ids([region2])
            QApplication.processEvents()
            sess = win2.editor.work_sessions.start(region2, 'agent', expected_revision=win2.editor.w.revision)
            try:
                QApplication.processEvents()
                assert not win2.studio.inspector.region_exempt_remove.isEnabled()
                win2.selection_ui.set_ids([wire2])
                QApplication.processEvents()
                assert not win2.studio.commands.can_exempt(False)
            finally:
                win2.editor.work_sessions.finish(sess.id)
        finally:
            win2.close()
    finally:
        win.close()
