"""IR-drop isolation: current-mirror group extraction, fenced supply branches, and heavy trunks."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import ceil

from ...model import Shape
from .model import RectObj, RoutingModel, snap_round
from .rules import RuleChecker


@dataclass(frozen=True)
class DeviceInfo:
    uid: str
    name: str
    terminals: dict[str, str]  # e.g. {'D': net, 'G': net, 'S': net, 'B': net}
    bounds: tuple[int, int, int, int] | None
    current_ua: float


@dataclass(frozen=True)
class SupplyBranch:
    branch_id: str
    supply_net: str
    gate_net: str | None
    devices: tuple[DeviceInfo, ...]
    total_current_ua: float
    is_mirror_group: bool
    is_heavy: bool


def _collect_devices(problem, analog_intent: dict) -> dict[str, DeviceInfo]:
    currents = {str(k): float(v) for k, v in analog_intent.get('device_currents_ua', {}).items()}
    ref_instances = problem.reference.get('instances', {})
    bindings = problem.reference.get('bindings', [])
    uid_to_ref: dict[str, dict] = {}
    for b in bindings:
        uid = b.get('layout_uid')
        paths = b.get('schematic_paths', ())
        if uid and paths:
            qname = '/'.join(
                p['instance'] + (f"[{p['member']},{p['row']},{p['column']}]" if (p.get('member'), p.get('row'), p.get('column')) != (0, 0, 0) else '')
                for p in paths[0]
            )
            if qname in ref_instances:
                uid_to_ref[uid] = ref_instances[qname]

    devices: dict[str, DeviceInfo] = {}
    for dev in problem.devices:
        uid = dev['id']
        name = str(dev.get('name') or uid)
        terms: dict[str, str] = {}
        for tname, tnet in (dev.get('terminals') or {}).items():
            if tnet:
                terms[tname.upper()] = tnet
        ref = uid_to_ref.get(uid) or ref_instances.get(name)
        if not terms and ref:
            for row in ref.get('reference_nets', ()):
                if row.get('net'):
                    terms[str(row['terminal']).upper()] = row['net']
            if not terms:
                for tname, tval in (ref.get('terminals') or {}).items():
                    if isinstance(tval, dict) and tval.get('net'):
                        terms[tname.upper()] = tval['net']
        raw_bounds = dev.get('bounds')
        b = (int(raw_bounds[0][0]), int(raw_bounds[0][1]), int(raw_bounds[1][0]), int(raw_bounds[1][1])) if raw_bounds else None
        cur = abs(currents.get(uid, currents.get(name, 0.0)))
        devices[uid] = DeviceInfo(uid=uid, name=name, terminals=terms, bounds=b, current_ua=cur)
    return devices


def extract_mirror_groups(problem, supply_net: str, analog_intent: dict) -> list[SupplyBranch]:
    """Identify reference transistors (direct or 1-hop cascode diode connection) and group mirror members."""
    devices = _collect_devices(problem, analog_intent)
    # Devices participating on `supply_net` via S or D (ignoring pure bulk ties unless no S/D)
    supply_devs: list[DeviceInfo] = []
    for d in devices.values():
        if d.terminals.get('S') == supply_net or d.terminals.get('D') == supply_net:
            supply_devs.append(d)

    if not supply_devs:
        return []

    # Map intermediate node -> devices whose S or D connects to it
    node_to_devs: dict[str, list[DeviceInfo]] = defaultdict(list)
    for d in devices.values():
        for role in ('S', 'D'):
            n = d.terminals.get(role)
            if n and n != supply_net:
                node_to_devs[n].append(d)

    # Identify reference devices whose D or S reaches their own G directly or via 1 transistor channel
    mirror_gate_nets: set[str] = set()
    for d in supply_devs:
        g_net = d.terminals.get('G')
        if not g_net:
            continue
        other_term = d.terminals.get('D') if d.terminals.get('S') == supply_net else d.terminals.get('S')
        if not other_term:
            continue
        if other_term == g_net:
            mirror_gate_nets.add(g_net)
            continue
        # 1-hop cascode diode connection (e.g. M9.D -> PMID_L -> M7.S -> M7.D == X == M9.G)
        for hop in node_to_devs.get(other_term, ()):
            if hop.uid == d.uid:
                continue
            hop_other = hop.terminals.get('D') if hop.terminals.get('S') == other_term else hop.terminals.get('S')
            if hop_other == g_net:
                mirror_gate_nets.add(g_net)
                break

    by_gate: dict[str, list[DeviceInfo]] = defaultdict(list)
    standalone: list[DeviceInfo] = []
    for d in supply_devs:
        g_net = d.terminals.get('G')
        if g_net and g_net in mirror_gate_nets:
            by_gate[g_net].append(d)
        else:
            standalone.append(d)

    total_supply_current = sum(d.current_ua for d in supply_devs)
    heavy_ratio = float(analog_intent.get('heavy_branch_ratio', 0.25))

    branches: list[SupplyBranch] = []
    for g_net, devs in sorted(by_gate.items()):
        cur = sum(d.current_ua for d in devs)
        is_heavy = total_supply_current > 0 and cur >= heavy_ratio * total_supply_current and len(devs) == 1
        branches.append(
            SupplyBranch(
                branch_id=f'mirror:{supply_net}:{g_net}',
                supply_net=supply_net,
                gate_net=g_net,
                devices=tuple(devs),
                total_current_ua=cur,
                is_mirror_group=len(devs) > 1,
                is_heavy=is_heavy,
            )
        )
    for d in standalone:
        is_heavy = total_supply_current > 0 and d.current_ua >= heavy_ratio * total_supply_current
        branches.append(
            SupplyBranch(
                branch_id=f'dev:{supply_net}:{d.uid}',
                supply_net=supply_net,
                gate_net=d.terminals.get('G'),
                devices=(d,),
                total_current_ua=d.current_ua,
                is_mirror_group=False,
                is_heavy=is_heavy,
            )
        )
    branches.sort(key=lambda b: (-b.total_current_ua, b.branch_id))
    return branches


def find_entry_pin(model: RoutingModel, net: str, analog_intent: dict):
    """Select the supply net's entry pin (explicit override or top-level port pin)."""
    explicit = analog_intent.get('entry_pins', {}).get(net)
    candidates = [p for p in model.problem.pins if p.get('net') == net]
    if explicit:
        for p in candidates:
            if p['id'] == explicit or p.get('name') == explicit:
                return p
    # Prefer local/top port pins over device pins
    local_pins = [p for p in candidates if p.get('local')]
    if local_pins:
        return local_pins[0]
    return candidates[0] if candidates else None


def _via_stack(model: RoutingModel, start_idx: int, end_idx: int) -> list[tuple[int, object]] | None:
    if start_idx == end_idx:
        return []
    step = 1 if end_idx > start_idx else -1
    chain = []
    cur = start_idx
    while cur != end_idx:
        nxt = cur + step
        via = next((v for j, v in model.transitions.get(cur, ()) if j == nxt), None)
        if via is None:
            return None
        chain.append((nxt, via))
        cur = nxt
    return chain


def _best_cut_array(via, checker: RuleChecker, net: str, pt: tuple[int, int], max_dim: int = 3) -> tuple[int, int] | None:
    if not via.allow_array:
        return (1, 1) if not checker.check_via_move(net, pt, via, rows=1, cols=1) else None
    for dim in range(max_dim, 0, -1):
        for rows, cols in ((dim, dim), (dim, max(1, dim - 1)), (max(1, dim - 1), dim)):
            if not checker.check_via_move(net, pt, via, rows=rows, cols=cols):
                return (rows, cols)
    return None


def reserve_trunk(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    pin_rects: list[tuple[str, tuple[int, int, int, int]]],
    entry_rect: tuple[str, tuple[int, int, int, int]],
) -> list[Shape]:
    """Reserve a low-resistance upper-layer trunk with stacked multi-cut vias before routing."""
    if len(model.layer_names) < 2 or not pin_rects:
        return []
    top_idx = len(model.layer_names) - 1
    top_layer = model.layer_names[top_idx]
    top_rule = model.rules[top_layer]
    grid = model.grid

    entry_layer, (ex0, ey0, ex1, ey1) = entry_rect
    entry_pt = (snap_round((ex0 + ex1) / 2, grid), snap_round((ey0 + ey1) / 2, grid))
    entry_idx = model.layer_index.get(entry_layer, 0)

    # Pick representative point on device pins
    p_layer, (px0, py0, px1, py1) = pin_rects[0]
    p_pt = (snap_round((px0 + px1) / 2, grid), snap_round((py0 + py1) / 2, grid))
    p_idx = model.layer_index.get(p_layer, 0)

    # Try upper layers from highest down until a legal stacked-via + wide-wire trunk fits
    for target_idx in range(top_idx, max(entry_idx, p_idx), -1):
        target_layer = model.layer_names[target_idx]
        target_rule = model.rules[target_layer]
        stack_p = _via_stack(model, p_idx, target_idx)
        stack_e = _via_stack(model, entry_idx, target_idx)
        if stack_p is None or stack_e is None:
            continue

        shapes: list[Shape] = []
        plate_widths: list[int] = [target_rule.width]
        ok = True
        for pt, stack in ((p_pt, stack_p), (entry_pt, stack_e)):
            for _nxt_idx, via in stack:
                dims = _best_cut_array(via, checker, net, pt, max_dim=2)
                if dims is None:
                    ok = False
                    break
                r, c = dims
                params = {'cutRows': r, 'cutColumns': c} if (r > 1 or c > 1) else {}
                shapes.append(Shape(kind='stdVia', origin=pt, via_definition=via.name, via_parameters=params, net_intent=net))
                if via.cut_width and via.cut_spacing_xy and via.layer1_enc and via.layer2_enc:
                    plate_w = c * via.cut_width + (c - 1) * via.cut_spacing_xy[0] + 2 * via.layer2_enc[0]
                    plate_h = r * via.cut_height + (r - 1) * via.cut_spacing_xy[1] + 2 * via.layer2_enc[1]
                    plate_widths.append(max(plate_w, plate_h))
            if not ok:
                break
        if not ok:
            continue

        trunk_w = snap_round(max(plate_widths), max(2, grid))
        if trunk_w % 2:
            trunk_w += grid if grid % 2 else 2
        # Try L-bends on target layer
        for bend in ((entry_pt[0], p_pt[1]), (p_pt[0], entry_pt[1])):
            pts = (p_pt, bend, entry_pt) if p_pt != bend and bend != entry_pt else (p_pt, entry_pt)
            if all(not checker.check_segment_move(net, target_layer, a, b, width=trunk_w) for a, b in zip(pts, pts[1:])):
                shapes.append(
                    Shape(kind='path', lpp=(target_layer, 'drawing'), width=trunk_w, points=pts, style='extendExtend', net_intent=net)
                )
                for s in shapes:
                    model.add_routing_shape(s)
                return shapes
    return []
