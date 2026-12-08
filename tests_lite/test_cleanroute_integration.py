from types import SimpleNamespace
from colayout_lite.agent_tools.session import AgentSession
from colayout_lite.autoroute.builtin import ALGORITHMS, generate
from colayout_lite.autoroute.service import RoutingSession
from colayout_lite.autoroute.snapshot import prepare
from colayout_lite.autoroute.validation import validate
from colayout_lite.drc.models import DrcProfile, Rule
from colayout_lite.editor import Editor
from colayout_lite.local_models import AnalogRoutingIntent, LocalData, LocalPin
from colayout_lite.model import Object, Shape, Snapshot, Workspace
from colayout_lite.regions.actions import RegionActions
from tests_lite.test_cleanroute_rules import make_tech


def _region_routing_setup(tmp_path):
    tech = make_tech()
    drc = DrcProfile(
        id='drc',
        technology_fingerprint=tech.native_fingerprint,
        rules=(
            Rule(id='M1_W', kind='width', layer='M1', value=0.1),
            Rule(id='M1_S', kind='spacing', layer='M1', value=0.1),
            Rule(id='M1_A', kind='area', layer='M1', value=0.042),
            Rule(id='M2_W', kind='width', layer='M2', value=0.1),
            Rule(id='M2_S', kind='spacing', layer='M2', value=0.1),
            Rule(id='M2_A', kind='area', layer='M2', value=0.052),
            Rule(id='V1_S', kind='spacing', layer='VIA1', value=0.1),
            Rule(id='V1_E1', kind='enclosure', layer='VIA1', other_layer='M1', value=0.04),
            Rule(id='V1_E2', kind='enclosure', layer='VIA1', other_layer='M2', value=0.04),
        ),
    )
    p1 = Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((200, 200), (500, 400)), net_intent='SIG')
    p2 = Shape(kind='rect', lpp=('M1', 'drawing'), bbox=((1500, 1200), (1800, 1400)), net_intent='SIG')
    w = Workspace(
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
            objects={
                'o1': Object(uid='o1', native_id='o1', kind='rect', shape=p1, bbox=p1.bbox),
                'o2': Object(uid='o2', native_id='o2', kind='rect', shape=p2, bbox=p2.bbox),
            },
            pins=[
                {'id': 'bp1', 'label': 'SIG1', 'net': 'SIG', 'lpp': ['M1', 'drawing'], 'bbox': [[200, 200], [500, 400]]},
                {'id': 'bp2', 'label': 'SIG2', 'net': 'SIG', 'lpp': ['M1', 'drawing'], 'bbox': [[1500, 1200], [1800, 1400]]},
            ],
        ),
    )
    from colayout_lite.circuit.models import CircuitContext, LayoutConnectivity, NativeCheck, Terminal, ViewRef
    from colayout_lite.regions.models import InterfacePin, OperationRegion
    edge_pin = InterfacePin(id='ip_sig', name='SIG', net='SIG', lpp=('M1', 'drawing'), bbox=((2450, 1200), (2550, 1300)), fixed=True)
    region = OperationRegion(
        id='R',
        name='ota',
        bbox=((0, 0), (2500, 2000)),
        object_uids=('o1', 'o2'),
        pins={'ip_sig': edge_pin},
        interface_policy='reference_v2',
    )
    src = ViewRef(library='L', cell='C', view='layout', session='s', counter='1')
    sch_src = ViewRef(library='L', cell='C', view='schematic', session='s', counter='1')
    lc = LayoutConnectivity(
        source=src,
        instances={},
        ports={'SIG1': Terminal(name='SIG1', net='SIG'), 'SIG2': Terminal(name='SIG2', net='SIG')},
    )
    cc = CircuitContext(
        source=sch_src,
        instances={},
        ports={'SIG1': Terminal(name='SIG1', net='SIG'), 'SIG2': Terminal(name='SIG2', net='SIG')},
        bindings=(),
        native_check=NativeCheck(report='ok'),
    )
    w = w.model_copy(
        update={
            'layout_connectivity': lc,
            'circuit': cc,
            'local_data': LocalData(
                regions={'R': region},
                analog_routing_intents={'R': AnalogRoutingIntent(matched_pairs=(), supply_nets=(), output_nets=('SIG',))},
            ),
        }
    )
    e = Editor(w, tech, scope_id='R')
    return e, drc, 'R'


def test_cleanroute_registered_and_end_to_end_validate_apply_undo(tmp_path):
    assert 'builtin.cleanroute' in ALGORITHMS
    e, drc, rid = _region_routing_setup(tmp_path)
    problem = prepare(e.w, e.profile, drc, rid, layers=['M1', 'M2'])
    assert problem.schema_version == 'colayout-routing-problem-3'
    assert problem.analog_intent['output_nets'] == ['SIG']

    result = generate(problem, 'builtin.cleanroute', count=1)
    assert len(result.candidates) == 1
    report = validate(e.w, e.profile, drc, problem, result.candidates[0])
    assert report['status'] == 'ready', report

    # Test RoutingSession apply and undo
    session = RoutingSession(e, drc, rid, tmp_path / 'jobs', layers=['M1', 'M2'])
    from colayout_lite.autoroute.plugins import Registry
    algos = Registry(tmp_path / 'reg.json').resolve(['builtin.cleanroute'])
    cands = session.generate(algos)
    ready = next(c for c in cands if c.validation['status'] == 'ready')
    before_rev = e.w.revision
    applied = session.apply(e, ready.id, drc)
    assert not applied['no_op'] and e.w.revision > before_rev
    e.undo()
    assert len(e.w.operations) == 0


def test_agent_autoroute_gate_covers_cleanroute(tmp_path):
    e, drc, rid = _region_routing_setup(tmp_path)
    enabled = False
    session = AgentSession(e, lambda: drc, tmp_path / 'agent', autoroute_enabled=lambda: enabled)
    try:
        token = session.invoke('claim_region', {'region_id': rid, 'agent_name': 'layout'}, client_id='layout')['result']['session_token']
        res = session.invoke(
            'route_region',
            {'session_token': token, 'action': 'generate', 'algorithms': ['builtin.cleanroute'], 'expected_revision': e.w.revision},
            client_id='layout',
        )
        assert res['error']['code'] == 'AGENT_AUTOROUTE_DISABLED'
        enabled = True
        tools = {r['name']: r for r in session.invoke('tools', {}, client_id='layout')['result']['tools']}
        assert 'builtin.cleanroute' in tools['route_region']['input_schema']['properties']['algorithms']['items']['enum']
    finally:
        session.close()
