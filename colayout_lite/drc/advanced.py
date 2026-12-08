"""Advanced local geometry checks (PRL spacing, EOL spacing, short-edge, wide-metal cuts)."""
from __future__ import annotations

from collections import defaultdict
from math import ceil, floor
from shapely.geometry import LineString, Polygon, box
from shapely.geometry.polygon import orient
from shapely.strtree import STRtree

from ..model import digest
from ..materials import associate
from .models import Marker


def _bounds(g):
    x, y, xx, yy = g.bounds
    return ((floor(x), floor(y)), (ceil(xx), ceil(yy)))


def _coordinates(g):
    if g.geom_type == 'Polygon':
        return tuple((float(x), float(y)) for x, y in g.exterior.coords[:-1])
    return ()


def _parts(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == 'Polygon':
        return [geometry]
    return [p for p in geometry.geoms if p.geom_type == 'Polygon' and not p.is_empty]


def _orthogonal_edges(polygon):
    poly = orient(polygon.simplify(0), sign=1)
    edges = []
    for ring in (poly.exterior, *poly.interiors):
        pts = list(ring.coords)
        raw = []
        for a, b in zip(pts, pts[1:]):
            if a == b:
                continue
            vertical = abs(a[0] - b[0]) < 1e-6
            horizontal = abs(a[1] - b[1]) < 1e-6
            if not (vertical or horizontal):
                raw.append(None)
                continue
            axis = 0 if vertical else 1
            coord = a[axis]
            if raw and raw[-1] is not None and raw[-1][0] == axis and abs(raw[-1][1] - coord) < 1e-6:
                prev_axis, prev_coord, pa, _ = raw[-1]
                raw[-1] = (prev_axis, prev_coord, pa, b)
            else:
                raw.append((axis, coord, a, b))
        if len(raw) >= 2 and raw[0] is not None and raw[-1] is not None and raw[0][0] == raw[-1][0] and abs(raw[0][1] - raw[-1][1]) < 1e-6:
            raw[0] = (raw[0][0], raw[0][1], raw[-1][2], raw[0][3])
            raw.pop()
        ring_edges = []
        for item in raw:
            if item is None:
                continue
            axis, coord, a, b = item
            lo, hi = sorted((a[1 - axis], b[1 - axis]))
            normal = (1 if b[1] > a[1] else -1) if axis == 0 else (-1 if b[0] > a[0] else 1)
            ring_edges.append((axis, coord, lo, hi, normal, LineString([a, b])))
        edges.append(ring_edges)
    return edges


def _wide_core(polygon, min_w_dbu: float):
    if min(polygon.bounds[2] - polygon.bounds[0], polygon.bounds[3] - polygon.bounds[1]) + 1e-6 < min_w_dbu:
        return None
    erode = min_w_dbu / 2.0 - 0.5
    if erode <= 0:
        return polygon
    core = polygon.buffer(-erode, join_style=2)
    if core.is_empty:
        return None
    recovered = core.buffer(erode + 1.0, join_style=2).intersection(polygon)
    return None if recovered.is_empty else recovered


def _has_true_width(polygon, min_w_dbu: float) -> bool:
    return _wide_core(polygon, min_w_dbu) is not None


def run_advanced(
    w,
    technology,
    profile,
    physical,
    objects,
    allowed,
    roi,
    unions,
    direct_unions,
    index,
    *,
    seen=None,
    checkpoint=lambda: None,
    limit=10000,
):
    adv = profile.advanced_rules
    scale = technology.dbu_per_micron
    markers = []
    seen = seen if seen is not None else set()
    truncated = False

    def emit(rule_id, message, g, layers, measured=None, required=None, details=None):
        nonlocal truncated
        clipped = g.intersection(roi)
        if clipped.is_empty:
            return
        for part in _parts(clipped):
            key = digest([rule_id, _bounds(part), _coordinates(part)])
            if key in seen:
                continue
            seen.add(key)
            if len(markers) >= limit:
                truncated = True
                return
            nearby = part.buffer(max((required or 0.1) * scale, 1.0))
            refs = associate(index, objects, nearby)
            markers.append(
                Marker(
                    id=key[:24],
                    rule_id=rule_id,
                    message=message,
                    severity='error',
                    kind='polygon' if _coordinates(part) else 'box',
                    points=_coordinates(part),
                    bbox=_bounds(part),
                    layers=tuple(layers),
                    objects=refs,
                    association='local_geometry',
                    measured_um=measured,
                    required_um=required,
                    details=details or {},
                )
            )

    # 1. PRL width-dependent spacing
    for rule in adv.prl_spacing:
        if not rule.enabled:
            continue
        checkpoint()
        material = unions.get(rule.layer, Polygon())
        direct = direct_unions.get(rule.layer, Polygon())
        min_w = rule.min_width_um * scale
        min_prl = rule.parallel_run_length_um * scale
        req_sp = rule.spacing_um * scale
        parts = _parts(material)
        if len(parts) < 2:
            continue
        tree = STRtree(parts)
        wide_cores = [_wide_core(part, min_w) for part in parts]
        for i, a in enumerate(parts):
            checkpoint()
            wide_a = wide_cores[i]
            for j in tree.query(a.buffer(req_sp)):
                if j <= i:
                    continue
                b = parts[j]
                if not a.intersects(direct) and not b.intersects(direct):
                    continue
                wide_b = wide_cores[j]
                if wide_a is None and wide_b is None:
                    continue
                pairs_to_check = []
                if wide_a is not None:
                    pairs_to_check.extend((wa, b) for wa in _parts(wide_a))
                if wide_b is not None:
                    pairs_to_check.extend((a, wb) for wb in _parts(wide_b))
                for pa, pb in pairs_to_check:
                    dist = pa.distance(pb)
                    if dist <= 1e-6 or dist + 1e-6 >= req_sp:
                        continue
                    pa_near = pa.intersection(pb.buffer(req_sp, cap_style=2, join_style=2))
                    pb_near = pb.intersection(pa.buffer(req_sp, cap_style=2, join_style=2))
                    if pa_near.is_empty or pb_near.is_empty:
                        continue
                    ax0, ay0, ax1, ay1 = pa_near.bounds
                    bx0, by0, bx1, by1 = pb_near.bounds
                    x_ov = max(0.0, min(ax1, bx1) - max(ax0, bx0))
                    y_ov = max(0.0, min(ay1, by1) - max(ay0, by0))
                    prl = max(x_ov, y_ov)
                    if prl <= min_prl + 1e-6:
                        continue
                    zone = pa_near.buffer(req_sp / 2).intersection(pb_near.buffer(req_sp / 2)).intersection(roi)
                    if not zone.is_empty:
                        emit(
                            rule.id,
                            f'{rule.layer} PRL spacing < {rule.spacing_um:g} um (width >= {rule.min_width_um:g} um, PRL > {rule.parallel_run_length_um:g} um)',
                            zone,
                            [rule.layer],
                            measured=dist / scale,
                            required=rule.spacing_um,
                            details={'source': rule.source, 'method': 'prl_spacing', 'prl_um': prl / scale},
                        )
                        break

    # 2. End-of-line (EOL) spacing
    for rule in adv.eol_spacing:
        if not rule.enabled:
            continue
        checkpoint()
        material = unions.get(rule.layer, Polygon())
        direct = direct_unions.get(rule.layer, Polygon())
        eol_w = rule.eol_width_um * scale
        req_sp = rule.spacing_um * scale
        within = rule.eol_within_um * scale
        parts = _parts(material)
        if not parts:
            continue
        edge_records = []
        for idx, poly in enumerate(parts):
            for ring_edges in _orthogonal_edges(poly):
                for edge in ring_edges:
                    edge_records.append((idx, *edge))
        if not edge_records:
            continue
        edge_tree = STRtree([r[-1] for r in edge_records])
        for i, rec_a in enumerate(edge_records):
            checkpoint()
            poly_i, axis_a, coord_a, lo_a, hi_a, norm_a, line_a = rec_a
            length_a = hi_a - lo_a
            if length_a > eol_w + 1e-6:
                continue
            search_box = (
                box(coord_a - req_sp, lo_a - within, coord_a + req_sp, hi_a + within)
                if axis_a == 0
                else box(lo_a - within, coord_a - req_sp, hi_a + within, coord_a + req_sp)
            )
            for j in edge_tree.query(search_box):
                if j == i:
                    continue
                poly_j, axis_b, coord_b, lo_b, hi_b, norm_b, line_b = edge_records[j]
                if poly_j == poly_i or axis_a != axis_b or norm_a == norm_b:
                    continue
                gap = (coord_b - coord_a) * norm_a
                if gap <= 1e-6 or gap + 1e-6 >= req_sp:
                    continue
                if min(hi_a, hi_b) - max(lo_a, lo_b) <= -within:
                    continue
                if not parts[poly_i].intersects(direct) and not parts[poly_j].intersects(direct):
                    continue
                ov_lo = max(lo_a - within, lo_b)
                ov_hi = min(hi_a + within, hi_b)
                if ov_hi <= ov_lo:
                    ov_lo, ov_hi = lo_a, hi_a
                zone = (
                    box(min(coord_a, coord_b), ov_lo, max(coord_a, coord_b), ov_hi)
                    if axis_a == 0
                    else box(ov_lo, min(coord_a, coord_b), ov_hi, max(coord_a, coord_b))
                )
                emit(
                    rule.id,
                    f'{rule.layer} EOL spacing < {rule.spacing_um:g} um',
                    zone,
                    [rule.layer],
                    measured=gap / scale,
                    required=rule.spacing_um,
                    details={'source': rule.source, 'method': 'eol_spacing'},
                )

    # 3. Short-edge / min-step
    for rule in adv.short_edges:
        if not rule.enabled:
            continue
        checkpoint()
        material = unions.get(rule.layer, Polygon())
        direct = direct_unions.get(rule.layer, Polygon())
        min_edge = rule.min_edge_um * scale
        for poly in _parts(material):
            if not poly.intersects(direct):
                continue
            for ring_edges in _orthogonal_edges(poly):
                n = len(ring_edges)
                if n < 2:
                    continue
                short_flags = [(e[3] - e[2]) + 1e-6 < min_edge for e in ring_edges]
                if rule.max_consecutive == 0:
                    for idx, is_short in enumerate(short_flags):
                        if is_short:
                            e = ring_edges[idx]
                            emit(
                                rule.id,
                                f'{rule.layer} short edge < {rule.min_edge_um:g} um',
                                e[-1].buffer(1.0),
                                [rule.layer],
                                measured=(e[3] - e[2]) / scale,
                                required=rule.min_edge_um,
                                details={'source': rule.source, 'method': 'short_edge'},
                            )
                else:
                    for idx in range(n):
                        if short_flags[idx] and short_flags[(idx + 1) % n]:
                            e1, e2 = ring_edges[idx], ring_edges[(idx + 1) % n]
                            zone = e1[-1].union(e2[-1]).envelope.buffer(1.0)
                            emit(
                                rule.id,
                                f'{rule.layer} consecutive short edges < {rule.min_edge_um:g} um',
                                zone,
                                [rule.layer],
                                measured=min(e1[3] - e1[2], e2[3] - e2[2]) / scale,
                                required=rule.min_edge_um,
                                details={'source': rule.source, 'method': 'consecutive_short_edge'},
                            )

    # 4. Wide-metal minimum cut count
    if adv.wide_metal_cuts:
        cuts_by_layer = defaultdict(list)
        for row in physical:
            if row.owner in allowed:
                cuts_by_layer[row.layer].append(row)
        for rule in adv.wide_metal_cuts:
            if not rule.enabled:
                continue
            checkpoint()
            cut_rows = cuts_by_layer.get(rule.cut_layer, [])
            if not cut_rows:
                continue
            metal = unions.get(rule.metal_layer, Polygon())
            min_w = rule.min_metal_width_um * scale
            wide_parts = [
                wc
                for p in _parts(metal)
                if (wc := _wide_core(p, min_w)) is not None
            ]
            if not wide_parts:
                continue
            # Cluster cuts by owner/proximity
            by_owner = defaultdict(list)
            for row in cut_rows:
                by_owner[row.owner].append(row.geometry)
            for owner, geoms in by_owner.items():
                if len(geoms) >= rule.min_cuts:
                    continue
                cluster_box = geoms[0].envelope
                for g in geoms[1:]:
                    cluster_box = cluster_box.union(g).envelope
                if any(p.covers(cluster_box) for p in wide_parts):
                    emit(
                        rule.id,
                        f'{rule.cut_layer} on wide {rule.metal_layer} (>= {rule.min_metal_width_um:g} um) requires >= {rule.min_cuts} cuts',
                        cluster_box,
                        [rule.cut_layer, rule.metal_layer],
                        measured=float(len(geoms)),
                        required=float(rule.min_cuts),
                        details={'source': rule.source, 'method': 'wide_metal_min_cuts', 'owner': owner},
                    )

    return markers, {'truncated': truncated}
