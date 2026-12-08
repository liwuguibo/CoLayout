"""Technology-driven metal selection and frozen standard-via graph."""
from ..model import LiteError
from ..routing_widths import width_dbu
from ..routing_rules import routing_capabilities,_via_template,_threshold
from .models import LayerRule,ViaRule
from .geometry import figure


def capabilities(technology,drc):
    caps=routing_capabilities(technology,drc)
    return {'layers':caps['layers'],'layer_pairs':caps['layer_pairs'],
            'default_layers':[r['layer'] for r in caps['layers'] if r['supported']][:2]}


def resolve(technology,drc,selected=None):
    caps=capabilities(technology,drc);selected=tuple(caps['default_layers'] if selected is None else selected)
    supported={r['layer'] for r in caps['layers'] if r['supported']}
    if not selected or len(set(selected))!=len(selected) or not set(selected)<=supported:
        raise LiteError('ROUTING_LAYER_SCOPE','请选择至少一个规则完整的可布线金属层。',selected=selected,capabilities=caps)
    names=tuple(r['layer'] for r in caps['layers'] if r['layer'] in selected)
    scale=technology.dbu_per_micron
    adv=drc.advanced_rules
    directions=drc.design_warnings.directions
    rules=tuple(LayerRule(
        name=n,
        width=width_dbu(technology,n,_threshold(drc,'width',n)),
        spacing=_threshold(drc,'spacing',n)*scale,
        minimum_area=(_threshold(drc,'area',n) or 0)*scale*scale,
        prl_rules=tuple({'id':r.id,'min_width':r.min_width_um*scale,'parallel_run_length':r.parallel_run_length_um*scale,'spacing':r.spacing_um*scale}
                        for r in adv.prl_spacing if r.enabled and r.layer==n),
        eol_rules=tuple({'id':r.id,'eol_width':r.eol_width_um*scale,'eol_within':r.eol_within_um*scale,'spacing':r.spacing_um*scale,'parallel_edge':r.parallel_edge_um*scale}
                        for r in adv.eol_spacing if r.enabled and r.layer==n),
        short_edge=next(({'id':r.id,'min_edge':r.min_edge_um*scale,'max_consecutive':r.max_consecutive}
                         for r in adv.short_edges if r.enabled and r.layer==n),None),
        wide_metal_min_cuts=tuple({'id':r.id,'cut_layer':r.cut_layer,'min_metal_width':r.min_metal_width_um*scale,'min_cuts':r.min_cuts,'within':r.within_um*scale}
                                  for r in adv.wide_metal_cuts if r.enabled and r.metal_layer==n),
        preferred_direction=(directions[n].preferred if n in directions and directions[n].enabled else None),
    ) for n in names)
    vias=[];edges={n:set() for n in names};checked=[]
    for row in caps['layer_pairs']:
        if not row['supported'] or not set(row['layers'])<=set(names):continue
        definition,footprints=_via_template(technology,drc,row['via_definition'])
        # Every generated metal enclosure must be on an explicitly chosen layer.
        if any(l not in names and l!=definition['cut_layer'] for l in footprints):continue
        defaults=definition.get('defaults',{})
        vias.append(ViaRule(
            name=row['via_definition'],
            cut_layer=definition['cut_layer'],
            footprints=tuple(figure(l,g) for l,g in footprints.items()),
            cut_spacing=_threshold(drc,'spacing',definition['cut_layer'])*scale,
            layer1=definition.get('layer1'),
            layer2=definition.get('layer2'),
            cut_width=defaults.get('cutWidth'),
            cut_height=defaults.get('cutHeight'),
            cut_spacing_xy=tuple(defaults['cutSpacing']) if defaults.get('cutSpacing') else None,
            layer1_enc=tuple(defaults['layer1Enc']) if defaults.get('layer1Enc') else None,
            layer2_enc=tuple(defaults['layer2Enc']) if defaults.get('layer2Enc') else None,
            allow_array=all(k in defaults for k in ('cutWidth','cutHeight','cutSpacing','layer1Enc','layer2Enc')),
        ))
        a,b=row['layers'];edges[a].add(b);edges[b].add(a);checked.append(row['cut_width_rule_checked'])
    reached={names[0]}
    while True:
        more=reached|set().union(*(edges[n] for n in reached))
        if more==reached:break
        reached=more
    if reached!=set(names):raise LiteError('ROUTING_LAYER_DISCONNECTED','所选层之间没有完整的已验证标准过孔通道；请选择连续且规则完整的金属层。',selected=names,reachable=sorted(reached))
    return rules,tuple(vias),all(checked)


def transition(problem,a,b):
    pair={problem.layers[a].name,problem.layers[b].name}
    return next((v for v in problem.via_rules if pair<={f.layer for f in v.footprints}),None)


def cut_spacing(problem,layer):
    return max(v.cut_spacing for v in problem.via_rules if v.cut_layer==layer)
