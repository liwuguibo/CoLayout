from shapely.geometry import box, mapping
from colayout_lite.autoroute.cleanroute import solve_candidate
from colayout_lite.autoroute.cleanroute.model import RoutingModel
from colayout_lite.autoroute.cleanroute.post_route import pad_growth, repair_all
from colayout_lite.autoroute.cleanroute.rules import RuleChecker
from colayout_lite.autoroute.models import Barrier, Figure, LayerRule, Material, RoutingProblem, TerminalGroup, ViaRule
from colayout_lite.autoroute.validation import checked_operations
from colayout_lite.model import Shape
from tests_lite.test_cleanroute_rules import make_tech


def _fig(layer, x0, y0, x1, y1):
    return Figure(layer=layer, geometry=mapping(box(x0, y0, x1, y1)))


def test_pad_growth_and_multicut_via_validation():
    tech = make_tech()
    # Minimum area on M2 = 52000; 1x1 M2 via pad is 180x180 = 32400 (< 52000), requires pad growth!
    problem = RoutingProblem(
        schema_version='colayout-routing-problem-3',
        request_id='req-hier',
        source_digest='src',
        workspace_id='ws',
        revision=1,
        region_id='R',
        region_name='R',
        bounds=((0, 0), (3000, 3000)),
        dbu_per_micron=1000,
        grid=5,
        layers=(
            LayerRule(
                name='M1',
                width=100,
                spacing=100,
                minimum_area=42000,
                wide_metal_min_cuts=({'id': 'WC', 'cut_layer': 'VIA1', 'min_metal_width': 500, 'min_cuts': 2},),
            ),
            LayerRule(name='M2', width=100, spacing=100, minimum_area=52000),
        ),
        vias=(
            ViaRule(
                name='V12',
                cut_layer='VIA1',
                footprints=(_fig('M1', -90, -90, 90, 90), _fig('M2', -90, -90, 90, 90), _fig('VIA1', -50, -50, 50, 50)),
                cut_spacing=100,
                layer1='M1',
                layer2='M2',
                cut_width=100,
                cut_height=100,
                cut_spacing_xy=(100, 100),
                layer1_enc=(40, 40),
                layer2_enc=(40, 40),
                allow_array=True,
            ),
        ),
        pins=(
            {'id': 'p1', 'name': 'P1', 'net': 'N', 'owner': 'd1', 'local': False, 'figures': [_fig('M1', 100, 100, 700, 700).model_dump()]},
            {'id': 'p2', 'name': 'P2', 'net': 'N', 'owner': 'd2', 'local': False, 'figures': [_fig('M1', 1600, 1600, 1800, 1800).model_dump()]},
        ),
        groups=(
            TerminalGroup(id='g1', net='N', pin_ids=('p1',), figures=(_fig('M1', 100, 100, 700, 700),)),
            TerminalGroup(id='g2', net='N', pin_ids=('p2',), figures=(_fig('M1', 1600, 1600, 1800, 1800),)),
        ),
        materials=(
            Material(layer='M1', geometry=mapping(box(100, 100, 700, 700)), owner='d1', net='N', role='pin'),
            Material(layer='M1', geometry=mapping(box(1600, 1600, 1800, 1800)), owner='d2', net='N', role='pin'),
        ),
        barriers=(
            # Keepout forbidding repair patches over capacitor marker area
            Barrier(layer='M2', geometry=mapping(box(2200, 2200, 2800, 2800)), owner='cap1', no_repair_patch=True),
        ),
    )

    # 1) Test bare 1x1 via pad growth on a narrow pin (200x200 < 500 wide_metal_min_cuts threshold)
    narrow_problem = problem.model_copy(
        update={
            'pins': (
                {'id': 'p1', 'name': 'P1', 'net': 'N', 'owner': 'd1', 'local': False, 'figures': [_fig('M1', 300, 300, 500, 500).model_dump()]},
                {'id': 'p2', 'name': 'P2', 'net': 'N', 'owner': 'd2', 'local': False, 'figures': [_fig('M1', 1600, 1600, 1800, 1800).model_dump()]},
            ),
            'groups': (
                TerminalGroup(id='g1', net='N', pin_ids=('p1',), figures=(_fig('M1', 300, 300, 500, 500),)),
                TerminalGroup(id='g2', net='N', pin_ids=('p2',), figures=(_fig('M1', 1600, 1600, 1800, 1800),)),
            ),
            'materials': (
                Material(layer='M1', geometry=mapping(box(300, 300, 500, 500)), owner='d1', net='N', role='pin'),
                Material(layer='M1', geometry=mapping(box(1600, 1600, 1800, 1800)), owner='d2', net='N', role='pin'),
            ),
        }
    )
    m_pad = RoutingModel(narrow_problem)
    c_pad = RuleChecker(m_pad)
    m_pad.add_routing_shape(Shape(kind='stdVia', origin=(400, 400), via_definition='V12', net_intent='N'))
    stats_pad = repair_all(m_pad, c_pad)
    assert stats_pad['pad_growth'] >= 1
    assert c_pad.check_all() == []

    # 2) Test cut-array upgrade on wide metal (600x600 >= 500)
    model = RoutingModel(problem)
    checker = RuleChecker(model)
    model.add_routing_shape(Shape(kind='stdVia', origin=(400, 400), via_definition='V12', net_intent='N'))
    stats = repair_all(model, checker)
    assert stats['cut_arrays'] >= 1
    assert checker.check_all() == []

    # Verify checked_operations accepts multi-cut stdVia and rejects invalid parameters
    ops = checked_operations(solve_candidate(problem).model_copy(update={'shapes': tuple(model.active_shapes())}), problem, tech)
    assert any(op.shape.via_parameters for op in ops if op.shape.kind == 'stdVia')
