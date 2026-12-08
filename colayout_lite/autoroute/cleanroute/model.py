"""Integer-DBU spatial routing model with device/routing metal separation and fencing."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from math import ceil, floor
from shapely.geometry import box

from ...model import Shape
from ..geometry import decode, shape_figures


@dataclass(frozen=True)
class RectObj:
    x0: int
    y0: int
    x1: int
    y1: int
    layer: str
    net: str | None
    role: str  # 'pin' | 'device_metal' | 'guard_ring' | 'stripe' | 'routing' | 'cut' | 'fence' | 'unknown'
    owner: str
    shape_index: int = -1


def snap_round(v: float, grid: int) -> int:
    return int(round(v / grid) * grid)


def snap_floor(v: float, grid: int) -> int:
    return int(floor(v / grid) * grid)


def snap_ceil(v: float, grid: int) -> int:
    return int(ceil(v / grid) * grid)


def geom_to_rect_tuples(geom) -> list[tuple[int, int, int, int]]:
    """Decompose polygon/multipolygon into tight integer DBU rectangles.

    For orthogonal shapes or simple boxes, uses exact bounds when area matches,
    otherwise partitions bounds or strips along Y to preserve non-convex shapes.
    """
    if geom.is_empty:
        return []
    polys = [geom] if geom.geom_type == 'Polygon' else [g for g in geom.geoms if g.geom_type == 'Polygon' and not g.is_empty]
    rects: list[tuple[int, int, int, int]] = []
    for p in polys:
        x0, y0, x1, y1 = p.bounds
        ix0, iy0, ix1, iy1 = int(floor(x0)), int(floor(y0)), int(ceil(x1)), int(ceil(y1))
        if ix1 <= ix0 or iy1 <= iy0:
            continue
        box_area = (x1 - x0) * (y1 - y0)
        if abs(p.area - box_area) <= max(1.0, 1e-4 * box_area):
            rects.append((ix0, iy0, ix1, iy1))
            continue
        # Horizontal slab decomposition at unique Y coordinates for rectilinear polygons
        ys = sorted({round(pt[1]) for pt in p.exterior.coords} | {round(pt[1]) for hole in p.interiors for pt in hole.coords})
        if len(ys) >= 2 and len(ys) <= 64:
            added = False
            for ya, yb in zip(ys, ys[1:]):
                if yb <= ya:
                    continue
                strip = p.intersection(box(x0 - 1, ya, x1 + 1, yb))
                if strip.is_empty:
                    continue
                sp = [strip] if strip.geom_type == 'Polygon' else [g for g in strip.geoms if g.geom_type == 'Polygon' and g.area > 0]
                for s in sp:
                    sx0, sy0, sx1, sy1 = s.bounds
                    rects.append((int(floor(sx0)), int(floor(sy0)), int(ceil(sx1)), int(ceil(sy1))))
                    added = True
            if added:
                continue
        rects.append((ix0, iy0, ix1, iy1))
    return rects


class SpatialBucketIndex:
    """Fast integer-DBU 2D spatial hash index avoiding Shapely calls in A* hot loop."""

    def __init__(self, cell_size: int = 2000):
        self.cell_size = max(100, int(cell_size))
        self._buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        self._items: list[RectObj | None] = []

    def add(self, item: RectObj) -> int:
        idx = len(self._items)
        self._items.append(item)
        cs = self.cell_size
        cx0, cy0 = item.x0 // cs, item.y0 // cs
        cx1, cy1 = item.x1 // cs, item.y1 // cs
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                self._buckets[(cx, cy)].append(idx)
        return idx

    def remove(self, idx: int) -> None:
        item = self._items[idx]
        if item is None:
            return
        cs = self.cell_size
        cx0, cy0 = item.x0 // cs, item.y0 // cs
        cx1, cy1 = item.x1 // cs, item.y1 // cs
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                bucket = self._buckets.get((cx, cy))
                if bucket and idx in bucket:
                    bucket.remove(idx)
        self._items[idx] = None

    def query(self, x0: int, y0: int, x1: int, y1: int, pad: int = 0) -> list[RectObj]:
        cs = self.cell_size
        cx0, cy0 = (x0 - pad) // cs, (y0 - pad) // cs
        cx1, cy1 = (x1 + pad) // cs, (y1 + pad) // cs
        seen: set[int] = set()
        out: list[RectObj] = []
        qx0, qy0, qx1, qy1 = x0 - pad, y0 - pad, x1 + pad, y1 + pad
        for cx in range(cx0, cx1 + 1):
            for cy in range(cy0, cy1 + 1):
                for idx in self._buckets.get((cx, cy), ()):
                    if idx in seen:
                        continue
                    seen.add(idx)
                    item = self._items[idx]
                    if item is None:
                        continue
                    if item.x1 >= qx0 and item.x0 <= qx1 and item.y1 >= qy0 and item.y0 <= qy1:
                        out.append(item)
        return out

    def all_items(self) -> list[RectObj]:
        return [item for item in self._items if item is not None]


class RoutingModel:
    """CleanRoute internal representation separating fixed device metal and routing metal."""

    def __init__(self, problem):
        self.problem = problem
        self.grid = int(problem.grid)
        self.dbu = int(problem.dbu_per_micron)
        (rx0, ry0), (rx1, ry1) = problem.bounds
        self.roi = (int(rx0), int(ry0), int(rx1), int(ry1))
        self.rules = {r.name: r for r in problem.layers}
        self.layer_names = [r.name for r in problem.layers]
        self.layer_index = {name: i for i, name in enumerate(self.layer_names)}
        self.vias = {v.name: v for v in problem.via_rules}
        self.cut_layers = {v.cut_layer for v in problem.via_rules}
        self.cut_spacings = {}
        for v in problem.via_rules:
            self.cut_spacings[v.cut_layer] = max(self.cut_spacings.get(v.cut_layer, 0), int(ceil(v.cut_spacing)))

        from ..layers import transition
        self.transitions = {
            i: [(j, v) for j in range(len(self.layer_names)) if j != i and (v := transition(problem, i, j))]
            for i in range(len(self.layer_names))
        }
        self.via_footprints = {
            v.name: {f.layer: geom_to_rect_tuples(decode(f.geometry))[0] for f in v.footprints}
            for v in problem.via_rules
        }

        max_step = max((r.width + int(ceil(r.spacing)) for r in problem.layers), default=500)
        bucket_size = max(1000, max_step * 4)
        self.fixed_index: dict[str, SpatialBucketIndex] = {
            l: SpatialBucketIndex(bucket_size) for l in (*self.layer_names, *self.cut_layers)
        }
        self.routing_index: dict[str, SpatialBucketIndex] = {
            l: SpatialBucketIndex(bucket_size) for l in (*self.layer_names, *self.cut_layers)
        }
        self.barrier_index: dict[str, SpatialBucketIndex] = {
            l: SpatialBucketIndex(bucket_size) for l in self.layer_names
        }
        self.barrier_access: dict[str, list[tuple[tuple[int, int, int, int], dict[str, list[tuple[int, int, int, int]]], str, bool]]] = defaultdict(list)
        self.no_repair_zones: dict[str, list[tuple[int, int, int, int]]] = defaultdict(list)
        self.fence_index: dict[str, SpatialBucketIndex] = {
            l: SpatialBucketIndex(bucket_size) for l in self.layer_names
        }

        self.routing_shapes: list[Shape | None] = []
        self._shape_to_indices: dict[int, list[tuple[str, int]]] = {}
        self.fixed_by_net_layer: dict[tuple[str, str], list[RectObj]] = defaultdict(list)
        self.pin_rects_by_net_layer: dict[tuple[str, str], list[RectObj]] = defaultdict(list)

        self._load_fixed(problem)

    def _load_fixed(self, problem) -> None:
        # Load barriers first (keepouts, child module blocks, native windows)
        for barrier in problem.barriers:
            if barrier.layer not in self.rules:
                continue
            b_geom = decode(barrier.geometry)
            b_rects = geom_to_rect_tuples(b_geom)
            access_rects: dict[str, list[tuple[int, int, int, int]]] = {}
            for net, raw_acc in barrier.access.items():
                access_rects[net] = geom_to_rect_tuples(decode(raw_acc))
            for bx0, by0, bx1, by1 in b_rects:
                self.barrier_index[barrier.layer].add(
                    RectObj(bx0, by0, bx1, by1, layer=barrier.layer, net=None, role='barrier', owner=barrier.owner)
                )
                self.barrier_access[barrier.layer].append(((bx0, by0, bx1, by1), access_rects, barrier.owner, barrier.no_repair_patch))
                if barrier.no_repair_patch:
                    self.no_repair_zones[barrier.layer].append((bx0, by0, bx1, by1))

        # Load fixed materials
        for row in problem.materials:
            if row.layer not in self.fixed_index:
                continue
            geom = decode(row.geometry)
            role = getattr(row, 'role', 'unknown')
            for x0, y0, x1, y1 in geom_to_rect_tuples(geom):
                obj = RectObj(x0, y0, x1, y1, layer=row.layer, net=row.net, role=role, owner=row.owner)
                self.fixed_index[row.layer].add(obj)
                if row.net is not None and row.layer in self.rules:
                    self.fixed_by_net_layer[(row.net, row.layer)].append(obj)
                    if role in ('pin', 'guard_ring', 'stripe'):
                        self.pin_rects_by_net_layer[(row.net, row.layer)].append(obj)

        # Also record explicit pin figures so flush lines include every pin edge
        for pin in problem.pins:
            net = pin.get('net')
            if not net:
                continue
            for fig in pin.get('figures', ()):
                layer = fig['layer']
                if layer not in self.rules:
                    continue
                for x0, y0, x1, y1 in geom_to_rect_tuples(decode(fig['geometry'])):
                    obj = RectObj(x0, y0, x1, y1, layer=layer, net=net, role='pin', owner=pin.get('id', ''))
                    self.pin_rects_by_net_layer[(net, layer)].append(obj)

        # Reserve non-current-net local boundary pin obligations and child port escapes
        from ..geometry import landing_box
        for pin in problem.pins:
            if not pin.get('local'):
                continue
            net = pin.get('net')
            for fig in pin.get('figures', ()):
                layer = fig['layer']
                if layer not in self.rules:
                    continue
                bounds = landing_box(decode(fig['geometry']), self.rules[layer].width, self.grid, problem.bounds)
                (lx0, ly0), (lx1, ly1) = bounds
                obj = RectObj(int(lx0), int(ly0), int(lx1), int(ly1), layer=layer, net=net, role='pin', owner=pin['id'])
                self.fixed_index[layer].add(obj)
                if net:
                    self.pin_rects_by_net_layer[(net, layer)].append(obj)

        from ..port_escape import escapes
        for pin_net, layer, geom, uid, _pt in escapes(problem):
            if layer not in self.fixed_index:
                continue
            for x0, y0, x1, y1 in geom_to_rect_tuples(geom):
                self.fixed_index[layer].add(
                    RectObj(x0, y0, x1, y1, layer=layer, net=pin_net, role='pin', owner=uid)
                )

    def add_routing_shape(self, shape: Shape) -> int:
        s_idx = len(self.routing_shapes)
        self.routing_shapes.append(shape)
        entries: list[tuple[str, int]] = []
        for layer, geom in shape_figures(shape, self.problem):
            if layer not in self.routing_index:
                continue
            role = 'cut' if layer in self.cut_layers else 'routing'
            for x0, y0, x1, y1 in geom_to_rect_tuples(geom):
                rect = RectObj(
                    x0, y0, x1, y1,
                    layer=layer,
                    net=shape.net_intent,
                    role=role,
                    owner=f'route:{s_idx}',
                    shape_index=s_idx,
                )
                r_idx = self.routing_index[layer].add(rect)
                entries.append((layer, r_idx))
        self._shape_to_indices[s_idx] = entries
        return s_idx

    def remove_routing_shape(self, s_idx: int) -> None:
        if s_idx < 0 or s_idx >= len(self.routing_shapes) or self.routing_shapes[s_idx] is None:
            return
        self.routing_shapes[s_idx] = None
        for layer, r_idx in self._shape_to_indices.pop(s_idx, ()):
            self.routing_index[layer].remove(r_idx)

    def clear_fences(self) -> None:
        bucket_size = self.fence_index[self.layer_names[0]].cell_size if self.layer_names else 2000
        self.fence_index = {l: SpatialBucketIndex(bucket_size) for l in self.layer_names}

    def add_fence_rect(self, layer: str, x0: int, y0: int, x1: int, y1: int, owner: str = 'fence') -> None:
        if layer in self.fence_index and x1 > x0 and y1 > y0:
            self.fence_index[layer].add(RectObj(x0, y0, x1, y1, layer=layer, net=None, role='fence', owner=owner))

    def active_shapes(self) -> list[Shape]:
        return [s for s in self.routing_shapes if s is not None]

    def in_no_repair_zone(self, layer: str, x0: int, y0: int, x1: int, y1: int) -> bool:
        for zx0, zy0, zx1, zy1 in self.no_repair_zones.get(layer, ()):
            if x1 > zx0 and x0 < zx1 and y1 > zy0 and y0 < zy1:
                return True
        return False
