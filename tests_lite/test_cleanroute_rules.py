import pytest
from colayout_lite.drc.models import (
    AdvancedRules,
    DeviceKeepoutRule,
    DrcProfile,
    EolSpacingRule,
    PrlSpacingRule,
    Region,
    Rule,
    ShortEdgeRule,
    WideMetalCutRule,
)
from colayout_lite.drc.local import run as run_drc
from colayout_lite.model import Object, Shape, Snapshot, Workspace
from colayout_lite.process_package import ProcessPackage, decode, encode
from colayout_lite.technology import TechnologyProfile


def make_tech():
    return TechnologyProfile(
        id='cleanroute-test',
        label='CleanRoute Test PDK',
        native_fingerprint='cr-fp',
        dbu_per_micron=1000,
        grid=5,
        layers=[
            {'layer': 'M1', 'purpose': 'drawing', 'material': 'metal'},
            {'layer': 'M2', 'purpose': 'drawing', 'material': 'metal'},
            {'layer': 'VIA1', 'purpose': 'drawing', 'material': 'cut'},
            {'layer': 'CTM', 'purpose': 'drawing'},
        ],
        writable_lpps=(('M1', 'drawing'), ('M2', 'drawing'), ('CTM', 'drawing')),
        vias={
            'V12': {
                'kind': 'stdViaDef',
                'layer1': 'M1',
                'layer2': 'M2',
                'cut_layer': 'VIA1',
                'implant1': None,
                'implant2': None,
                'defaults': {
                    'cutWidth': 100,
                    'cutHeight': 100,
                    'cutRows': 1,
                    'cutColumns': 1,
                    'cutSpacing': [100, 100],
                    'layer1Enc': [40, 40],
                    'layer2Enc': [40, 40],
                    'layer1Offset': [0, 0],
                    'layer2Offset': [0, 0],
                    'originOffset': [0, 0],
                },
            }
        },
        editor_defaults={'metal_stack': ['M1', 'M2'], 'layer': ('M1', 'drawing'), 'width_um': 0.1, 'widths_um': {'M1': 0.1, 'M2': 0.1}, 'via_definition': 'V12'},
    )


def make_workspace(tech, shapes):
    objects = {str(i): Object(uid=str(i), native_id=str(i), kind=s.kind, shape=s, bbox=s.bbox) for i, s in enumerate(shapes)}
    return Workspace(
        profile_id=tech.id,
        baseline=Snapshot(
            library='L',
            cell='C',
            library_path='/tmp/L',
            session='s',
            counter='1',
            dirty=False,
            technology_fingerprint=tech.native_fingerprint,
            dbu_per_micron=tech.dbu_per_micron,
            grid=tech.grid,
            objects=objects,
        ),
    )


def rect(x0, y0, x1, y1, layer='M1', net='N'):
    return Shape(kind='rect', lpp=(layer, 'drawing'), bbox=((x0, y0), (x1, y1)), net_intent=net)


ROI = Region(bbox=((-5000, -5000), (5000, 5000)))


def test_advanced_rules_roundtrip_and_legacy_fingerprint_unchanged():
    tech = make_tech()
    base = DrcProfile(
        id='base',
        technology_fingerprint=tech.native_fingerprint,
        rules=(Rule(id='M1_W', kind='width', layer='M1', value=0.1),),
    )
    assert 'advanced_rules' not in base.model_dump(mode='json')
    pkg = ProcessPackage(technology=tech, drc=base)
    assert decode(encode(pkg)).drc.model_copy(update={'provenance': {}}).fingerprint() == base.fingerprint()

    adv = base.model_copy(
        update={
            'advanced_rules': AdvancedRules(
                prl_spacing=(PrlSpacingRule(id='M1_PRL', layer='M1', min_width_um=0.3, parallel_run_length_um=0.4, spacing_um=0.2),),
                eol_spacing=(EolSpacingRule(id='M1_EOL', layer='M1', eol_width_um=0.15, eol_within_um=0.05, spacing_um=0.16),),
                short_edges=(ShortEdgeRule(id='M1_SE', layer='M1', min_edge_um=0.15, max_consecutive=1),),
                wide_metal_cuts=(WideMetalCutRule(id='V1_WC', cut_layer='VIA1', metal_layer='M1', min_metal_width_um=0.5, min_cuts=2),),
                device_keepouts=(DeviceKeepoutRule(id='CAP_KO', marker_lpp=('CTM', 'drawing'), blocked_layers=('M1', 'M2')),),
            )
        }
    )
    pkg2 = ProcessPackage(technology=tech, drc=adv)
    assert decode(encode(pkg2)).drc.model_copy(update={'provenance': {}}) == adv


def test_prl_eol_short_edge_and_wide_cut_checks():
    tech = make_tech()
    base_rules = (
        Rule(id='M1_W', kind='width', layer='M1', value=0.09),
        Rule(id='M1_S', kind='spacing', layer='M1', value=0.09),
        Rule(id='M2_W', kind='width', layer='M2', value=0.1),
        Rule(id='M2_S', kind='spacing', layer='M2', value=0.1),
        Rule(id='V1_S', kind='spacing', layer='VIA1', value=0.1),
    )
    adv_drc = DrcProfile(
        id='adv',
        technology_fingerprint=tech.native_fingerprint,
        rules=base_rules,
        advanced_rules=AdvancedRules(
            prl_spacing=(PrlSpacingRule(id='M1_PRL', layer='M1', min_width_um=0.3, parallel_run_length_um=0.4, spacing_um=0.2),),
            eol_spacing=(EolSpacingRule(id='M1_EOL', layer='M1', eol_width_um=0.12, eol_within_um=0.02, spacing_um=0.15),),
            short_edges=(ShortEdgeRule(id='M1_SE', layer='M1', min_edge_um=0.15, max_consecutive=1),),
            wide_metal_cuts=(WideMetalCutRule(id='V1_WC', cut_layer='VIA1', metal_layer='M1', min_metal_width_um=0.5, min_cuts=2),),
        ),
    )

    # PRL violation: wide M1 (400nm) and parallel M1 (1000nm overlap) spaced by 140nm (< 200nm)
    w_prl = make_workspace(tech, [rect(0, 0, 1000, 400), rect(0, 540, 1000, 640, net='B')])
    res = run_drc(w_prl, tech, adv_drc, ROI)
    assert any(m.rule_id == 'M1_PRL' for m in res.markers)

    # EOL violation: 100nm wide line end facing metal 110nm away (< 150nm)
    w_eol = make_workspace(tech, [rect(0, 0, 100, 400), rect(0, 510, 400, 700, net='B')])
    res_eol = run_drc(w_eol, tech, adv_drc, ROI)
    assert any(m.rule_id == 'M1_EOL' for m in res_eol.markers)

    # Short-edge violation: L-shape with 50nm step corner
    w_se = make_workspace(tech, [rect(0, 0, 300, 300), rect(50, 300, 300, 350)])
    res_se = run_drc(w_se, tech, adv_drc, ROI)
    assert any(m.rule_id == 'M1_SE' for m in res_se.markers)

    # Wide metal cut violation: 1x1 via on 600nm wide M1 plate
    w_wc = make_workspace(tech, [rect(-300, -300, 300, 300), Shape(kind='stdVia', origin=(0, 0), via_definition='V12')])
    res_wc = run_drc(w_wc, tech, adv_drc, ROI)
    assert any(m.rule_id == 'V1_WC' for m in res_wc.markers)


def test_skinny_l_bend_does_not_false_trigger_prl_or_wide_metal_cuts():
    tech = make_tech()
    drc = DrcProfile(
        id='drc',
        technology_fingerprint=tech.native_fingerprint,
        rules=(
            Rule(id='M1_W', kind='width', layer='M1', value=0.09),
            Rule(id='M1_S', kind='spacing', layer='M1', value=0.09),
            Rule(id='M2_W', kind='width', layer='M2', value=0.10),
            Rule(id='M2_S', kind='spacing', layer='M2', value=0.10),
        ),
        advanced_rules=AdvancedRules(
            prl_spacing=(PrlSpacingRule(id='M1_PRL', layer='M1', min_width_um=0.40, parallel_run_length_um=0.40, spacing_um=0.18),),
            wide_metal_cuts=(WideMetalCutRule(id='V1_WM', cut_layer='VIA1', metal_layer='M1', min_metal_width_um=0.50, min_cuts=2),),
        ),
    )
    # 0.18um L-bend wire whose bounding box is 1.0um x 1.0um, adjacent at 0.11um (<0.18um PRL) + 1x1 V12
    l_path = Shape(kind='path', lpp=('M1', 'drawing'), width=180, points=[(200, 200), (200, 1200), (1200, 1200)], style='extendExtend', net_intent='N1')
    nb = Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((400, 200), (580, 1000)), net_intent='N2')
    via = Shape(kind='stdVia', via_definition='V12', origin=(200, 1200), net_intent='N1')
    w = Workspace(
        profile_id=tech.id,
        baseline=Snapshot(
            library='L', cell='C', library_path='/tmp/L', session='s', counter='1', dirty=False,
            technology_fingerprint=tech.native_fingerprint, dbu_per_micron=tech.dbu_per_micron, grid=tech.grid,
            objects={
                'l': Object(uid='l', native_id='l', kind='path', shape=l_path, bbox=((110, 110), (1290, 1290))),
                'n': Object(uid='n', native_id='n', kind='rect', shape=nb, bbox=nb.bbox),
                'v': Object(uid='v', native_id='v', kind='stdVia', shape=via, bbox=((120, 1120), (280, 1280))),
            },
            pins=[],
        ),
    )
    res = run_drc(w, tech, drc, Region(bbox=((0, 0), (2000, 2000))))
    assert not any(m.rule_id in ('M1_PRL', 'V1_WM') for m in res.markers)


def test_short_edge_fill_repairs_convex_5nm_step_against_fixed_pad():
    from colayout_lite.autoroute.cleanroute.model import RoutingModel
    from colayout_lite.autoroute.cleanroute.post_route import short_edge_fill
    from colayout_lite.autoroute.cleanroute.rules import RuleChecker, count_violations
    from colayout_lite.autoroute.models import LayerRule, Material, RoutingProblem
    from colayout_lite.model import digest
    from shapely.geometry import box, mapping
    tech = make_tech()
    prob = RoutingProblem(
        request_id='r', source_digest=digest('s'), workspace_id='w', revision=0, region_id='reg', region_name='reg',
        bounds=((0, 0), (2000, 2000)), dbu_per_micron=1000, grid=5,
        layers=(LayerRule(name='M1', width=180, spacing=90.0, minimum_area=0.0, short_edge={'id': 'SE', 'min_edge': 90.0, 'max_consecutive': 1}),),
        vias=(), pins=(), barriers=(), groups=(),
        materials=(Material(layer='M1', geometry=mapping(box(200, 200, 290, 600)), net='N', owner='dev'),),
    )
    m = RoutingModel(prob)
    m.add_routing_shape(Shape(kind='path', lpp=('M1', 'drawing'), width=180, points=[(295, 285), (1000, 285)], style='extendExtend', net_intent='N'))
    c = RuleChecker(m)
    assert count_violations(c.check_all(layers={'M1'}, nets={'N'})).get('SHORT_EDGE', 0) > 0
    assert short_edge_fill(m, c) >= 1
    assert count_violations(c.check_all(layers={'M1'}, nets={'N'})).get('SHORT_EDGE', 0) == 0
    for s in m.routing_shapes:
        if s and s.kind == 'rect':
            (ax0, ay0), (ax1, ay1) = s.bbox
            assert min(ax1 - ax0, ay1 - ay0) >= 90


def test_upgrade_cut_arrays_upgrades_branch_via_within_distance_and_boundary_pin():
    from colayout_lite.autoroute.cleanroute.model import RoutingModel
    from colayout_lite.autoroute.cleanroute.post_route import upgrade_cut_arrays
    from colayout_lite.autoroute.cleanroute.rules import RuleChecker
    from colayout_lite.autoroute.models import LayerRule, Material, RoutingProblem, ViaRule
    from colayout_lite.model import digest
    from shapely.geometry import box, mapping
    tech = make_tech()
    via_rule = ViaRule(
        name='V12', cut_layer='VIA1',
        footprints=(
            {'layer': 'M1', 'geometry': mapping(box(-90, -90, 90, 90))},
            {'layer': 'M2', 'geometry': mapping(box(-90, -90, 90, 90))},
            {'layer': 'VIA1', 'geometry': mapping(box(-50, -50, 50, 50))},
        ),
        cut_spacing=100.0, layer1='M1', layer2='M2',
        cut_width=100, cut_height=100, cut_spacing_xy=(120, 120),
        layer1_enc=(40, 40), layer2_enc=(40, 40), allow_array=True,
    )
    prob = RoutingProblem(
        request_id='r', source_digest=digest('s'), workspace_id='w', revision=0, region_id='reg', region_name='reg',
        bounds=((0, 0), (5000, 5000)), dbu_per_micron=1000, grid=5,
        layers=(
            LayerRule(
                name='M1', width=180, spacing=90.0, minimum_area=0.0,
                wide_metal_min_cuts=({'id': 'V1', 'cut_layer': 'VIA1', 'min_metal_width': 300.0, 'min_cuts': 2, 'within': 800.0},),
            ),
            LayerRule(
                name='M2', width=180, spacing=100.0, minimum_area=0.0,
                wide_metal_min_cuts=({'id': 'V1', 'cut_layer': 'VIA1', 'min_metal_width': 300.0, 'min_cuts': 2, 'within': 800.0},),
            ),
        ),
        vias=(via_rule,),
        pins=({'id': 'lp1', 'name': 'N', 'net': 'N', 'owner': 'reg', 'local': True,
               'figures': [{'layer': 'M2', 'geometry': mapping(box(4850, 2000, 5000, 2640))}]},),
        barriers=(), groups=(),
        materials=(Material(layer='M1', geometry=mapping(box(500, 500, 900, 1500)), net='N', owner='ring'),),
    )
    m = RoutingModel(prob)
    m.add_routing_shape(Shape(kind='path', lpp=('M1', 'drawing'), width=180, points=[(700, 1000), (1300, 1000)], style='extendExtend', net_intent='N'))
    m.add_routing_shape(Shape(kind='stdVia', via_definition='V12', origin=(1300, 1000), net_intent='N'))
    m.add_routing_shape(Shape(kind='stdVia', via_definition='V12', origin=(4905, 2320), net_intent='N'))
    c = RuleChecker(m)
    assert upgrade_cut_arrays(m, c) == 2
    vias = [s for s in m.routing_shapes if s and s.kind == 'stdVia']
    assert all((v.via_parameters.get('cutRows', 1) * v.via_parameters.get('cutColumns', 1)) >= 2 for v in vias)


def test_connected_skinny_finger_on_wide_ring_does_not_false_trigger_prl():
    tech = make_tech()
    drc = DrcProfile(
        id='drc',
        technology_fingerprint=tech.native_fingerprint,
        rules=(
            Rule(id='M1_W', kind='width', layer='M1', value=0.09),
            Rule(id='M1_S', kind='spacing', layer='M1', value=0.09),
        ),
        advanced_rules=AdvancedRules(
            prl_spacing=(PrlSpacingRule(id='M1_PRL', layer='M1', min_width_um=0.205, parallel_run_length_um=0.38, spacing_um=0.11),),
        ),
    )
    ring = Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((0, 0), (500, 2000)), net_intent='VSS')
    strap = Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((500, 900), (2000, 990)), net_intent='VSS')
    other = Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((1000, 1080), (2000, 1170)), net_intent='SIG')
    w = Workspace(
        profile_id=tech.id,
        baseline=Snapshot(
            library='L', cell='C', library_path='/tmp/L', session='s', counter='1', dirty=False,
            technology_fingerprint=tech.native_fingerprint, dbu_per_micron=tech.dbu_per_micron, grid=tech.grid,
            objects={
                'r': Object(uid='r', native_id='r', kind='rect', shape=ring, bbox=ring.bbox),
                's': Object(uid='s', native_id='s', kind='rect', shape=strap, bbox=strap.bbox),
                'o': Object(uid='o', native_id='o', kind='rect', shape=other, bbox=other.bbox),
            },
            pins=[],
        ),
    )
    res = run_drc(w, tech, drc, Region(bbox=((0, 0), (2500, 2500))))
    assert not any(m.rule_id == 'M1_PRL' for m in res.markers)


def test_hidden_net_proofs_includes_top_level_terminal_shapes():
    from colayout_lite.autoroute.scope_materials import hidden_net_proofs, proven_net
    from colayout_lite.materials import extract
    from colayout_lite.drc.models import Region
    from colayout_lite.local_models import LocalData
    from colayout_lite.regions.models import OperationRegion
    tech = make_tech()
    pin_shape = Shape(kind='rect', lpp=('M3', 'drawing'), bbox=((400, 1000), (680, 1280)))
    vss_shape = Shape(kind='rect', lpp=('M3', 'drawing'), bbox=((400, -280), (680, 0)))
    w = Workspace(
        profile_id=tech.id,
        baseline=Snapshot(
            library='L', cell='C', library_path='/tmp/L', session='s', counter='1', dirty=False,
            technology_fingerprint=tech.native_fingerprint, dbu_per_micron=tech.dbu_per_micron, grid=tech.grid,
            objects={
                'pin_u': Object(uid='pin_u', native_id='pin_u', kind='rect', shape=pin_shape, bbox=pin_shape.bbox, observed_net='VDD'),
                'vss_u': Object(uid='vss_u', native_id='vss_u', kind='rect', shape=vss_shape, bbox=vss_shape.bbox, observed_net='VSS'),
            },
            pins=[],
            terminals=[
                ['VDD', 'inputOutput', 'VDD', [['VDD', 'rect', ['pin_u']]]],
                ['VSS', 'inputOutput', 'VSS', [['VSS', ['top', 'bottom'], []]]],
            ],
        ),
        local_data=LocalData(
            regions={'reg': OperationRegion(id='reg', name='Top', bbox=((0, 0), (1000, 1000)), object_uids=())}
        ),
    )
    proofs = hidden_net_proofs(w, tech, 'reg')
    physical, _, _, _, _ = extract(w, tech, Region(bbox=((0, 0), (1000, 1000))), halo=200)
    vdd_rows = [r for r in physical if r.owner == 'pin_u' and r.layer == 'M3']
    vss_rows = [r for r in physical if r.owner == 'vss_u' and r.layer == 'M3']
    assert len(vdd_rows) == 1 and proven_net(proofs, vdd_rows[0]) == 'VDD'
    assert len(vss_rows) == 1 and proven_net(proofs, vss_rows[0]) == 'VSS'


def test_upgrade_cut_arrays_uses_cut_box_not_center_for_within_distance():
    from colayout_lite.autoroute.cleanroute.model import RoutingModel
    from colayout_lite.autoroute.cleanroute.post_route import upgrade_cut_arrays
    from colayout_lite.autoroute.cleanroute.rules import RuleChecker
    from colayout_lite.autoroute.models import LayerRule, Material, RoutingProblem, ViaRule
    from colayout_lite.model import digest
    from shapely.geometry import box, mapping
    via_rule = ViaRule(
        name='V34', cut_layer='VIA3',
        footprints=(
            {'layer': 'M3', 'geometry': mapping(box(-90, -90, 90, 90))},
            {'layer': 'M4', 'geometry': mapping(box(-90, -90, 90, 90))},
            {'layer': 'VIA3', 'geometry': mapping(box(-50, -50, 50, 50))},
        ),
        cut_spacing=100.0, layer1='M3', layer2='M4',
        cut_width=100, cut_height=100, cut_spacing_xy=(120, 120),
        layer1_enc=(40, 40), layer2_enc=(40, 40), allow_array=True,
    )
    prob = RoutingProblem(
        request_id='r', source_digest=digest('s'), workspace_id='w', revision=0, region_id='reg', region_name='reg',
        bounds=((0, 0), (5000, 5000)), dbu_per_micron=1000, grid=5,
        layers=(
            LayerRule(
                name='M3', width=180, spacing=100.0, minimum_area=0.0,
                wide_metal_min_cuts=({'id': 'V3', 'cut_layer': 'VIA3', 'min_metal_width': 301.0, 'min_cuts': 2, 'within': 800.0},),
            ),
            LayerRule(name='M4', width=180, spacing=100.0, minimum_area=0.0),
        ),
        vias=(via_rule,),
        pins=(), barriers=(), groups=(),
        # Wide M3 plate at y=[2000, 2640]: via at y=1180 has center dist 820nm (>800) but cut top edge 1230 has dist 770nm (<=800).
        materials=(Material(layer='M3', geometry=mapping(box(1000, 2000, 1360, 2640)), net='N', owner='pin'),),
    )
    m = RoutingModel(prob)
    m.add_routing_shape(Shape(kind='rect', lpp=('M3', 'drawing'), bbox=((1090, 1090), (1270, 2000)), net_intent='N'))
    m.add_routing_shape(Shape(kind='rect', lpp=('M4', 'drawing'), bbox=((1090, 500), (1270, 1270)), net_intent='N'))
    m.add_routing_shape(Shape(kind='stdVia', via_definition='V34', origin=(1180, 1180), net_intent='N'))
    c = RuleChecker(m)
    assert upgrade_cut_arrays(m, c) == 1
    vias = [s for s in m.routing_shapes if s and s.kind == 'stdVia']
    assert (vias[0].via_parameters.get('cutRows', 1) * vias[0].via_parameters.get('cutColumns', 1)) >= 2


def test_upgrade_cut_arrays_heals_temporary_same_net_notch():
    from colayout_lite.autoroute.cleanroute.model import RoutingModel
    from colayout_lite.autoroute.cleanroute.post_route import upgrade_cut_arrays
    from colayout_lite.autoroute.cleanroute.rules import RuleChecker, count_violations
    from colayout_lite.autoroute.models import LayerRule, RoutingProblem, ViaRule
    from colayout_lite.model import digest
    from shapely.geometry import box, mapping
    via_rule = ViaRule(
        name='V34', cut_layer='VIA3',
        footprints=(
            {'layer': 'M3', 'geometry': mapping(box(-90, -90, 90, 90))},
            {'layer': 'M4', 'geometry': mapping(box(-90, -90, 90, 90))},
            {'layer': 'VIA3', 'geometry': mapping(box(-50, -50, 50, 50))},
        ),
        cut_spacing=100.0, layer1='M3', layer2='M4',
        cut_width=100, cut_height=100, cut_spacing_xy=(120, 120),
        layer1_enc=(40, 40), layer2_enc=(40, 40), allow_array=True,
    )
    prob = RoutingProblem(
        request_id='r', source_digest=digest('s'), workspace_id='w', revision=0, region_id='reg', region_name='reg',
        bounds=((0, 0), (5000, 5000)), dbu_per_micron=1000, grid=5,
        layers=(
            LayerRule(name='M3', width=180, spacing=100.0, minimum_area=0.0),
            LayerRule(
                name='M4', width=180, spacing=100.0, minimum_area=0.0,
                wide_metal_min_cuts=({'id': 'V4', 'cut_layer': 'VIA3', 'min_metal_width': 301.0, 'min_cuts': 2, 'within': 800.0},),
            ),
        ),
        vias=(via_rule,),
        pins=(), barriers=(), groups=(), materials=(),
    )
    m = RoutingModel(prob)
    # Wide M4 plate across [1000..1410] x [1200..2200] + adjacent 2x1 via at (1320, 1290) and 1x1 via at (1090, 1390).
    # Upgrading (1090, 1390) to 2x1 creates M3/M4 notch between x=1180 and x=1230 (gap=50nm < 100nm) that notch_fill heals.
    m.add_routing_shape(Shape(kind='rect', lpp=('M4', 'drawing'), bbox=((1000, 1200), (1410, 2200)), net_intent='N'))
    m.add_routing_shape(Shape(kind='rect', lpp=('M3', 'drawing'), bbox=((1000, 1300), (1410, 1480)), net_intent='N'))
    m.add_routing_shape(Shape(kind='stdVia', via_definition='V34', origin=(1320, 1290), via_parameters={'cutRows': 2, 'cutColumns': 1}, net_intent='N'))
    m.add_routing_shape(Shape(kind='stdVia', via_definition='V34', origin=(1090, 1390), net_intent='N'))
    c = RuleChecker(m)
    assert upgrade_cut_arrays(m, c) == 1
    vias = [s for s in m.routing_shapes if s and s.kind == 'stdVia']
    assert all((v.via_parameters.get('cutRows', 1) * v.via_parameters.get('cutColumns', 1)) >= 2 for v in vias)
    assert count_violations(c.check_all(layers={'M3', 'M4'}, nets={'N'})) == {}
