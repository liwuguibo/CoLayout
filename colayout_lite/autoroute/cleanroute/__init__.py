"""CleanRoute: Hierarchical rule enforcement, IR-drop isolation, and flush-line grid router."""
from __future__ import annotations

from ...model import LiteError
from ..models import PluginResult, Proposal
from .flush_grid import compute_coarse_step
from .model import RoutingModel
from .post_route import repair_all
from .rules import RuleChecker, count_violations
from .search import route_net_tree, route_output_net, route_supply_net
from .symmetry import infer_symmetry_axis, route_matched_pair


def solve_candidate(problem, *, variant: int = 0) -> Proposal:
    model = RoutingModel(problem)
    checker = RuleChecker(model)
    analog_intent = dict(problem.analog_intent or {})
    coarse_step, unit_step = compute_coarse_step(model)
    axis = infer_symmetry_axis(model, analog_intent)

    groups_by_net: dict[str, list] = {}
    for group in problem.groups:
        groups_by_net.setdefault(group.net, []).append(group)

    input_sources = list(analog_intent.get('input_pair_source_nets', ()))
    supply_nets = list(analog_intent.get('supply_nets', ()))
    output_nets = list(analog_intent.get('output_nets', ()))
    matched_pairs = [tuple(p) for p in analog_intent.get('matched_pairs', ())]

    supply_set = set(supply_nets)
    diagnostics: list[dict] = [
        {
            'phase': 'grid',
            'coarse_step': coarse_step,
            'unit_step': unit_step,
            'symmetry_axis': axis,
        }
    ]
    routed: set[str] = set()
    terminal_violations = []

    def handle_error(net: str, exc: LiteError) -> None:
        diagnostics.append({'net': net, 'code': exc.code, 'message': str(exc), 'details': exc.details})

    # 1. Input-pair source connections first
    for net in input_sources:
        if net in routed or net not in groups_by_net:
            continue
        routed.add(net)
        try:
            _, diags, tv = route_net_tree(model, checker, net, groups_by_net[net], coarse_step, preference=variant)
            diagnostics.extend(diags)
            terminal_violations.extend(tv)
        except LiteError as exc:
            handle_error(net, exc)

    # 2. Supply trees (IR-drop isolation + heavy trunks)
    for net in supply_nets:
        if net in routed or net not in groups_by_net:
            continue
        routed.add(net)
        try:
            _, diags, tv = route_supply_net(
                model, checker, net, groups_by_net[net], coarse_step, analog_intent, preference=variant
            )
            diagnostics.extend(diags)
            terminal_violations.extend(tv)
        except LiteError as exc:
            handle_error(net, exc)

    # 3. Matched signal pairs (supply trees take precedence over symmetry)
    for net_a, net_b in matched_pairs:
        if net_a in supply_set or net_b in supply_set:
            continue
        if net_a in routed or net_b in routed:
            continue
        if net_a not in groups_by_net or net_b not in groups_by_net:
            continue
        routed.add(net_a)
        routed.add(net_b)
        try:
            _, diags, tv = route_matched_pair(
                model,
                checker,
                net_a,
                net_b,
                groups_by_net[net_a],
                groups_by_net[net_b],
                coarse_step,
                axis,
                preference=variant,
            )
            diagnostics.extend(diags)
            terminal_violations.extend(tv)
        except LiteError as exc:
            handle_error(f'{net_a}/{net_b}', exc)

    # 4. Remaining signal nets (output nets with optional wide trunk first, then sorted remaining nets)
    remaining = sorted(
        (n for n in groups_by_net if n not in routed),
        key=lambda n: (0 if n in output_nets else 1, -len(groups_by_net[n]), n),
        reverse=False,
    )
    if variant == 1:
        # Alternate tie-breaker for secondary candidate
        remaining = sorted(
            (n for n in groups_by_net if n not in routed),
            key=lambda n: (0 if n in output_nets else 1, len(groups_by_net[n]), n),
        )

    for net in remaining:
        routed.add(net)
        try:
            if net in output_nets:
                _, diags, tv = route_output_net(
                    model, checker, net, groups_by_net[net], coarse_step, analog_intent, preference=variant
                )
            else:
                _, diags, tv = route_net_tree(
                    model, checker, net, groups_by_net[net], coarse_step, preference=variant
                )
            diagnostics.extend(diags)
            terminal_violations.extend(tv)
        except LiteError as exc:
            handle_error(net, exc)

    # Post-routing hierarchical repair pipeline
    repair_stats = repair_all(model, checker)
    final_records = checker.check_all()
    diagnostics.append(
        {
            'phase': 'cleanroute_repair',
            'repairs': repair_stats,
            'initial_terminal_violations': len(terminal_violations),
            'final_violations': count_violations(final_records),
        }
    )

    title = 'CleanRoute（分层规则·压降隔离·齐平网格）' if variant == 0 else 'CleanRoute（备选方向·逆序）'
    return Proposal(
        title=title,
        shapes=tuple(model.active_shapes()),
        diagnostics=tuple(diagnostics),
        parameters={
            'algorithm': 'cleanroute',
            'variant': variant,
            'coarse_step': coarse_step,
            'repairs': repair_stats,
        },
    )


def generate(problem, count: int = 2) -> PluginResult:
    candidates = tuple(solve_candidate(problem, variant=i % 2) for i in range(max(1, min(count, 2))))
    return PluginResult(
        request_id=problem.request_id,
        source_digest=problem.source_digest,
        candidates=candidates,
    )
