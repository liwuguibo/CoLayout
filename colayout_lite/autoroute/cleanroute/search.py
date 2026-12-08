"""Flush-line A* search with 3-tier pin escape, 4-stage net ordering, and supply-tree routing."""
from __future__ import annotations

from collections import defaultdict
from heapq import heappop, heappush
from math import ceil

from shapely.geometry import box

from ...model import LiteError, Shape
from ..geometry import anchors, decode, landing_box, layer_union, shape_figures
from .flush_grid import FlushGrid, build_net_grid, compute_coarse_step
from .ir_drop import (
    SupplyBranch,
    _collect_devices,
    extract_mirror_groups,
    find_entry_pin,
    reserve_trunk,
)
from .model import RoutingModel, geom_to_rect_tuples, snap_round
from .rules import RuleChecker, ViolationRecord


def compact_points(points: list[tuple[int, int]]) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    for pt in points:
        if result and pt == result[-1]:
            continue
        result.append(pt)
        while len(result) >= 3 and (
            result[-3][0] == result[-2][0] == result[-1][0]
            or result[-3][1] == result[-2][1] == result[-1][1]
        ):
            result.pop(-2)
    return result


def path_to_shapes(path: list[tuple[int, int, int]], model: RoutingModel, net: str) -> list[Shape]:
    if not path:
        return []
    output: list[Shape] = []
    pts = [path[0][:2]]
    z = path[0][2]

    def flush_seg() -> None:
        c = compact_points(pts)
        if len(c) > 1:
            layer = model.layer_names[z]
            output.append(
                Shape(
                    kind='path',
                    lpp=(layer, 'drawing'),
                    width=model.rules[layer].width,
                    points=tuple(c),
                    style='extendExtend',
                    net_intent=net,
                )
            )

    for x, y, zz in path[1:]:
        if zz != z:
            via = next((v for j, v in model.transitions.get(z, ()) if j == zz), None)
            if via is None:
                raise LiteError('ROUTING_VIA_UNAVAILABLE')
            flush_seg()
            output.append(Shape(kind='stdVia', origin=(x, y), via_definition=via.name, net_intent=net))
            z = zz
            pts = [(x, y)]
        else:
            pts.append((x, y))
    flush_seg()
    return output


def _pin_zones(figures: list[tuple[str, object]], pad: int) -> list[tuple[int, int, int, int]]:
    zones = []
    for _l, g in figures:
        x0, y0, x1, y1 = g.bounds
        zones.append((int(x0 - pad), int(y0 - pad), int(x1 + pad), int(y1 + pad)))
    return zones


def _access_points(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    figures: list[tuple[str, object]],
    toward: tuple[float, float],
    *,
    tier: int,
    pin_zones: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int]]:
    pts: list[tuple[int, int, int]] = []
    seen: set[tuple[int, int, int]] = set()
    grid = model.grid
    for layer, geom in figures:
        if layer not in model.layer_index:
            continue
        z = model.layer_index[layer]
        hw = model.rules[layer].width // 2
        x0, y0, x1, y1 = geom.bounds
        # Flush-aligned interior access points first (keeps extendExtend wire caps flush with pin edges)
        cx_cands = (x0 + hw, x1 - hw, (x0 + x1) / 2.0)
        cy_cands = (y0 + hw, y1 - hw, (y0 + y1) / 2.0)
        flush_pts = []
        for fx in cx_cands:
            for fy in cy_cands:
                px = snap_round(fx, grid)
                py = snap_round(fy, grid)
                cap = box(px - hw, py - hw, px + hw, py + hw)
                if geom.buffer(1e-6).covers(cap):
                    flush_pts.append((px, py))
        flush_pts.sort(key=lambda p: abs(p[0] - toward[0]) + abs(p[1] - toward[1]))
        fig_pts: list[tuple[int, int, int]] = []
        for ax, ay in flush_pts:
            pt = (int(ax), int(ay), z)
            if pt in seen:
                continue
            if not checker.check_segment_move(net, layer, (ax, ay), (ax, ay), tier=tier, pin_zones=pin_zones):
                seen.add(pt)
                fig_pts.append(pt)
        if not fig_pts:
            for ax, ay in anchors(geom, grid, toward):
                pt = (int(ax), int(ay), z)
                if pt in seen:
                    continue
                if not checker.check_segment_move(net, layer, (ax, ay), (ax, ay), tier=tier, pin_zones=pin_zones):
                    seen.add(pt)
                    fig_pts.append(pt)
        pts.extend(fig_pts)
    return pts


def astar_search(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    source: list[tuple[str, object]],
    target: list[tuple[str, object]],
    coarse_step: int,
    *,
    tier: int = 0,
    preference: int = 0,
) -> tuple[list[tuple[int, int, int]], dict]:
    """Run Flush-Line A* between source and target figure lists at the given escape tier."""
    pad = max(coarse_step, model.grid * 20)
    pin_zones = _pin_zones(source + target, pad)
    t_center = target[0][1].representative_point()
    s_center = source[0][1].representative_point()
    starts = _access_points(model, checker, net, source, (t_center.x, t_center.y), tier=tier, pin_zones=pin_zones)
    goals = _access_points(model, checker, net, target, (s_center.x, s_center.y), tier=tier, pin_zones=pin_zones)
    if not starts or not goals:
        raise LiteError('PIN_ACCESS_BLOCKED', 'CleanRoute 未找到合法端子接入点。', net=net, tier=tier)

    extra = [(x, y) for x, y, _ in starts + goals]
    for local in (True, False):
        if local:
            xs_s = [x for x, _, _ in starts + goals]
            ys_s = [y for _, y, _ in starts + goals]
            margin = max(model.dbu * 3, int(max(max(xs_s) - min(xs_s), max(ys_s) - min(ys_s)) * 0.4))
            focus = (min(xs_s) - margin, min(ys_s) - margin, max(xs_s) + margin, max(ys_s) + margin)
        else:
            focus = None

        fgrid = build_net_grid(model, net, coarse_step, focus_bounds=focus, extra_points=extra)
        xs, ys = fgrid.xs, fgrid.ys
        if len(xs) * len(ys) * len(model.layer_names) > model.problem.limits.get('grid_nodes', 8000000):
            continue

        ix = {v: i for i, v in enumerate(xs)}
        iy = {v: i for i, v in enumerate(ys)}
        valid_starts = [(x, y, z) for x, y, z in starts if x in ix and y in iy]
        valid_goals = [(x, y, z) for x, y, z in goals if x in ix and y in iy]
        if not valid_starts or not valid_goals:
            continue

        targets_set = {(ix[x], iy[y], z) for x, y, z in valid_goals}
        access_xy = {(x, y) for x, y, _ in valid_starts + valid_goals}

        def via_allowed_at(px: int, py: int) -> bool:
            if (px, py) in access_xy:
                return True
            if px in fgrid.coarse_xs and py in fgrid.coarse_ys:
                return True
            # Also permit via at intersections near pin zones in escape-up-first
            if tier == 0:
                for zx0, zy0, zx1, zy1 in pin_zones:
                    if zx0 <= px <= zx1 and zy0 <= py <= zy1:
                        return True
            return False

        via_cost_base = min(r.width for r in model.rules.values()) * 6
        h_weight = float(model.problem.limits.get('heuristic_weight', 1.4))
        max_vias = int(model.problem.limits.get('max_vias_per_branch', 6))
        max_states = int(model.problem.limits.get('search_states', 500000))
        if local:
            max_states = min(max_states, 120000)

        def heuristic(px: int, py: int, pz: int) -> float:
            return h_weight * min(abs(px - gx) + abs(py - gy) + abs(pz - gz) * via_cost_base for gx, gy, gz in valid_goals)

        queue: list[tuple[float, float, int, tuple[int, int, int, int, int]]] = []
        dist: dict[tuple[int, int, int, int, int], float] = {}
        parent: dict[tuple[int, int, int, int, int], tuple[int, int, int, int, int]] = {}
        counter = 0
        for sx, sy, sz in valid_starts:
            st = (ix[sx], iy[sy], sz, 0, -1)
            dist[st] = 0.0
            heappush(queue, (heuristic(sx, sy, sz), 0.0, counter, st))
            counter += 1

        expanded = 0
        final_state = None
        while queue:
            _, cost, _, state = heappop(queue)
            if cost != dist[state]:
                continue
            xi, yi, zi, used_vias, direction = state
            origin = (xs[xi], ys[yi])
            expanded += 1
            if expanded > max_states:
                break
            if (xi, yi, zi) in targets_set:
                final_state = state
                break

            layer = model.layer_names[zi]
            pref_dir = model.rules[layer].preferred_direction
            if pref_dir == 'horizontal':
                preferred = 0
            elif pref_dir == 'vertical':
                preferred = 1
            else:
                preferred = (zi + preference) % 2

            neighbors: list[tuple[tuple[int, int, int, int, int], float]] = []
            steps = ((xi - 1, yi, 0), (xi + 1, yi, 0), (xi, yi - 1, 1), (xi, yi + 1, 1))
            planar_blocked = True
            for nxi, nyi, d in sorted(steps, key=lambda s: s[2] != preferred):
                if not (0 <= nxi < len(xs) and 0 <= nyi < len(ys)):
                    continue
                dest = (xs[nxi], ys[nyi])
                if not checker.check_segment_move(net, layer, origin, dest, tier=tier, pin_zones=pin_zones):
                    planar_blocked = False
                    length = abs(dest[0] - origin[0]) + abs(dest[1] - origin[1])
                    step_cost = float(length)
                    if d != preferred:
                        step_cost += length * 0.25
                    if direction >= 0 and direction != d:
                        step_cost += model.grid * 4
                    neighbors.append(((nxi, nyi, zi, used_vias, d), step_cost))

            if used_vias < max_vias and via_allowed_at(origin[0], origin[1]):
                for zz, via in model.transitions.get(zi, ()):
                    if not checker.check_via_move(net, origin, via, tier=tier, pin_zones=pin_zones):
                        # Escape-up-first discounts upward via cost when planar exit is tight near pins
                        v_cost = float(max(model.rules[model.layer_names[k]].width for k in (zi, zz)) * (3 if (tier == 0 and planar_blocked and zz > zi) else 6))
                        neighbors.append(((xi, yi, zz, used_vias + 1, -1), v_cost))

            for nxt, step_cost in neighbors:
                ncost = cost + step_cost
                if ncost >= dist.get(nxt, float('inf')):
                    continue
                dist[nxt] = ncost
                parent[nxt] = state
                nxi, nyi, nzi, _, _ = nxt
                heappush(queue, (ncost + heuristic(xs[nxi], ys[nyi], nzi), ncost, counter, nxt))
                counter += 1

        if final_state is not None:
            raw_path: list[tuple[int, int, int]] = []
            cur = final_state
            while cur is not None:
                raw_path.append((xs[cur[0]], ys[cur[1]], cur[2]))
                cur = parent.get(cur)
            raw_path.reverse()
            return raw_path, {
                'expanded': expanded,
                'tier': tier,
                'local': local,
                'coarse_step': fgrid.coarse_step,
                'flush_lines': fgrid.flush_x_count + fgrid.flush_y_count,
            }

    raise LiteError('NO_ROUTE', 'CleanRoute 在预算内未找到通道。', net=net, tier=tier)


def search_with_escape_tiers(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    source: list[tuple[str, object]],
    target: list[tuple[str, object]],
    coarse_step: int,
    *,
    preference: int = 0,
    allow_relaxed_tiers: bool = True,
) -> tuple[list[Shape], dict, list[ViolationRecord]]:
    """Run Tier 0 (escape-up-first) -> Tier 1 (strict escape) -> Tier 2 (overlap fallback)."""
    tiers = (0, 1, 2) if allow_relaxed_tiers else (0,)
    last_exc = None
    for tier in tiers:
        try:
            path, stats = astar_search(model, checker, net, source, target, coarse_step, tier=tier, preference=preference)
            shapes = path_to_shapes(path, model, net)
            # Record any relaxed-tier spacing violations against Tier 0 for Terminal Nudging
            tier_violations: list[ViolationRecord] = []
            if tier > 0:
                for s in shapes:
                    for layer, g in shape_figures(s, model.problem):
                        for x0, y0, x1, y1 in geom_to_rect_tuples(g):
                            tier_violations.extend(checker.check_rect(net, layer, (x0, y0, x1, y1), tier=0))
            return shapes, stats, tier_violations
        except LiteError as exc:
            last_exc = exc
            if exc.code not in ('PIN_ACCESS_BLOCKED', 'NO_ROUTE', 'ROUTE_BUDGET_EXCEEDED'):
                raise
    assert last_exc is not None
    raise last_exc


def prepare_net_records(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    groups: list,
    *,
    preference: int = 0,
) -> tuple[list[tuple[str, list[tuple[str, object]]]], list[Shape]]:
    """Materialize landing pads for local boundary pins and return terminal records."""
    records: list[tuple[str, list[tuple[str, object]]]] = []
    created_pads: list[Shape] = []
    for group in groups:
        fs = [(f.layer, decode(f.geometry)) for f in group.figures]
        if group.landing:
            pads: list[Shape] = []
            for layer, g in fs:
                if layer not in model.rules:
                    continue
                rule = model.rules[layer]
                bounds = landing_box(g, rule.width, model.grid, model.problem.bounds)
                (lx0, ly0), (lx1, ly1) = bounds
                if checker.check_rect(net, layer, (int(lx0), int(ly0), int(lx1), int(ly1)), tier=0):
                    if group.alternative_layers:
                        continue
                    raise LiteError('PIN_ACCESS_BLOCKED', '接口落点金属受阻。', pin_ids=group.pin_ids, net=net)
                pads.append(Shape(kind='rect', lpp=(layer, 'drawing'), bbox=bounds, net_intent=net))
                if group.alternative_layers:
                    break
            if not pads:
                raise LiteError('PIN_ACCESS_BLOCKED', '所有可选接口金属均受阻。', pin_ids=group.pin_ids, net=net)
            for pad in pads:
                model.add_routing_shape(pad)
            created_pads.extend(pads)
            fs = [f for pad in pads for f in shape_figures(pad, model.problem)]
        records.append((group.id, fs))
    records.sort(key=lambda row: row[0], reverse=bool(preference))
    return records, created_pads


def route_net_tree(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    groups: list,
    coarse_step: int,
    *,
    preference: int = 0,
    allow_relaxed_tiers: bool = True,
) -> tuple[list[Shape], list[dict], list[ViolationRecord]]:
    """Connect all terminal groups of `net` using Flush-Line A* + 3-tier pin escape."""
    records, created = prepare_net_records(model, checker, net, groups, preference=preference)
    diags: list[dict] = []
    term_violations: list[ViolationRecord] = []
    if not records:
        return created, diags, term_violations

    _, tree = records.pop(0)
    while records:
        union = layer_union(tree)
        attached = [
            row
            for row in records
            if any(
                l in union and ((touch := union[l].intersection(g)).area > 0 or touch.length > 0)
                for l, g in row[1]
            )
        ]
        for row in attached:
            tree += row[1]
            records.remove(row)
        if not records:
            break

        def dist(row) -> float:
            return min(g.distance(h) for _, g in tree for _, h in row[1])

        goal = min(records, key=lambda row: (dist(row), row[0]))
        tree = [(l, g) for l, g in layer_union(tree).items()]
        shapes, stats, tv = search_with_escape_tiers(
            model,
            checker,
            net,
            goal[1],
            tree,
            coarse_step,
            preference=preference,
            allow_relaxed_tiers=allow_relaxed_tiers,
        )
        for s in shapes:
            model.add_routing_shape(s)
        created.extend(shapes)
        term_violations.extend(tv)
        tree += goal[1] + [(l, g) for s in shapes for l, g in shape_figures(s, model.problem) if l in model.rules]
        records.remove(goal)
        diags.append({'net': net, **stats})
        if len(model.active_shapes()) > model.problem.limits.get('shapes', 3000):
            raise LiteError('ROUTE_BUDGET_EXCEEDED', '图形数量超过预算。')

    return created, diags, term_violations


def _group_belongs_to_branch(group, branch: SupplyBranch) -> bool:
    dev_ids = {d.uid for d in branch.devices}
    dev_names = {d.name for d in branch.devices}
    # Match via problem.pins owner or group figures inside device bounds
    for pid in group.pin_ids:
        if any(pid.startswith(uid + ':') or pid.startswith(name + '.') for uid in dev_ids for name in dev_names):
            return True
    for d in branch.devices:
        if d.bounds is None:
            continue
        dx0, dy0, dx1, dy1 = d.bounds
        db = box(dx0, dy0, dx1, dy1)
        for fig in group.figures:
            if decode(fig.geometry).intersects(db):
                return True
    return False


def route_supply_net(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    groups: list,
    coarse_step: int,
    analog_intent: dict,
    *,
    preference: int = 0,
) -> tuple[list[Shape], list[dict], list[ViolationRecord]]:
    """Construct IR-drop isolated supply tree (heavy trunks + fenced mirror branches + fallback tree)."""
    branches = extract_mirror_groups(model.problem, net, analog_intent)
    entry_pin = find_entry_pin(model, net, analog_intent)
    if not branches or entry_pin is None:
        return route_net_tree(model, checker, net, groups, coarse_step, preference=preference)

    created: list[Shape] = []
    diags: list[dict] = []
    term_violations: list[ViolationRecord] = []

    pin_owner_map = {p['id']: p.get('owner') for p in model.problem.pins}
    # Find entry group and materialize landing if virtual
    entry_group = next((g for g in groups if entry_pin['id'] in g.pin_ids), None)
    if entry_group is None:
        return route_net_tree(model, checker, net, groups, coarse_step, preference=preference)

    entry_records, entry_pads = prepare_net_records(model, checker, net, [entry_group], preference=preference)
    created.extend(entry_pads)
    entry_figs = entry_records[0][1]

    # Define compact entry_window at center of entry pin
    e_layer, e_geom = entry_figs[0]
    ex0, ey0, ex1, ey1 = e_geom.bounds
    ew_half = max(model.rules[e_layer].width, model.grid * 4)
    ecx, ecy = (ex0 + ex1) / 2.0, (ey0 + ey1) / 2.0
    win_box = box(
        max(ex0, ecx - ew_half),
        max(ey0, ecy - ew_half),
        min(ex1, ecx + ew_half),
        min(ey1, ecy + ew_half),
    )
    entry_window_figs = [(e_layer, win_box)]

    # Regions of entry pin outside entry_window (fenced during mirror-branch routing)
    entry_outside = e_geom.difference(win_box.buffer(model.grid))
    entry_outside_rects = [(e_layer, r) for r in geom_to_rect_tuples(entry_outside)]

    routed_branch_rects: list[tuple[str, tuple[int, int, int, int]]] = []
    remaining_groups = [g for g in groups if g.id != entry_group.id]

    # Map each group to a branch if applicable
    branch_groups: dict[str, list] = defaultdict(list)
    unassigned_groups: list = []
    for g in remaining_groups:
        matched_b = None
        for b in branches:
            dev_uids = {d.uid for d in b.devices}
            if any(pin_owner_map.get(pid) in dev_uids for pid in g.pin_ids) or _group_belongs_to_branch(g, b):
                matched_b = b
                break
        if matched_b is not None:
            branch_groups[matched_b.branch_id].append(g)
        else:
            unassigned_groups.append(g)

    # 1. Reserve heavy-current trunks BEFORE routing remaining branches
    heavy_done: set[str] = set()
    for branch in branches:
        b_groups = branch_groups.get(branch.branch_id, [])
        if not branch.is_heavy or not b_groups:
            continue
        pin_rect_list = []
        for g in b_groups:
            for f in g.figures:
                if f.layer in model.rules:
                    for r in geom_to_rect_tuples(decode(f.geometry)):
                        pin_rect_list.append((f.layer, r))
        e_rects = geom_to_rect_tuples(win_box)
        if pin_rect_list and e_rects:
            trunk_shapes = reserve_trunk(model, checker, net, pin_rect_list, (e_layer, e_rects[0]))
            if trunk_shapes:
                created.extend(trunk_shapes)
                for ts in trunk_shapes:
                    for tl, tg in shape_figures(ts, model.problem):
                        if tl in model.rules:
                            for tr in geom_to_rect_tuples(tg):
                                routed_branch_rects.append((tl, tr))
                diags.append({'net': net, 'branch': branch.branch_id, 'method': 'heavy_trunk', 'shapes': len(trunk_shapes)})
                if len(b_groups) == 1:
                    heavy_done.add(branch.branch_id)

    # 2. Route mirror & device branches in decreasing current order with fencing
    for branch in branches:
        if branch.branch_id in heavy_done:
            continue
        b_groups = branch_groups.get(branch.branch_id, [])
        if not b_groups:
            continue
        # Enable fencing for all previously routed branches and entry pin outside entry_window
        model.clear_fences()
        for fl, (fx0, fy0, fx1, fy1) in routed_branch_rects + entry_outside_rects:
            model.add_fence_rect(fl, fx0, fy0, fx1, fy1, owner='supply_fence')

        branch_tree = list(entry_window_figs)
        branch_shapes_this: list[Shape] = []
        try:
            for g in b_groups:
                g_figs = [(f.layer, decode(f.geometry)) for f in g.figures]
                # Skip if already touching branch_tree
                u = layer_union(branch_tree)
                if any(l in u and ((t := u[l].intersection(gf)).area > 0 or t.length > 0) for l, gf in g_figs):
                    branch_tree += g_figs
                    continue
                shs, st, tv = search_with_escape_tiers(
                    model,
                    checker,
                    net,
                    g_figs,
                    branch_tree,
                    coarse_step,
                    preference=preference,
                )
                for s in shs:
                    model.add_routing_shape(s)
                created.extend(shs)
                branch_shapes_this.extend(shs)
                term_violations.extend(tv)
                branch_tree += g_figs + [(l, gf) for s in shs for l, gf in shape_figures(s, model.problem) if l in model.rules]
                diags.append({'net': net, 'branch': branch.branch_id, 'is_mirror': branch.is_mirror_group, **st})
            for s in branch_shapes_this:
                for l, gf in shape_figures(s, model.problem):
                    if l in model.rules:
                        for r in geom_to_rect_tuples(gf):
                            routed_branch_rects.append((l, r))
        except LiteError:
            # Defer failed fenced branch to ordinary fallback tree below
            unassigned_groups.extend(b_groups)
        finally:
            model.clear_fences()

    # 3. Ordinary routing tree for stripes, guard rings, and any fallback branches
    if unassigned_groups:
        rem_created, rem_diags, rem_tv = route_net_tree(
            model,
            checker,
            net,
            groups,
            coarse_step,
            preference=preference,
        )
        created.extend(rem_created)
        diags.extend(rem_diags)
        term_violations.extend(rem_tv)

    return created, diags, term_violations


def route_output_net(
    model: RoutingModel,
    checker: RuleChecker,
    net: str,
    groups: list,
    coarse_step: int,
    analog_intent: dict,
    *,
    preference: int = 0,
) -> tuple[list[Shape], list[dict], list[ViolationRecord]]:
    """Reserve wide low-resistance trunk for output port + 2 largest output-stage devices, then route rest."""
    devices = _collect_devices(model.problem, analog_intent)
    out_devs = [
        d for d in devices.values()
        if net in (d.terminals.get('D'), d.terminals.get('S'))
    ]
    out_devs.sort(
        key=lambda d: (
            d.current_ua,
            ((d.bounds[2] - d.bounds[0]) * (d.bounds[3] - d.bounds[1])) if d.bounds else 0,
        ),
        reverse=True,
    )
    top_two_uids = {d.uid for d in out_devs[:2]}
    entry_pin = find_entry_pin(model, net, analog_intent)
    created: list[Shape] = []
    diags: list[dict] = []

    if top_two_uids and entry_pin is not None:
        pin_owner_map = {p['id']: p.get('owner') for p in model.problem.pins}
        entry_group = next((g for g in groups if entry_pin['id'] in g.pin_ids), None)
        if entry_group is not None:
            e_recs, e_pads = prepare_net_records(model, checker, net, [entry_group], preference=preference)
            created.extend(e_pads)
            e_layer, e_geom = e_recs[0][1][0]
            e_rects = geom_to_rect_tuples(e_geom)
            if e_rects:
                for g in groups:
                    if g.id == entry_group.id:
                        continue
                    if any(pin_owner_map.get(pid) in top_two_uids for pid in g.pin_ids):
                        p_rects = [
                            (f.layer, r)
                            for f in g.figures
                            if f.layer in model.rules
                            for r in geom_to_rect_tuples(decode(f.geometry))
                        ]
                        if p_rects:
                            t_shapes = reserve_trunk(model, checker, net, p_rects, (e_layer, e_rects[0]))
                            if t_shapes:
                                created.extend(t_shapes)
                                diags.append({'net': net, 'method': 'output_trunk', 'shapes': len(t_shapes)})

    rem_created, rem_diags, rem_tv = route_net_tree(model, checker, net, groups, coarse_step, preference=preference)
    created.extend(rem_created)
    diags.extend(rem_diags)
    return created, diags, rem_tv
