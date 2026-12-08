"""Hierarchical post-routing repair pipeline with ViolationRecord rollback gating."""
from __future__ import annotations

from collections import defaultdict
from math import ceil, floor

from shapely.geometry import box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

from ...drc.notches import orthogonal_notches
from ...model import Shape
from ..geometry import decode, parts, shape_figures
from .model import RoutingModel, snap_ceil, snap_floor, snap_round
from .rules import RuleChecker, ViolationRecord, count_violations, no_new_violations


def _merged_net_layer(model: RoutingModel, net: str, layer: str):
    r_geoms = [
        g
        for s in model.active_shapes()
        if s.net_intent == net
        for l, g in shape_figures(s, model.problem)
        if l == layer
    ]
    if not r_geoms:
        return None, None
    f_geoms = [box(o.x0, o.y0, o.x1, o.y1) for o in model.fixed_by_net_layer.get((net, layer), ())]
    r_union = unary_union(r_geoms)
    merged = unary_union(r_geoms + f_geoms) if f_geoms else r_union
    return merged, r_union


def _try_add_patch(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    layer: str,
    bounds: tuple[tuple[int, int], tuple[int, int]],
    *,
    before_counts: dict[str, int],
    target_rule: str,
) -> tuple[bool, dict[str, int]]:
    (x0, y0), (x1, y1) = bounds
    if x1 <= x0 or y1 <= y0:
        return False, before_counts
    rx0, ry0, rx1, ry1 = model.roi
    if x0 < rx0 or y0 < ry0 or x1 > rx1 or y1 > ry1:
        return False, before_counts
    if model.in_no_repair_zone(layer, x0, y0, x1, y1):
        return False, before_counts
    if checker.check_rect(net, layer, (x0, y0, x1, y1), tier=0):
        return False, before_counts

    patch = Shape(kind='rect', lpp=(layer, 'drawing'), bbox=bounds, net_intent=net)
    s_idx = model.add_routing_shape(patch)
    after_counts = count_violations(checker.check_all(layers={layer}, nets={net}))
    if no_new_violations(before_counts, after_counts) and after_counts.get(target_rule, 0) < before_counts.get(target_rule, 0):
        return True, after_counts
    # Also accept if target_rule dropped or other merged violation didn't increase while we just fixed an uncounted partial
    if no_new_violations(before_counts, after_counts) and sum(after_counts.values()) < sum(before_counts.values()):
        return True, after_counts
    model.remove_routing_shape(s_idx)
    return False, before_counts


def upgrade_cut_arrays(model: RoutingModel, checker: RuleChecker) -> int:
    """Upgrade 1x1 vias on wide metal or cross-boundary interface pins to legal multi-cut arrays."""
    from ...drc.advanced import _wide_core
    upgrades = 0
    local_pin_zones: dict[tuple[str, str], list] = defaultdict(list)
    for pin in model.problem.pins:
        if not pin.get('local') or not pin.get('net'):
            continue
        for fig in pin.get('figures', ()):
            layer = fig.get('layer')
            if layer in model.rules:
                hw = model.rules[layer].width / 2.0
                local_pin_zones[(pin['net'], layer)].append(decode(fig['geometry']).buffer(hw, join_style=2))
    for idx in range(len(model.routing_shapes)):
        shape = model.routing_shapes[idx]
        if shape is None or shape.kind != 'stdVia' or shape.via_parameters:
            continue
        via = model.vias.get(shape.via_definition)
        if via is None or not via.allow_array:
            continue
        net = shape.net_intent
        if not net:
            continue

        # Check if any wide_metal_min_cuts rule on layer1 or layer2 triggers at cut box
        req_cuts = 1
        ox, oy = shape.origin
        cw = max(2.0, float(via.cut_width or 2)) / 2.0
        ch = max(2.0, float(via.cut_height or 2)) / 2.0
        pt = box(ox - cw, oy - ch, ox + cw, oy + ch)
        for layer_name in (via.layer1, via.layer2):
            if not layer_name or layer_name not in model.rules:
                continue
            rule = model.rules[layer_name]
            if not rule.wide_metal_min_cuts:
                continue
            lp_zones = local_pin_zones.get((net, layer_name), ())
            for wrule in rule.wide_metal_min_cuts:
                if wrule['cut_layer'] != via.cut_layer:
                    continue
                if any(z.intersects(pt) for z in lp_zones):
                    req_cuts = max(req_cuts, int(wrule['min_cuts']))
            merged, _ = _merged_net_layer(model, net, layer_name)
            if merged is None:
                continue
            for comp in parts(merged):
                if comp.intersects(pt):
                    for wrule in rule.wide_metal_min_cuts:
                        min_w = float(wrule['min_metal_width'])
                        if wrule['cut_layer'] != via.cut_layer:
                            continue
                        wc = _wide_core(comp, min_w)
                        if wc is None:
                            continue
                        within = float(wrule.get('within', 0.0))
                        zone = wc if within <= 0 else wc.buffer(within, join_style=2)
                        if zone.intersects(pt):
                            req_cuts = max(req_cuts, int(wrule['min_cuts']))
        if req_cuts <= 1:
            continue

        # Try smallest legal (rows, cols) >= req_cuts
        candidates = []
        for r in range(1, 5):
            for c in range(1, 5):
                if r * c >= req_cuts:
                    candidates.append((r * c, r + c, r, c))
        candidates.sort()
        before = count_violations(checker.check_all(layers={via.layer1, via.layer2}, nets={net}))
        comp1 = next((c for c in parts(_merged_net_layer(model, net, via.layer1)[0] or box(0, 0, 0, 0)) if c.intersects(pt)), None)
        comp2 = next((c for c in parts(_merged_net_layer(model, net, via.layer2)[0] or box(0, 0, 0, 0)) if c.intersects(pt)), None)
        step = max(model.grid * 4, int(round((via.cut_spacing_xy[0] + via.cut_width) / (2 * model.grid))) * model.grid)
        offsets = [(0, 0)]
        for k in (1, 2):
            d = k * step
            offsets.extend([(0, d), (0, -d), (d, 0), (-d, 0)])
        upgraded = False
        cur_idx = idx
        for _, _, r, c in candidates:
            for dx, dy in offsets:
                cand_origin = (ox + dx, oy + dy)
                if checker.check_via_move(net, cand_origin, via, rows=r, cols=c, tier=0, ignore_shape_indices={cur_idx}):
                    continue
                new_shape = shape.model_copy(update={'origin': cand_origin, 'via_parameters': {'cutRows': r, 'cutColumns': c}})
                if dx or dy:
                    figs = dict(shape_figures(new_shape, model.problem))
                    g1, g2 = figs.get(via.layer1), figs.get(via.layer2)
                    if comp1 is None or g1 is None or not comp1.intersects(g1) or comp2 is None or g2 is None or not comp2.intersects(g2):
                        continue
                model.remove_routing_shape(cur_idx)
                new_idx = model.add_routing_shape(new_shape)
                after = count_violations(checker.check_all(layers={via.layer1, via.layer2}, nets={net}))
                if no_new_violations(before, after):
                    upgrades += 1
                    upgraded = True
                    break
                increased = {k for k, v in after.items() if v > before.get(k, 0)}
                saved_len = len(model.routing_shapes)
                if increased and increased <= {'NOTCH', 'SHORT_EDGE'}:
                    target_layers = {l for l in (via.layer1, via.layer2) if l}
                    notch_fill(model, checker, only_layers=target_layers, only_nets={net})
                    short_edge_fill(model, checker, only_layers=target_layers, only_nets={net})
                    after = count_violations(checker.check_all(layers={via.layer1, via.layer2}, nets={net}))
                    if no_new_violations(before, after):
                        upgrades += 1
                        upgraded = True
                        break
                    for extra_idx in range(saved_len, len(model.routing_shapes)):
                        model.remove_routing_shape(extra_idx)
                model.remove_routing_shape(new_idx)
                cur_idx = model.add_routing_shape(shape)
            if upgraded:
                break
    return upgrades


def pad_growth(model: RoutingModel, checker: RuleChecker) -> int:
    """Per-Net repair: expand violating via pads / small metal shapes to meet minimum area."""
    fixes = 0
    grid = model.grid
    for layer in model.layer_names:
        rule = model.rules[layer]
        if rule.minimum_area <= 0:
            continue
        nets = {s.net_intent for s in model.active_shapes() if s.net_intent}
        for net in sorted(nets):
            merged, r_union = _merged_net_layer(model, net, layer)
            if merged is None:
                continue
            before = count_violations(checker.check_all(layers={layer}, nets={net}))
            if before.get('MIN_AREA', 0) == 0:
                continue
            for comp in parts(merged):
                if comp.area + 1e-6 >= rule.minimum_area or not comp.intersects(r_union):
                    continue
                x0, y0, x1, y1 = comp.bounds
                w = max(1.0, x1 - x0)
                h = max(1.0, y1 - y0)
                need_w = rule.minimum_area / h
                need_h = rule.minimum_area / w
                cands = []
                # Symmetric & directional expansions along X and Y
                dx = max(0.0, (need_w - w) / 2.0) + grid
                dy = max(0.0, (need_h - h) / 2.0) + grid
                for ax0, ay0, ax1, ay1 in (
                    (x0 - dx, y0, x1 + dx, y1),
                    (x0, y0 - dy, x1, y1 + dy),
                    (x0, y0, x0 + need_w + grid, y1),
                    (x1 - need_w - grid, y0, x1, y1),
                    (x0, y0, x1, y0 + need_h + grid),
                    (x0, y1 - need_h - grid, x1, y1),
                ):
                    b = ((snap_floor(ax0, grid), snap_floor(ay0, grid)), (snap_ceil(ax1, grid), snap_ceil(ay1, grid)))
                    cands.append(b)
                for b in cands:
                    ok, after = _try_add_patch(model, checker, net, layer, b, before_counts=before, target_rule='MIN_AREA')
                    if ok:
                        before = after
                        fixes += 1
                        break
    return fixes


def short_edge_fill(
    model: RoutingModel,
    checker: RuleChecker,
    *,
    only_layers: set[str] | None = None,
    only_nets: set[str] | None = None,
) -> int:
    """Merged-Metal repair: fill corner rectangles or extend short edges."""
    fixes = 0
    grid = model.grid
    for layer in model.layer_names:
        if only_layers is not None and layer not in only_layers:
            continue
        rule = model.rules[layer]
        if not rule.short_edge:
            continue
        min_e = float(rule.short_edge['min_edge'])
        nets = {s.net_intent for s in model.active_shapes() if s.net_intent and (only_nets is None or s.net_intent in only_nets)}
        for net in sorted(nets):
            merged, r_union = _merged_net_layer(model, net, layer)
            if merged is None:
                continue
            before = count_violations(checker.check_all(layers={layer}, nets={net}))
            if before.get('SHORT_EDGE', 0) == 0:
                continue
            for comp in parts(merged):
                if not comp.intersects(r_union):
                    continue
                poly = orient(comp.simplify(0), sign=1)
                for ring in (poly.exterior, *poly.interiors):
                    pts = list(ring.coords)
                    raw_edges = []
                    for a, b in zip(pts, pts[1:]):
                        if a == b:
                            continue
                        vert = abs(a[0] - b[0]) < 1e-6
                        horiz = abs(a[1] - b[1]) < 1e-6
                        if not (vert or horiz):
                            raw_edges.append(None)
                            continue
                        axis = 0 if vert else 1
                        coord = round(a[axis])
                        if raw_edges and raw_edges[-1] is not None and raw_edges[-1][0] == axis and raw_edges[-1][1] == coord:
                            raw_edges[-1] = (axis, coord, raw_edges[-1][2], b)
                        else:
                            raw_edges.append((axis, coord, a, b))
                    if len(raw_edges) >= 2 and raw_edges[0] is not None and raw_edges[-1] is not None and raw_edges[0][0] == raw_edges[-1][0] and raw_edges[0][1] == raw_edges[-1][1]:
                        raw_edges[0] = (raw_edges[0][0], raw_edges[0][1], raw_edges[-1][2], raw_edges[0][3])
                        raw_edges.pop()
                    edges = [(item[0], item[2], item[3]) for item in raw_edges if item is not None]
                    m = len(edges)
                    for idx in range(m):
                        e1 = edges[idx]
                        e2 = edges[(idx + 1) % m]
                        l1 = abs(e1[1][1 - e1[0]] - e1[2][1 - e1[0]])
                        l2 = abs(e2[1][1 - e2[0]] - e2[2][1 - e2[0]])
                        if not (l1 + 1e-6 < min_e and (l2 + 1e-6 < min_e or rule.short_edge['max_consecutive'] == 0)):
                            continue
                        # Corner rectangle bounded by e1 and e2
                        xs = [e1[1][0], e1[2][0], e2[1][0], e2[2][0]]
                        ys = [e1[1][1], e1[2][1], e2[1][1], e2[2][1]]
                        cx0, cy0, cx1, cy1 = snap_floor(min(xs), grid), snap_floor(min(ys), grid), snap_ceil(max(xs), grid), snap_ceil(max(ys), grid)
                        e_min = snap_ceil(min_e, grid)
                        cands = []
                        if cx1 - cx0 >= e_min and cy1 - cy0 >= e_min:
                            cands.append(((cx0, cy0), (cx1, cy1)))
                        cands.extend([
                            ((cx0, cy0), (max(cx1, cx0 + e_min), max(cy1, cy0 + e_min))),
                            ((min(cx0, cx1 - e_min), cy0), (cx1, max(cy1, cy0 + e_min))),
                            ((cx0, min(cy0, cy1 - e_min)), (max(cx1, cx0 + e_min), cy1)),
                            ((min(cx0, cx1 - e_min), min(cy0, cy1 - e_min)), (cx1, cy1)),
                            ((cx0, cy0), (cx1 + e_min, cy1 + e_min)),
                            ((cx0 - e_min, cy0), (cx1, cy1 + e_min)),
                            ((cx0, cy0 - e_min), (cx1 + e_min, cy1)),
                            ((cx0 - e_min, cy0 - e_min), (cx1, cy1)),
                            ((cx0, cy0), (max(cx1, cx0 + e_min), max(cy1, cy0 + rule.width))),
                            ((min(cx0, cx1 - e_min), cy0), (cx1, max(cy1, cy0 + rule.width))),
                            ((cx0, cy0), (max(cx1, cx0 + rule.width), max(cy1, cy0 + e_min))),
                            ((cx0, min(cy0, cy1 - e_min)), (max(cx1, cx0 + rule.width), cy1)),
                        ])
                        for b in cands:
                            ok, after = _try_add_patch(model, checker, net, layer, b, before_counts=before, target_rule='SHORT_EDGE')
                            if ok:
                                before = after
                                fixes += 1
                                break
                        if before.get('SHORT_EDGE', 0) == 0:
                            break
                if before.get('SHORT_EDGE', 0) == 0:
                    break
    return fixes


def notch_fill(
    model: RoutingModel,
    checker: RuleChecker,
    *,
    only_layers: set[str] | None = None,
    only_nets: set[str] | None = None,
) -> int:
    """Merged-Metal repair: fill same-net orthogonal notches on the merged layout."""
    fixes = 0
    grid = model.grid
    roi_poly = box(*model.roi)
    for layer in model.layer_names:
        if only_layers is not None and layer not in only_layers:
            continue
        rule = model.rules[layer]
        nets = {s.net_intent for s in model.active_shapes() if s.net_intent and (only_nets is None or s.net_intent in only_nets)}
        for net in sorted(nets):
            merged, r_union = _merged_net_layer(model, net, layer)
            if merged is None:
                continue
            before = count_violations(checker.check_all(layers={layer}, nets={net}))
            if before.get('NOTCH', 0) == 0:
                continue
            for gap, _ in orthogonal_notches(merged, rule.spacing, r_union, roi_poly):
                a, b, c, d = gap.bounds
                w = max(c - a, rule.width)
                h = max(d - b, rule.width)
                variants = [
                    ((snap_floor(x, grid), snap_floor(y, grid)), (snap_ceil(x + w, grid), snap_ceil(y + h, grid)))
                    for x in (a, c - w, (a + c - w) / 2)
                    for y in (b, d - h, (b + d - h) / 2)
                ]
                variants.sort(key=lambda v: box(*v[0], *v[1]).difference(merged).area)
                for bounds in variants:
                    ok, after = _try_add_patch(model, checker, net, layer, bounds, before_counts=before, target_rule='NOTCH')
                    if ok:
                        before = after
                        fixes += 1
                        break
    return fixes


def line_end_extension(model: RoutingModel, checker: RuleChecker) -> int:
    """Merged-Metal repair: extend violating line ends when safe."""
    fixes = 0
    grid = model.grid
    for layer in model.layer_names:
        rule = model.rules[layer]
        if not rule.eol_rules:
            continue
        eol_recs = [r for r in checker.check_all(layers={layer}) if r.rule_id == 'EOL_SPACING']
        for rec in eol_recs:
            net = rec.net
            if not net:
                continue
            before = count_violations(checker.check_all(layers={layer}, nets={net}))
            x0, y0, x1, y1 = rec.bbox
            axis = rec.details.get('axis', 0)
            norm = rec.details.get('norm', 1)
            step = max(grid, snap_ceil(rule.width / 2, grid))
            if axis == 0:
                bounds = ((x0, y0), (x1 + step, y1)) if norm > 0 else ((x0 - step, y0), (x1, y1))
            else:
                bounds = ((x0, y0), (x1, y1 + step)) if norm > 0 else ((x0, y0 - step), (x1, y1))
            ok, _ = _try_add_patch(model, checker, net, layer, bounds, before_counts=before, target_rule='EOL_SPACING')
            if ok:
                fixes += 1
    return fixes


def terminal_nudging(model: RoutingModel, checker: RuleChecker) -> int:
    """Shift offending routing wires/pads sideways by small grid steps to resolve terminal spacing/EOL violations."""
    fixes = 0
    grid = model.grid
    all_recs = checker.check_all()
    offending = [r for r in all_recs if r.rule_id in ('SPACING', 'ROUTING_SPACING', 'EOL_SPACING')]
    if not offending:
        return 0

    for rec in offending:
        net = rec.net
        layer = rec.layer
        if not net or layer not in model.rules:
            continue
        vx0, vy0, vx1, vy1 = rec.bbox
        # Find routing shapes on (net, layer) overlapping this violation box
        candidate_indices = [
            idx
            for idx, shape in enumerate(model.routing_shapes)
            if shape is not None
            and shape.net_intent == net
            and any(
                fl == layer and fg.intersects(box(vx0 - grid, vy0 - grid, vx1 + grid, vy1 + grid))
                for fl, fg in shape_figures(shape, model.problem)
            )
        ]
        if not candidate_indices:
            continue
        before = count_violations(checker.check_all(layers={layer}, nets={net}))
        for idx in candidate_indices:
            shape = model.routing_shapes[idx]
            if shape is None or shape.kind != 'rect':
                continue
            (sx0, sy0), (sx1, sy1) = shape.bbox
            nudge_done = False
            for k in range(1, 5):
                d = k * grid
                for dx, dy in ((d, 0), (-d, 0), (0, d), (0, -d)):
                    nb = ((sx0 + dx, sy0 + dy), (sx1 + dx, sy1 + dy))
                    if model.in_no_repair_zone(layer, nb[0][0], nb[0][1], nb[1][0], nb[1][1]):
                        continue
                    new_shape = shape.model_copy(update={'bbox': nb})
                    model.remove_routing_shape(idx)
                    nidx = model.add_routing_shape(new_shape)
                    after = count_violations(checker.check_all(layers={layer}, nets={net}))
                    if no_new_violations(before, after) and sum(after.values()) < sum(before.values()):
                        fixes += 1
                        nudge_done = True
                        break
                    model.remove_routing_shape(nidx)
                    idx = model.add_routing_shape(shape)
                if nudge_done:
                    break
    return fixes


def repair_all(model: RoutingModel, checker: RuleChecker) -> dict[str, int]:
    """Execute the ordered CleanRoute post-routing repair pipeline."""
    stats = {
        'cut_arrays': 0,
        'pad_growth': 0,
        'short_edge_fill': 0,
        'notch_fill': 0,
        'line_end_extension': 0,
        'terminal_nudging': 0,
    }
    stats['cut_arrays'] += upgrade_cut_arrays(model, checker)
    stats['pad_growth'] += pad_growth(model, checker)
    stats['short_edge_fill'] += short_edge_fill(model, checker)
    stats['terminal_nudging'] += terminal_nudging(model, checker)
    stats['notch_fill'] += notch_fill(model, checker)
    stats['terminal_nudging'] += terminal_nudging(model, checker)
    stats['line_end_extension'] += line_end_extension(model, checker)
    stats['cut_arrays'] += upgrade_cut_arrays(model, checker)
    stats['terminal_nudging'] += terminal_nudging(model, checker)
    return stats
