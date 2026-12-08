"""Symmetric routing for matched signal pairs and self-mirrored nets."""
from __future__ import annotations

from ...model import LiteError, Shape
from ..geometry import shape_figures
from .model import RoutingModel, geom_to_rect_tuples, snap_round
from .rules import RuleChecker, ViolationRecord, count_violations
from .search import route_net_tree


def infer_symmetry_axis(model: RoutingModel, analog_intent: dict) -> tuple[str, int] | None:
    """Return ('x', axis_dbu) or ('y', axis_dbu) if explicitly configured or inferable from matched pairs."""
    explicit = analog_intent.get('symmetry_axis_dbu')
    if explicit is not None:
        return ('x', snap_round(int(explicit), model.grid))

    pairs = analog_intent.get('matched_pairs', ())
    if not pairs:
        return None
    centers_x: list[float] = []
    pin_centers_by_net: dict[str, list[tuple[float, float]]] = {}
    for pin in model.problem.pins:
        net = pin.get('net')
        if not net:
            continue
        for fig in pin.get('figures', ()):
            for x0, y0, x1, y1 in geom_to_rect_tuples(
                __import__('colayout_lite.autoroute.geometry', fromlist=['decode']).decode(fig['geometry'])
            ):
                pin_centers_by_net.setdefault(net, []).append(((x0 + x1) / 2.0, (y0 + y1) / 2.0))
    for a, b in pairs:
        pa = pin_centers_by_net.get(a)
        pb = pin_centers_by_net.get(b)
        if pa and pb:
            ax = sum(p[0] for p in pa) / len(pa)
            bx = sum(p[0] for p in pb) / len(pb)
            centers_x.append((ax + bx) / 2.0)
    if not centers_x:
        return None
    return ('x', snap_round(sum(centers_x) / len(centers_x), model.grid))


def mirror_shape(shape: Shape, axis_kind: str, axis_dbu: int, target_net: str, grid: int) -> Shape:
    def mx(x: int) -> int:
        return snap_round(2 * axis_dbu - x, grid)

    def my(y: int) -> int:
        return snap_round(2 * axis_dbu - y, grid)

    if shape.kind == 'stdVia':
        ox, oy = shape.origin
        new_origin = (mx(ox), oy) if axis_kind == 'x' else (ox, my(oy))
        return shape.model_copy(update={'origin': new_origin, 'net_intent': target_net})
    if shape.kind == 'rect':
        (x0, y0), (x1, y1) = shape.bbox
        if axis_kind == 'x':
            nx0, nx1 = sorted((mx(x0), mx(x1)))
            bbox = ((nx0, y0), (nx1, y1))
        else:
            ny0, ny1 = sorted((my(y0), my(y1)))
            bbox = ((x0, ny0), (x1, ny1))
        return shape.model_copy(update={'bbox': bbox, 'net_intent': target_net})
    pts = tuple((mx(px), py) if axis_kind == 'x' else (px, my(py)) for px, py in shape.points)
    return shape.model_copy(update={'points': pts, 'net_intent': target_net})


def _mirrors_pass_local(model: RoutingModel, checker: RuleChecker, mirrored: list[Shape], target_net: str) -> bool:
    for s in mirrored:
        if s.kind == 'stdVia':
            via = model.vias.get(s.via_definition)
            if via is None:
                return False
            rows = int(s.via_parameters.get('cutRows', 1)) if s.via_parameters else 1
            cols = int(s.via_parameters.get('cutColumns', 1)) if s.via_parameters else 1
            if checker.check_via_move(target_net, s.origin, via, rows=rows, cols=cols, tier=0):
                return False
        elif s.kind == 'rect':
            (x0, y0), (x1, y1) = s.bbox
            if checker.check_rect(target_net, s.lpp[0], (x0, y0, x1, y1), tier=0):
                return False
        else:
            layer = s.lpp[0]
            for a, b in zip(s.points, s.points[1:]):
                if checker.check_segment_move(target_net, layer, a, b, width=s.width, tier=0):
                    return False
    return True


def _non_degrading_final(
    sym_counts: dict[str, int],
    ord_counts: dict[str, int],
) -> bool:
    for rule_id, cnt in sym_counts.items():
        if cnt > ord_counts.get(rule_id, 0):
            return False
    return True


def _snapshot_indices(model: RoutingModel) -> int:
    return len(model.routing_shapes)


def _rollback_from(model: RoutingModel, mark: int) -> None:
    for idx in range(mark, len(model.routing_shapes)):
        model.remove_routing_shape(idx)


def route_matched_pair(
    model: RoutingModel,
    checker: RuleChecker,
    net_a: str,
    net_b: str,
    groups_a: list,
    groups_b: list,
    coarse_step: int,
    axis: tuple[str, int] | None,
    *,
    preference: int = 0,
) -> tuple[list[Shape], list[dict], list[ViolationRecord]]:
    """Route matched pair; accept symmetric mirror only if A* moves and final checks match/beat ordinary."""
    if axis is None:
        sa, da, ta = route_net_tree(model, checker, net_a, groups_a, coarse_step, preference=preference)
        sb, db, tb = route_net_tree(model, checker, net_b, groups_b, coarse_step, preference=preference)
        return sa + sb, da + db, ta + tb

    axis_kind, axis_dbu = axis
    mark_start = _snapshot_indices(model)

    # 1. Try symmetric routing: route net_a strictly, mirror onto net_b
    sym_ok = False
    sym_shapes: list[Shape] = []
    sym_diags: list[dict] = []
    sym_tv: list[ViolationRecord] = []
    sym_counts: dict[str, int] = {}

    try:
        sa, da, ta = route_net_tree(
            model, checker, net_a, groups_a, coarse_step, preference=preference, allow_relaxed_tiers=False
        )
        mirrored_b = [mirror_shape(s, axis_kind, axis_dbu, net_b, model.grid) for s in sa]
        if _mirrors_pass_local(model, checker, mirrored_b, net_b):
            for s in mirrored_b:
                model.add_routing_shape(s)
            # Check connectivity of mirrored shapes to net_b terminals
            from ..geometry import decode
            b_figs = [(f.layer, decode(f.geometry)) for g in groups_b for f in g.figures]
            m_figs = [(l, fg) for s in mirrored_b for l, fg in shape_figures(s, model.problem)]
            connected = all(
                any(l == fl and (fg.intersects(ffg) or fg.distance(ffg) < 1e-6) for l, fg in m_figs)
                for fl, ffg in b_figs
            ) if b_figs and m_figs else False
            if connected:
                sym_counts = count_violations(checker.check_all(nets={net_a, net_b}))
                sym_shapes = sa + mirrored_b
                sym_diags = da + [{'net': net_b, 'method': 'symmetric_mirror', 'source_net': net_a}]
                sym_tv = ta
                sym_ok = True
    except LiteError:
        sym_ok = False

    if sym_ok and not sym_counts:
        return sym_shapes, sym_diags, sym_tv

    # Compare with ordinary routing if symmetric failed or had violations
    _rollback_from(model, mark_start)
    try:
        oa, oda, ota = route_net_tree(model, checker, net_a, groups_a, coarse_step, preference=preference)
        ob, odb, otb = route_net_tree(model, checker, net_b, groups_b, coarse_step, preference=preference)
        ord_counts = count_violations(checker.check_all(nets={net_a, net_b}))
    except LiteError:
        if sym_ok:
            _rollback_from(model, mark_start)
            for s in sym_shapes:
                model.add_routing_shape(s)
            return sym_shapes, sym_diags, sym_tv
        raise

    if sym_ok and _non_degrading_final(sym_counts, ord_counts):
        _rollback_from(model, mark_start)
        for s in sym_shapes:
            model.add_routing_shape(s)
        return sym_shapes, sym_diags, sym_tv

    return oa + ob, oda + odb, ota + otb
