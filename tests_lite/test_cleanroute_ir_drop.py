from shapely.geometry import box, mapping
from colayout_lite.autoroute.cleanroute import solve_candidate
from colayout_lite.autoroute.cleanroute.ir_drop import extract_mirror_groups
from colayout_lite.autoroute.models import Figure, LayerRule, Material, RoutingProblem, TerminalGroup, ViaRule


def _fig(layer, x0, y0, x1, y1):
    return Figure(layer=layer, geometry=mapping(box(x0, y0, x1, y1)))


def test_mirror_group_extraction_direct_and_cascode():
    problem = RoutingProblem(
        schema_version='colayout-routing-problem-3',
        request_id='req-ir',
        source_digest='src',
        workspace_id='ws',
        revision=1,
        region_id='R',
        region_name='R',
        bounds=((0, 0), (4000, 4000)),
        dbu_per_micron=1000,
        grid=5,
        layers=(
            LayerRule(name='M1', width=100, spacing=100, minimum_area=42000),
            LayerRule(name='M2', width=100, spacing=100, minimum_area=52000),
            LayerRule(name='M3', width=100, spacing=100, minimum_area=52000),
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
            ViaRule(
                name='V23',
                cut_layer='VIA2',
                footprints=(_fig('M2', -90, -90, 90, 90), _fig('M3', -90, -90, 90, 90), _fig('VIA2', -50, -50, 50, 50)),
                cut_spacing=100,
                layer1='M2',
                layer2='M3',
                cut_width=100,
                cut_height=100,
                cut_spacing_xy=(100, 100),
                layer1_enc=(40, 40),
                layer2_enc=(40, 40),
                allow_array=True,
            ),
        ),
        pins=(
            {'id': 'vdd_entry', 'name': 'VDD', 'net': 'VDD', 'owner': 'port', 'local': True, 'figures': [_fig('M2', 1900, 3600, 2100, 3800).model_dump()]},
            {'id': 'm9_s', 'name': 'M9.S', 'net': 'VDD', 'owner': 'M9', 'local': False, 'figures': [_fig('M1', 400, 2400, 600, 2600).model_dump()]},
            {'id': 'm10_s', 'name': 'M10.S', 'net': 'VDD', 'owner': 'M10', 'local': False, 'figures': [_fig('M1', 3400, 2400, 3600, 2600).model_dump()]},
            {'id': 'm11_s', 'name': 'M11.S', 'net': 'VDD', 'owner': 'M11', 'local': False, 'figures': [_fig('M1', 1900, 1200, 2100, 1400).model_dump()]},
            {'id': 'vin_p', 'name': 'INP', 'net': 'VINP', 'owner': 'M1', 'local': False, 'figures': [_fig('M1', 800, 800, 1000, 1000).model_dump()]},
            {'id': 'vin_n', 'name': 'INN', 'net': 'VINN', 'owner': 'M2', 'local': False, 'figures': [_fig('M1', 3000, 800, 3200, 1000).model_dump()]},
            {'id': 'inp_port', 'name': 'VINP', 'net': 'VINP', 'owner': 'port_p', 'local': True, 'figures': [_fig('M2', 800, 200, 1000, 400).model_dump()]},
            {'id': 'inn_port', 'name': 'VINN', 'net': 'VINN', 'owner': 'port_n', 'local': True, 'figures': [_fig('M2', 3000, 200, 3200, 400).model_dump()]},
        ),
        groups=(
            TerminalGroup(id='g_entry', net='VDD', pin_ids=('vdd_entry',), figures=(_fig('M2', 1900, 3600, 2100, 3800),), landing=True),
            TerminalGroup(id='g_m9', net='VDD', pin_ids=('m9_s',), figures=(_fig('M1', 400, 2400, 600, 2600),)),
            TerminalGroup(id='g_m10', net='VDD', pin_ids=('m10_s',), figures=(_fig('M1', 3400, 2400, 3600, 2600),)),
            TerminalGroup(id='g_m11', net='VDD', pin_ids=('m11_s',), figures=(_fig('M1', 1900, 1200, 2100, 1400),)),
            TerminalGroup(id='g_vinp_dev', net='VINP', pin_ids=('vin_p',), figures=(_fig('M1', 800, 800, 1000, 1000),)),
            TerminalGroup(id='g_vinp_port', net='VINP', pin_ids=('inp_port',), figures=(_fig('M2', 800, 200, 1000, 400),), landing=True),
            TerminalGroup(id='g_vinn_dev', net='VINN', pin_ids=('vin_n',), figures=(_fig('M1', 3000, 800, 3200, 1000),)),
            TerminalGroup(id='g_vinn_port', net='VINN', pin_ids=('inn_port',), figures=(_fig('M2', 3000, 200, 3200, 400),), landing=True),
        ),
        materials=(
            Material(layer='M1', geometry=mapping(box(400, 2400, 600, 2600)), owner='M9', net='VDD', role='pin'),
            Material(layer='M1', geometry=mapping(box(3400, 2400, 3600, 2600)), owner='M10', net='VDD', role='pin'),
            Material(layer='M1', geometry=mapping(box(1900, 1200, 2100, 1400)), owner='M11', net='VDD', role='pin'),
            Material(layer='M1', geometry=mapping(box(800, 800, 1000, 1000)), owner='M1', net='VINP', role='pin'),
            Material(layer='M1', geometry=mapping(box(3000, 800, 3200, 1000)), owner='M2', net='VINN', role='pin'),
        ),
        barriers=(),
        devices=(
            {'id': 'M9', 'name': 'M9', 'terminals': {'S': 'VDD', 'G': 'X', 'D': 'PMID_L', 'B': 'VDD'}, 'bounds': ((400, 2200), (600, 2600))},
            {'id': 'M7', 'name': 'M7', 'terminals': {'S': 'PMID_L', 'G': 'Vb2', 'D': 'X', 'B': 'VDD'}, 'bounds': ((400, 1800), (600, 2100))},
            {'id': 'M10', 'name': 'M10', 'terminals': {'S': 'VDD', 'G': 'X', 'D': 'PMID_R', 'B': 'VDD'}, 'bounds': ((3400, 2200), (3600, 2600))},
            {'id': 'M11', 'name': 'M11', 'terminals': {'S': 'VDD', 'G': 'Vb3', 'D': 'VTAIL', 'B': 'VDD'}, 'bounds': ((1900, 1100), (2100, 1400))},
        ),
        analog_intent={
            'supply_nets': ['VDD'],
            'matched_pairs': [['VINP', 'VINN']],
            'symmetry_axis_dbu': 2000,
            'device_currents_ua': {'M9': 140.0, 'M10': 140.0, 'M11': 300.0},
            'heavy_branch_ratio': 0.4,
        },
    )

    branches = extract_mirror_groups(problem, 'VDD', problem.analog_intent)
    mirror_branch = next(b for b in branches if b.is_mirror_group)
    assert {d.uid for d in mirror_branch.devices} == {'M9', 'M10'}
    heavy_branch = next(b for b in branches if b.is_heavy)
    assert heavy_branch.devices[0].uid == 'M11'

    prop = solve_candidate(problem, variant=0)
    assert any(d.get('method') == 'heavy_trunk' for d in prop.diagnostics)
    assert any(d.get('method') == 'symmetric_mirror' for d in prop.diagnostics)
    repair_diag = next(d for d in prop.diagnostics if d.get('phase') == 'cleanroute_repair')
    assert repair_diag['final_violations'] == {}
