"""Unified hierarchical DRC checker shared by A* moves, post-routing repairs, and final check."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import ceil

from shapely.geometry import Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union
from shapely.strtree import STRtree

from ...drc.notches import orthogonal_notches
from ..geometry import parts
from .model import RectObj, RoutingModel


@dataclass(frozen=True)
class ViolationRecord:
    rule_class: str  # 'fixed' | 'local' | 'per_net' | 'merged_metal'
    rule_id: str
    layer: str
    net: str | None
    bbox: tuple[int, int, int, int]
    details: dict = field(default_factory=dict)


def rect_distance(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    dx = max(0, max(ax0 - bx1, bx0 - ax1))
    dy = max(0, max(ay0 - by1, by0 - ay1))
    if dx == 0 and dy == 0:
        return 0.0
    if dx == 0:
        return float(dy)
    if dy == 0:
        return float(dx)
    return (dx * dx + dy * dy) ** 0.5


def rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    return ax1 > bx0 and ax0 < bx1 and ay1 > by0 and ay0 < by1


def _parallel_run_length(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> int:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    if ax1 <= bx0 or bx1 <= ax0:
        return max(0, min(ay1, by1) - max(ay0, by0))
    if ay1 <= by0 or by1 <= ay0:
        return max(0, min(ax1, bx1) - max(ax0, bx0))
    return max(min(ax1, bx1) - max(ax0, bx0), min(ay1, by1) - max(ay0, ay0))


def _required_spacing(rule, rect_a: tuple[int, int, int, int], rect_b: tuple[int, int, int, int]) -> float:
    req = float(rule.spacing)
    if not rule.prl_rules:
        return req
    wa = min(rect_a[2] - rect_a[0], rect_a[3] - rect_a[1])
    wb = min(rect_b[2] - rect_b[0], rect_b[3] - rect_b[1])
    wmax = max(wa, wb)
    prl = _parallel_run_length(rect_a, rect_b)
    for prl_rule in rule.prl_rules:
        if wmax + 1e-6 >= prl_rule['min_width'] and prl > prl_rule['parallel_run_length'] + 1e-6:
            req = max(req, float(prl_rule['spacing']))
    return req


def _in_pin_zone(rect: tuple[int, int, int, int], pin_zones: list[tuple[int, int, int, int]] | None) -> bool:
    if not pin_zones:
        return False
    x0, y0, x1, y1 = rect
    for px0, py0, px1, py1 in pin_zones:
        if x1 >= px0 and x0 <= px1 and y1 >= py0 and y0 <= py1:
            return True
    return False


class RuleChecker:
    """Evaluates Local, Per-Net, and Merged-Metal rules consistently."""

    def __init__(self, model: RoutingModel):
        self.model = model
        self.max_spacing = {
            r.name: max([r.spacing] + [pr['spacing'] for pr in r.prl_rules] + [er['spacing'] for er in r.eol_rules])
            for r in model.problem.layers
        }

    def _barrier_blocks(self, layer: str, net: str | None, rect: tuple[int, int, int, int]) -> bool:
        x0, y0, x1, y1 = rect
        for (bx0, by0, bx1, by1), access_map, _owner, _no_patch in self.model.barrier_access.get(layer, ()):
            if not rects_overlap(rect, (bx0, by0, bx1, by1)):
                continue
            if net and net in access_map:
                allowed_rects = access_map[net]
                # Check if overlap is fully covered by net's access window(s)
                ox0, oy0, ox1, oy1 = max(x0, bx0), max(y0, by0), min(x1, bx1), min(y1, by1)
                if any(ax0 <= ox0 and ay0 <= oy0 and ax1 >= ox1 and ay1 >= oy1 for ax0, ay0, ax1, ay1 in allowed_rects):
                    continue
            return True
        return False

    def check_rect(
        self,
        net: str | None,
        layer: str,
        rect: tuple[int, int, int, int],
        *,
        tier: int = 0,
        pin_zones: list[tuple[int, int, int, int]] | None = None,
        ignore_shape_indices: set[int] | None = None,
    ) -> list[ViolationRecord]:
        """Fast local check for a single axis-aligned rectangle move."""
        x0, y0, x1, y1 = rect
        rx0, ry0, rx1, ry1 = self.model.roi
        if x0 < rx0 or y0 < ry0 or x1 > rx1 or y1 > ry1:
            return [ViolationRecord('fixed', 'OUT_OF_ROI', layer, net, rect)]

        violations: list[ViolationRecord] = []
        if layer in self.model.cut_layers:
            cut_sp = self.model.cut_spacings.get(layer, 1)
            for idx_src in (self.model.fixed_index[layer], self.model.routing_index[layer]):
                for other in idx_src.query(x0, y0, x1, y1, pad=cut_sp):
                    if ignore_shape_indices and other.shape_index in ignore_shape_indices:
                        continue
                    dist = rect_distance(rect, (other.x0, other.y0, other.x1, other.y1))
                    if dist < cut_sp - 1e-6:
                        violations.append(
                            ViolationRecord('local', 'CUT_SPACING', layer, net, rect, {'other': other.owner, 'dist': dist})
                        )
            return violations

        if self._barrier_blocks(layer, net, rect):
            return [ViolationRecord('fixed', 'BARRIER_BLOCK', layer, net, rect)]

        rule = self.model.rules[layer]
        max_sp = int(ceil(self.max_spacing[layer]))
        in_zone = _in_pin_zone(rect, pin_zones) if tier > 0 else False

        # Check fences (always treated as strict different-net obstacles)
        for fence in self.model.fence_index[layer].query(x0, y0, x1, y1, pad=max_sp):
            other_box = (fence.x0, fence.y0, fence.x1, fence.y1)
            req = _required_spacing(rule, rect, other_box)
            dist = rect_distance(rect, other_box)
            if dist < req - 1e-6:
                violations.append(ViolationRecord('local', 'FENCE_SPACING', layer, net, rect, {'other': fence.owner}))
                return violations

        # Check fixed materials
        for other in self.model.fixed_index[layer].query(x0, y0, x1, y1, pad=max_sp):
            if other.net == net and net is not None:
                continue
            other_box = (other.x0, other.y0, other.x1, other.y1)
            if in_zone:
                if tier == 1 and other.role in ('pin', 'device_metal'):
                    if rects_overlap(rect, other_box):
                        violations.append(ViolationRecord('local', 'STRICT_ESCAPE_OVERLAP', layer, net, rect, {'other': other.owner}))
                    continue
                if tier == 2:
                    if rects_overlap(rect, other_box):
                        violations.append(ViolationRecord('local', 'OVERLAP_FALLBACK', layer, net, rect, {'other': other.owner}))
                    continue
            req = _required_spacing(rule, rect, other_box)
            dist = rect_distance(rect, other_box)
            if dist < req - 1e-6:
                violations.append(
                    ViolationRecord(
                        'local',
                        'SPACING',
                        layer,
                        net,
                        rect,
                        {'other': other.owner, 'other_role': other.role, 'dist': dist, 'req': req},
                    )
                )

        # Check existing routing materials (never allow overlap with other nets)
        for other in self.model.routing_index[layer].query(x0, y0, x1, y1, pad=max_sp):
            if ignore_shape_indices and other.shape_index in ignore_shape_indices:
                continue
            if other.net == net and net is not None:
                continue
            other_box = (other.x0, other.y0, other.x1, other.y1)
            req = _required_spacing(rule, rect, other_box)
            dist = rect_distance(rect, other_box)
            if dist < req - 1e-6:
                violations.append(
                    ViolationRecord(
                        'local',
                        'ROUTING_SPACING',
                        layer,
                        net,
                        rect,
                        {'other': other.owner, 'dist': dist, 'req': req},
                    )
                )
        return violations

    def check_segment_move(
        self,
        net: str,
        layer: str,
        a: tuple[int, int],
        b: tuple[int, int],
        width: int | None = None,
        *,
        tier: int = 0,
        pin_zones: list[tuple[int, int, int, int]] | None = None,
        ignore_shape_indices: set[int] | None = None,
    ) -> list[ViolationRecord]:
        w = width or self.model.rules[layer].width
        hw = w // 2
        x0 = min(a[0], b[0]) - hw
        y0 = min(a[1], b[1]) - hw
        x1 = max(a[0], b[0]) + hw
        y1 = max(a[1], b[1]) + hw
        return self.check_rect(net, layer, (x0, y0, x1, y1), tier=tier, pin_zones=pin_zones, ignore_shape_indices=ignore_shape_indices)

    def check_via_move(
        self,
        net: str,
        point: tuple[int, int],
        via,
        *,
        rows: int = 1,
        cols: int = 1,
        tier: int = 0,
        pin_zones: list[tuple[int, int, int, int]] | None = None,
        ignore_shape_indices: set[int] | None = None,
    ) -> list[ViolationRecord]:
        ox, oy = point
        violations: list[ViolationRecord] = []
        if rows == 1 and cols == 1 and via.name in self.model.via_footprints:
            for layer, (fx0, fy0, fx1, fy1) in self.model.via_footprints[via.name].items():
                violations.extend(
                    self.check_rect(
                        net,
                        layer,
                        (ox + fx0, oy + fy0, ox + fx1, oy + fy1),
                        tier=tier,
                        pin_zones=pin_zones,
                        ignore_shape_indices=ignore_shape_indices,
                    )
                )
            return violations
        # Dynamic array via footprint
        if not (via.cut_width and via.cut_height and via.cut_spacing_xy and via.layer1 and via.layer2):
            return [ViolationRecord('fixed', 'VIA_ARRAY_UNSUPPORTED', via.cut_layer, net, (ox, oy, ox, oy))]
        w, h = via.cut_width, via.cut_height
        sx, sy = via.cut_spacing_xy
        spanx = w * cols + sx * (cols - 1)
        spany = h * rows + sy * (rows - 1)
        hx = spanx // 2
        hy = spany // 2
        for r in range(rows):
            for c in range(cols):
                cx = ox - hx + c * (w + sx)
                cy = oy - hy + r * (h + sy)
                violations.extend(
                    self.check_rect(
                        net,
                        via.cut_layer,
                        (cx, cy, cx + w, cy + h),
                        tier=tier,
                        pin_zones=pin_zones,
                        ignore_shape_indices=ignore_shape_indices,
                    )
                )
        for layer, enc in ((via.layer1, via.layer1_enc), (via.layer2, via.layer2_enc)):
            ex, ey = enc or (0, 0)
            violations.extend(
                self.check_rect(
                    net,
                    layer,
                    (ox - hx - ex, oy - hy - ey, ox + hx + ex, oy + hy + ey),
                    tier=tier,
                    pin_zones=pin_zones,
                    ignore_shape_indices=ignore_shape_indices,
                )
            )
        return violations

    def check_all(
        self,
        *,
        layers: set[str] | None = None,
        nets: set[str] | None = None,
    ) -> list[ViolationRecord]:
        """Full hierarchical check over the current RoutingModel state."""
        records: list[ViolationRecord] = []
        target_layers = [l for l in self.model.layer_names if layers is None or l in layers]
        roi_poly = box(*self.model.roi)

        # 1. Local spacing / barrier / cut checks on all active routing geometry
        for item_layer in (*target_layers, *self.model.cut_layers):
            if item_layer not in self.model.routing_index:
                continue
            for rect in self.model.routing_index[item_layer].all_items():
                if nets is not None and rect.net not in nets:
                    continue
                recs = self.check_rect(
                    rect.net,
                    item_layer,
                    (rect.x0, rect.y0, rect.x1, rect.y1),
                    tier=0,
                    ignore_shape_indices={rect.shape_index},
                )
                records.extend(recs)

        # Build per-layer unions for Per-Net and Merged-Metal checks
        routing_by_net_layer: dict[tuple[str, str], list] = defaultdict(list)
        all_nets: set[str] = set()
        for layer in target_layers:
            for rect in self.model.routing_index[layer].all_items():
                if rect.net is not None:
                    all_nets.add(rect.net)
                    if nets is None or rect.net in nets:
                        routing_by_net_layer[(rect.net, layer)].append(box(rect.x0, rect.y0, rect.x1, rect.y1))

        fixed_geoms_by_layer_net: dict[tuple[str, str], list] = defaultdict(list)
        for (net, layer), objs in self.model.fixed_by_net_layer.items():
            if layer in target_layers and (nets is None or net in nets):
                fixed_geoms_by_layer_net[(net, layer)] = [box(o.x0, o.y0, o.x1, o.y1) for o in objs]

        other_geoms_by_layer: dict[str, list[tuple[str | None, Polygon]]] = defaultdict(list)
        for layer in target_layers:
            for rect in self.model.fixed_index[layer].all_items():
                other_geoms_by_layer[layer].append((rect.net, box(rect.x0, rect.y0, rect.x1, rect.y1)))
            for rect in self.model.routing_index[layer].all_items():
                other_geoms_by_layer[layer].append((rect.net, box(rect.x0, rect.y0, rect.x1, rect.y1)))

        for layer in target_layers:
            rule = self.model.rules[layer]
            check_nets = sorted(all_nets if nets is None else (all_nets & nets))
            for net in check_nets:
                r_geoms = routing_by_net_layer.get((net, layer), [])
                if not r_geoms:
                    continue
                r_union = unary_union(r_geoms)
                f_geoms = fixed_geoms_by_layer_net.get((net, layer), [])
                merged = unary_union(r_geoms + f_geoms) if f_geoms else r_union

                # 2. Per-Net minimum area (on components containing routing metal)
                if rule.minimum_area > 0:
                    for comp in parts(merged):
                        if comp.area + 1e-6 < rule.minimum_area and comp.intersects(r_union):
                            cx0, cy0, cx1, cy1 = comp.bounds
                            records.append(
                                ViolationRecord(
                                    'per_net',
                                    'MIN_AREA',
                                    layer,
                                    net,
                                    (int(cx0), int(cy0), int(cx1), int(cy1)),
                                    {'area': comp.area, 'required': rule.minimum_area},
                                )
                            )

                # 3. Same-net disjoint spacing
                merged_parts = parts(merged)
                if len(merged_parts) > 1:
                    tree = STRtree(merged_parts)
                    for i, pa in enumerate(merged_parts):
                        if not pa.intersects(r_union):
                            continue
                        for j in tree.query(pa.buffer(rule.spacing)):
                            if j <= i:
                                continue
                            pb = merged_parts[j]
                            dist = pa.distance(pb)
                            if 1e-6 < dist < rule.spacing - 1e-6:
                                bx0, by0, bx1, by1 = pa.union(pb).bounds
                                records.append(
                                    ViolationRecord(
                                        'local',
                                        'SAME_NET_SPACING',
                                        layer,
                                        net,
                                        (int(bx0), int(by0), int(bx1), int(by1)),
                                        {'dist': dist},
                                    )
                                )

                # 4. Merged-Metal: Same-net notches
                for gap, gap_val in orthogonal_notches(merged, rule.spacing, r_union, roi_poly):
                    gx0, gy0, gx1, gy1 = gap.bounds
                    records.append(
                        ViolationRecord(
                            'merged_metal',
                            'NOTCH',
                            layer,
                            net,
                            (int(gx0), int(gy0), int(gx1), int(gy1)),
                            {'gap': gap_val},
                        )
                    )

                # 5. Merged-Metal: Short edges & EOL
                if rule.short_edge or rule.eol_rules:
                    for comp in merged_parts:
                        if not comp.intersects(r_union):
                            continue
                        poly = orient(comp.simplify(0), sign=1)
                        for ring in (poly.exterior, *poly.interiors):
                            pts = list(ring.coords)
                            raw_edges = []
                            for a, b in zip(pts, pts[1:]):
                                if a == b:
                                    continue
                                vertical = abs(a[0] - b[0]) < 1e-6
                                horizontal = abs(a[1] - b[1]) < 1e-6
                                if not (vertical or horizontal):
                                    raw_edges.append(None)
                                    continue
                                axis = 0 if vertical else 1
                                coord = int(round(a[axis]))
                                if raw_edges and raw_edges[-1] is not None and raw_edges[-1][0] == axis and raw_edges[-1][1] == coord:
                                    raw_edges[-1] = (axis, coord, raw_edges[-1][2], b)
                                else:
                                    raw_edges.append((axis, coord, a, b))
                            if len(raw_edges) >= 2 and raw_edges[0] is not None and raw_edges[-1] is not None and raw_edges[0][0] == raw_edges[-1][0] and raw_edges[0][1] == raw_edges[-1][1]:
                                raw_edges[0] = (raw_edges[0][0], raw_edges[0][1], raw_edges[-1][2], raw_edges[0][3])
                                raw_edges.pop()
                            ring_edges = []
                            for item in raw_edges:
                                if item is None:
                                    continue
                                axis, coord, a, b = item
                                lo, hi = sorted((int(round(a[1 - axis])), int(round(b[1 - axis]))))
                                norm = (1 if b[1] > a[1] else -1) if axis == 0 else (-1 if b[0] > a[0] else 1)
                                ring_edges.append((axis, coord, lo, hi, norm))
                            m = len(ring_edges)
                            if rule.short_edge and m >= 2:
                                min_e = rule.short_edge['min_edge']
                                max_c = rule.short_edge['max_consecutive']
                                flags = [(e[3] - e[2]) + 1e-6 < min_e for e in ring_edges]
                                if max_c == 0:
                                    for idx, fl in enumerate(flags):
                                        if fl:
                                            e = ring_edges[idx]
                                            eb = (e[1], e[2], e[1], e[3]) if e[0] == 0 else (e[2], e[1], e[3], e[1])
                                            records.append(ViolationRecord('merged_metal', 'SHORT_EDGE', layer, net, eb, {'edge_index': idx}))
                                else:
                                    for idx in range(m):
                                        if flags[idx] and flags[(idx + 1) % m]:
                                            e1, e2 = ring_edges[idx], ring_edges[(idx + 1) % m]
                                            b1 = (e1[1], e1[2], e1[1], e1[3]) if e1[0] == 0 else (e1[2], e1[1], e1[3], e1[1])
                                            b2 = (e2[1], e2[2], e2[1], e2[3]) if e2[0] == 0 else (e2[2], e2[1], e2[3], e2[1])
                                            records.append(
                                                ViolationRecord(
                                                    'merged_metal',
                                                    'SHORT_EDGE',
                                                    layer,
                                                    net,
                                                    (min(b1[0], b2[0]), min(b1[1], b2[1]), max(b1[2], b2[2]), max(b1[3], b2[3])),
                                                    {'corner': True},
                                                )
                                            )
                            if rule.eol_rules:
                                for eol in rule.eol_rules:
                                    eol_w = eol['eol_width']
                                    eol_sp = int(ceil(eol['spacing']))
                                    within = int(ceil(eol['eol_within']))
                                    for e in ring_edges:
                                        axis, coord, lo, hi, norm = e
                                        if (hi - lo) > eol_w + 1e-6:
                                            continue
                                        if axis == 0:
                                            sx0 = coord if norm > 0 else coord - eol_sp
                                            sx1 = coord + eol_sp if norm > 0 else coord
                                            sy0, sy1 = lo - within, hi + within
                                        else:
                                            sy0 = coord if norm > 0 else coord - eol_sp
                                            sy1 = coord + eol_sp if norm > 0 else coord
                                            sx0, sx1 = lo - within, hi + within
                                        for other in self.model.fixed_index[layer].query(sx0, sy0, sx1, sy1, pad=0) + self.model.routing_index[layer].query(sx0, sy0, sx1, sy1, pad=0):
                                            if other.net == net and net is not None:
                                                continue
                                            if rects_overlap((sx0, sy0, sx1, sy1), (other.x0, other.y0, other.x1, other.y1)):
                                                eb = (coord, lo, coord, hi) if axis == 0 else (lo, coord, hi, coord)
                                                records.append(ViolationRecord('merged_metal', 'EOL_SPACING', layer, net, eb, {'axis': axis, 'norm': norm, 'other': other.owner}))
                                                break

        return records


def count_violations(records: list[ViolationRecord]) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for rec in records:
        counts[rec.rule_id] += 1
    return dict(counts)


def no_new_violations(before: dict[str, int], after: dict[str, int], watched_rules: set[str] | None = None) -> bool:
    for rule_id, cnt in after.items():
        if watched_rules is not None and rule_id not in watched_rules:
            continue
        if cnt > before.get(rule_id, 0):
            return False
    return True
