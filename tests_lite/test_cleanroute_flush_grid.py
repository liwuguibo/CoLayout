from shapely.geometry import box, mapping
from colayout_lite.autoroute.models import Figure, LayerRule, Material, RoutingProblem, TerminalGroup, ViaRule
from colayout_lite.autoroute.cleanroute import solve_candidate
from colayout_lite.autoroute.cleanroute.flush_grid import build_net_grid, compute_coarse_step
from colayout_lite.autoroute.cleanroute.model import RoutingModel


def _pin_fig(layer, x0, y0, x1, y1):
    return Figure(layer=layer, geometry=mapping(box(x0, y0, x1, y1)))


def test_flush_grid_adds_only_own_net_edges_and_aligns_off_coarse_pin():
    # Coarse grid S = 100 + 100 = 200; pin edge at x=505/605 is NOT on multiples of 200.
    problem = RoutingProblem(
        schema_version='colayout-routing-problem-3',
        request_id='req-fg',
        source_digest='src',
        workspace_id='ws',
        revision=1,
        region_id='R',
        region_name='R',
        bounds=((0, 0), (2000, 2000)),
        dbu_per_micron=1000,
        grid=5,
        layers=(
            LayerRule(name='M1', width=100, spacing=100, minimum_area=42000, short_edge={'id': 'SE', 'min_edge': 80, 'max_consecutive': 1}),
            LayerRule(name='M2', width=100, spacing=100, minimum_area=52000),
        ),
        vias=(
            ViaRule(
                name='V12',
                cut_layer='VIA1',
                footprints=(_pin_fig('M1', -90, -90, 90, 90), _pin_fig('M2', -90, -90, 90, 90), _pin_fig('VIA1', -50, -50, 50, 50)),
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
            {'id': 'pA1', 'name': 'A1', 'net': 'NET_A', 'owner': 'd1', 'local': False, 'figures': [_pin_fig('M1', 105, 105, 205, 305).model_dump()]},
            {'id': 'pA2', 'name': 'A2', 'net': 'NET_A', 'owner': 'd2', 'local': False, 'figures': [_pin_fig('M1', 1105, 905, 1205, 1105).model_dump()]},
            {'id': 'pB1', 'name': 'B1', 'net': 'NET_B', 'owner': 'd3', 'local': False, 'figures': [_pin_fig('M1', 335, 435, 435, 635).model_dump()]},
        ),
        groups=(
            TerminalGroup(id='gA1', net='NET_A', pin_ids=('pA1',), figures=(_pin_fig('M1', 105, 105, 205, 305),)),
            TerminalGroup(id='gA2', net='NET_A', pin_ids=('pA2',), figures=(_pin_fig('M1', 1105, 905, 1205, 1105),)),
        ),
        materials=(
            Material(layer='M1', geometry=mapping(box(105, 105, 205, 305)), owner='d1', net='NET_A', role='pin'),
            Material(layer='M1', geometry=mapping(box(1105, 905, 1205, 1105)), owner='d2', net='NET_A', role='pin'),
            Material(layer='M1', geometry=mapping(box(335, 435, 435, 635)), owner='d3', net='NET_B', role='pin'),
        ),
        barriers=(),
    )

    model = RoutingModel(problem)
    coarse_step, unit_step = compute_coarse_step(model)
    assert coarse_step >= unit_step >= 200

    grid_a = build_net_grid(model, 'NET_A', coarse_step)
    # NET_A flush centerline at x=155 (105+50) is included; NET_B centerline at x=385 is NOT injected.
    assert 155 in grid_a.xs
    assert 385 not in grid_a.xs

    prop = solve_candidate(problem, variant=0)
    assert prop.shapes
    repair_diag = next(d for d in prop.diagnostics if d.get('phase') == 'cleanroute_repair')
    assert repair_diag['final_violations'] == {}
