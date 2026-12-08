"""Flush-line routing grid: coarse pin-accessible grid + net-specific edge-aligned flush lines."""
from __future__ import annotations

from dataclasses import dataclass
from math import ceil, floor

from .model import RoutingModel, snap_ceil, snap_floor, snap_round


@dataclass(frozen=True)
class FlushGrid:
    coarse_step: int
    unit_step: int
    xs: tuple[int, ...]
    ys: tuple[int, ...]
    coarse_xs: frozenset[int]
    coarse_ys: frozenset[int]
    flush_x_count: int
    flush_y_count: int


def unit_pitch(model: RoutingModel) -> int:
    """S = max_l (min_width_l + min_spacing_l) snapped up to grid."""
    raw = max((r.width + int(ceil(r.spacing)) for r in model.rules.values()), default=model.grid * 4)
    return max(model.grid, snap_ceil(raw, model.grid))


def _pin_window_for_rect(model: RoutingModel, layer: str, net: str, rect: tuple[int, int, int, int]) -> int | None:
    """Compute available via-center span around a pin between neighboring other-net metal."""
    if layer not in model.rules:
        return None
    rule = model.rules[layer]
    half_w = rule.width / 2.0
    via_r = max(
        (
            max(abs(fp[0]), abs(fp[1]), abs(fp[2]), abs(fp[3]))
            for v in model.vias.values()
            if (fp := model.via_footprints.get(v.name, {}).get(layer)) is not None
        ),
        default=half_w,
    )
    need = max(half_w, via_r) + rule.spacing
    x0, y0, x1, y1 = rect
    rx0, ry0, rx1, ry1 = model.roi
    pad = int(ceil(need + unit_pitch(model) * 4))
    left_limit = rx0 + need
    right_limit = rx1 - need
    bot_limit = ry0 + need
    top_limit = ry1 - need

    for other in model.fixed_index[layer].query(x0, y0, x1, y1, pad=pad):
        if other.net == net and net is not None:
            continue
        # Only obstacles overlapping in Y constrain X window
        if other.y1 > y0 - need and other.y0 < y1 + need:
            if other.x1 <= x0:
                left_limit = max(left_limit, other.x1 + need)
            elif other.x0 >= x1:
                right_limit = min(right_limit, other.x0 - need)
        # Only obstacles overlapping in X constrain Y window
        if other.x1 > x0 - need and other.x0 < x1 + need:
            if other.y1 <= y0:
                bot_limit = max(bot_limit, other.y1 + need)
            elif other.y0 >= y1:
                top_limit = min(top_limit, other.y0 - need)

    span_x = int(floor(right_limit - left_limit))
    span_y = int(floor(top_limit - bot_limit))
    candidates = [s for s in (span_x, span_y) if s > 0]
    if not candidates:
        return None
    return max(candidates)


def compute_coarse_step(model: RoutingModel) -> tuple[int, int]:
    """Choose coarse step = largest multiple k*S fitting within the narrowest pin window."""
    s = unit_pitch(model)
    windows: list[int] = []
    for pin in model.problem.pins:
        net = pin.get('net')
        if not net:
            continue
        for fig in pin.get('figures', ()):
            layer = fig['layer']
            if layer not in model.rules:
                continue
            from ..geometry import decode
            from .model import geom_to_rect_tuples
            for rect in geom_to_rect_tuples(decode(fig['geometry'])):
                win = _pin_window_for_rect(model, layer, net, rect)
                if win is not None and win >= s:
                    windows.append(win)
    if not windows:
        return s, s
    narrowest = min(windows)
    k = max(1, min(4, narrowest // s))
    return snap_round(k * s, model.grid), s


def build_net_grid(
    model: RoutingModel,
    net: str,
    coarse_step: int,
    *,
    focus_bounds: tuple[int, int, int, int] | None = None,
    extra_points: list[tuple[int, int]] | None = None,
) -> FlushGrid:
    """Build coarse routing grid augmented ONLY with `net`'s own device-metal flush lines."""
    rx0, ry0, rx1, ry1 = model.roi
    if focus_bounds is not None:
        fx0, fy0, fx1, fy1 = focus_bounds
        bx0, by0 = max(rx0, fx0), max(ry0, fy0)
        bx1, by1 = min(rx1, fx1), min(ry1, fy1)
    else:
        bx0, by0, bx1, by1 = rx0, ry0, rx1, ry1

    grid = model.grid
    step = max(grid, snap_round(coarse_step, grid))
    # Align coarse origin to ROI snapped to grid
    start_x = snap_ceil(bx0, grid)
    start_y = snap_ceil(by0, grid)
    coarse_x_list = list(range(start_x, bx1 + 1, step))
    coarse_y_list = list(range(start_y, by1 + 1, step))
    if not coarse_x_list:
        coarse_x_list = [snap_round((bx0 + bx1) / 2, grid)]
    if not coarse_y_list:
        coarse_y_list = [snap_round((by0 + by1) / 2, grid)]

    coarse_xs = set(coarse_x_list)
    coarse_ys = set(coarse_y_list)
    xs = set(coarse_x_list)
    ys = set(coarse_y_list)

    flush_xs: set[int] = set()
    flush_ys: set[int] = set()

    def add_x(val: float) -> None:
        sv = snap_round(val, grid)
        if bx0 <= sv <= bx1:
            xs.add(sv)
            flush_xs.add(sv)

    def add_y(val: float) -> None:
        sv = snap_round(val, grid)
        if by0 <= sv <= by1:
            ys.add(sv)
            flush_ys.add(sv)

    # Flush lines from `net`'s OWN pins, guard rings, and power stripes ONLY
    for layer, rule in model.rules.items():
        hw = rule.width / 2.0
        for obj in model.pin_rects_by_net_layer.get((net, layer), ()):
            add_x(obj.x0 + hw)
            add_x(obj.x1 - hw)
            add_y(obj.y0 + hw)
            add_y(obj.y1 - hw)
            # Also add centerline for narrow pins so via landing remains centered
            if obj.x1 - obj.x0 <= rule.width * 2:
                add_x((obj.x0 + obj.x1) / 2.0)
            if obj.y1 - obj.y0 <= rule.width * 2:
                add_y((obj.y0 + obj.y1) / 2.0)

    if extra_points:
        for px, py in extra_points:
            if bx0 <= px <= bx1:
                xs.add(snap_round(px, grid))
            if by0 <= py <= by1:
                ys.add(snap_round(py, grid))

    return FlushGrid(
        coarse_step=step,
        unit_step=unit_pitch(model),
        xs=tuple(sorted(xs)),
        ys=tuple(sorted(ys)),
        coarse_xs=frozenset(coarse_xs),
        coarse_ys=frozenset(coarse_ys),
        flush_x_count=len(flush_xs - coarse_xs),
        flush_y_count=len(flush_ys - coarse_ys),
    )
