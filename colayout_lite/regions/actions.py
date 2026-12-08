"""Transactional local region commands. GUI is a thin adapter to this service."""
from uuid import uuid4
from math import lcm,floor,ceil
from .models import OperationRegion,InterfacePin,MarkupBox,RoutingKeepout,contains,overlaps
from .query import object_bounds,owner_map,children,members,metals,boundary,all_exempt_uids
from ..local_models import LocalData
from ..editor import projected
from ..model import LiteError
from ..interface_layers import overlaps_layers,fully_blocked


class RegionActions:
    def __init__(self,editor):self.editor=editor

    def _publish(self,**changes):
        self.editor.check_revision(None)
        local=LocalData.model_validate(self.editor.w.local_data.model_copy(update=changes).model_dump())
        if local!=self.editor.w.local_data:
            candidate=self.editor.w.model_copy(update={'local_data':local})
            from .constraints import validate_workspace
            validate_workspace(candidate,self.editor.profile)
            self.editor.publish(candidate)

    def _region(self,ident):
        region=self.editor.w.local_data.regions.get(ident)
        if region is None:raise LiteError('REGION_MISSING',ident)
        return region

    def set_pin_mode(self, ident, mode):
        if mode not in ('fixed', 'directional'):
            raise LiteError('INVALID_PIN_MODE')
        region = self._region(ident)
        self.editor.work_sessions.assert_editable(ident)
        if mode != region.pin_mode:
            self._update(region, pin_mode=mode, interface_revision=region.interface_revision+1)

    def _update(self,region,**changes):
        updated=region.model_copy(update={**changes,'revision':region.revision+1})
        self._publish(regions={**self.editor.w.local_data.regions,region.id:updated})

    def snap_box(self,bounds):
        grid=self.editor.profile.grid
        values=[round(v) if abs(v-round(v))<1e-6 else v for v in bounds]
        if values[0]==values[2] or values[1]==values[3]:raise LiteError('INVALID_BOUNDS','框须有正面积。')
        bbox=((floor(min(values[0],values[2])/grid)*grid,floor(min(values[1],values[3])/grid)*grid),
              (ceil(max(values[0],values[2])/grid)*grid,ceil(max(values[1],values[3])/grid)*grid))
        # Also validate finite integer bounds, nonzero area and native range.
        MarkupBox(id='validation',bbox=bbox)
        return bbox

    def create(self,bounds,name='',*,parent_id=None,exempt_uids=()):
        w=self.editor.w;bbox=self.snap_box(bounds);regions=dict(w.local_data.regions);owners=owner_map(w)
        if parent_id and not contains(self._region(parent_id).bbox,bbox):raise LiteError('REGION_OUTSIDE_PARENT')
        adopted=[]
        for child in children(w,parent_id):
            if overlaps(bbox,child.bbox):
                if not contains(bbox,child.bbox):raise LiteError('REGION_PARTIAL_OVERLAP','操作区不能部分交叠；请完整包住子区域。',region=child.id)
                adopted.append(child.id)
        objects=projected(w)
        external_owners={None}
        anc=parent_id
        while anc is not None and anc in regions:
            external_owners.add(anc);anc=regions[anc].parent_id
        for uid in exempt_uids or ():
            obj=objects.get(uid)
            if obj is None or uid in w.baseline.text_owners:
                raise LiteError('INVALID_EXEMPT_OBJECT','只能豁免当前或外层父级拥有的物理几何对象。',uid=uid)
            if owners.get(uid) not in external_owners:
                raise LiteError('INVALID_EXEMPT_OBJECT','只能豁免当前或外层父级拥有的物理几何对象。',uid=uid)
        exempt_pool=set(w.local_data.exempt_uids)|set(exempt_uids or ())
        for rid in external_owners:
            if rid is not None and rid in regions:
                exempt_pool.update(regions[rid].exempt_uids)
        direct=[];partial=[];region_exempt=[]
        for uid,obj in objects.items():
            if uid in w.baseline.text_owners:continue
            owner_id=owners.get(uid)
            if uid in exempt_pool and owner_id in external_owners:
                b=object_bounds(w,obj,self.editor.profile)
                if b is None:
                    if obj.kind in ('inst','mosaic'):raise LiteError('OBJECT_BOUNDS_MISSING',uid)
                    continue
                if contains(bbox,b) or overlaps(bbox,b):region_exempt.append(uid)
                continue
            if owner_id!=parent_id:continue
            b=object_bounds(w,obj,self.editor.profile)
            if b is None:
                if obj.kind in ('inst','mosaic'):raise LiteError('OBJECT_BOUNDS_MISSING',uid)
                continue
            if contains(bbox,b):direct.append(uid)
            elif overlaps(bbox,b):partial.append(uid)
        bad=next((u for u in (exempt_uids or ()) if u not in region_exempt),None)
        if bad is not None:raise LiteError('INVALID_EXEMPT_OBJECT','只能豁免与新操作区重叠或位于其中的物理几何对象。',uid=bad)
        if partial:raise LiteError('REGION_CUTS_OBJECTS','框边穿过已有对象，请调整框或将跨界对象设为豁免。',uids=partial,enclosed_uids=direct)
        if not direct and not adopted and not region_exempt:raise LiteError('REGION_EMPTY','请框住器件、导线、豁免对象或已封装子区域。')
        ident='area-'+uuid4().hex
        region=OperationRegion(id=ident,name=name.strip() or f'操作区 {len(regions)+1}',bbox=bbox,parent_id=parent_id,
            object_uids=tuple(sorted(direct)),exempt_uids=tuple(sorted(region_exempt)),
            blocked_layers=metals(self.editor.profile),interface_policy='reference_v2')
        regions[ident]=region
        newly_exempt=set(region_exempt)&set(exempt_uids or ())
        for child in adopted:
            child_reg=regions[child]
            child_extra=[
                u for u in newly_exempt
                if u not in child_reg.exempt_uids
                and (cb:=object_bounds(w,objects[u],self.editor.profile)) is not None
                and (contains(child_reg.bbox,cb) or overlaps(child_reg.bbox,cb))
            ]
            updates={'parent_id':ident}
            if child_extra:
                updates['exempt_uids']=tuple(sorted(set(child_reg.exempt_uids)|set(child_extra)))
            regions[child]=child_reg.model_copy(update=updates)
        if parent_id:
            parent=regions[parent_id]
            moved_out=set(direct)
            regions[parent_id]=parent.model_copy(update={'object_uids':tuple(u for u in parent.object_uids if u not in moved_out),'revision':parent.revision+1})
        workspace_exempt=tuple(sorted(set(w.local_data.exempt_uids)|set(region_exempt)))
        candidate=w.model_copy(update={'local_data':w.local_data.model_copy(update={'regions':regions,'exempt_uids':workspace_exempt})})
        report=boundary(candidate,ident)
        if report['unresolved']:raise LiteError('BOUNDARY_UNRESOLVED','缺少可靠的本地接口数据，操作区尚未创建。',issues=report['unresolved'])
        regions[ident]=region.model_copy(update={'pins':self._suggested_pins(region,report)})
        self._validate_pins(regions[ident])
        self._publish(regions=regions,exempt_uids=workspace_exempt)
        return ident

    def _suggested_pins(self,region,report):
        p=self.editor.profile;grid=p.grid;size=max(2*grid,int(round(.6*p.dbu_per_micron/(2*grid)))*2*grid)
        layer=metals(p)
        if report['nets'] and not layer:raise LiteError('NO_ROUTING_METAL')
        from collections import defaultdict
        from .pin_layout import available_position
        old=defaultdict(list)
        for pin in region.pins.values():old[pin.net].append(pin)
        wanted={row['net'] for row in report['nets']}
        result={pin.id:pin for pin in region.pins.values() if pin.net in wanted or '人工补充' in pin.evidence}
        rows=report['nets'];(x,y),(xx,yy)=region.bbox
        for index,row in enumerate(rows):
            existing=old.get(row['net'],[])
            if not existing:
                # Initial GUI placement only. The human can place each fixed
                # interface on an edge or inside, independent of layout strategy.
                cx=x;cy=y
                pin=InterfacePin(id='pin-'+uuid4().hex,name=row['net'],net=row['net'],lpp=(layer[0],'drawing'),layer_mode='any_metal',
                    bbox=((cx-size//2,cy-size//2),(cx+size//2,cy+size//2)))
                pin=available_position(region,pin,result.values(),p,
                    keepouts=self.editor.w.local_data.keepouts.values(),total=len(rows))
                existing=[pin]
            for pin in existing:
                pin=pin.model_copy(update={'evidence':tuple(row['evidence'])});result[pin.id]=pin
        for pin in region.pins.values():
            if '人工补充' in pin.evidence:result.setdefault(pin.id,pin)
        return result

    def copy_pin(self,ident,pin_id,*,x=None,y=None):
        region=self._region(ident);e=self.editor
        if region.id!=e.scope_id and region.parent_id!=e.scope_id:
            raise LiteError('REGION_SCOPE_VIOLATION','只能复制本层边界或直接子模块的本地 PIN。')
        e.work_sessions.assert_editable(ident)
        original=region.pins.get(pin_id)
        if original is None:raise LiteError('LOCAL_PIN_REQUIRED','只支持本地接口 PIN。')
        from .pin_layout import available_position
        from ..pin_placement import candidate,center
        copied=original.model_copy(update={'id':'pin-'+uuid4().hex,'access_group':original.access_group or original.id})
        if x is None and y is None:
            copied=available_position(region,copied,region.pins.values(),e.profile,
                keepouts=e.w.local_data.keepouts.values(),preferred=center(original),total=len(region.pins)+1)
        elif x is None or y is None:raise LiteError('INVALID_ARGUMENTS','x/y 必须同时提供。')
        else:copied=candidate(region,copied,x,y,e.profile.grid)
        updated=region.model_copy(update={'pins':{**region.pins,copied.id:copied}})
        self._validate_pins(updated)
        self._update(region,pins=updated.pins,interface_revision=region.interface_revision+1)
        return copied.id

    def recompute(self,ident):
        region=self._region(ident)
        candidate=self.editor.w.model_copy(update={'local_data':self.editor.w.local_data.model_copy(update={
            'regions':{**self.editor.w.local_data.regions,ident:region.model_copy(update={'interface_policy':'reference_v2'})}})})
        self._update(region,pins=self._suggested_pins(region,boundary(candidate,ident)),interface_policy='reference_v2')

    def associate_reference(self,reference_net,layout_net,*,region_id=None):
        w=self.editor.w
        refs={n for p in w.circuit.ports.values() for n in (p.members or {p.name:p.net}).values()} if w.circuit else set()
        nets={n for i in w.layout_connectivity.instances.values() for t in i.terminals.values() for n in (t.members or {t.name:t.net}).values()} if w.layout_connectivity else set()
        if reference_net not in refs or layout_net not in nets:raise LiteError('INVALID_REFERENCE_NET_ASSOCIATION')
        mapping={**w.local_data.reference_net_map,reference_net:layout_net};changes={'reference_net_map':mapping}
        if region_id:
            region=self._region(region_id)
            candidate=w.model_copy(update={'local_data':w.local_data.model_copy(update=changes)})
            updated=region.model_copy(update={'pins':self._suggested_pins(region,boundary(candidate,region_id)),'revision':region.revision+1})
            changes['regions']={**w.local_data.regions,region_id:updated}
        self._publish(**changes)

    def place_pin(self,ident,pin_id,x,y,layer):
        # Compatibility entry; human placement has one implementation.
        from ..human_edit import HumanEdit
        return HumanEdit(self.editor).adjust_pin(ident,pin_id,x,y,layer=layer)

    def _validate_pins(self,region):
        pins=list(region.pins.values())
        for i,pin in enumerate(pins):
            for other in pins[i+1:]:
                if overlaps_layers(pin,other,self.editor.profile) and overlaps(pin.bbox,other.bbox):raise LiteError('INTERFACE_PINS_OVERLAP',pin.name+' / '+other.name)
            for keep in self.editor.w.local_data.keepouts.values():
                if fully_blocked(pin,keep.layers,self.editor.profile) and overlaps(pin.bbox,keep.bbox):raise LiteError('PIN_IN_KEEPOUT',keep.id)

    def seal(self,ident):
        """Legacy call is now a read-only validation, with no extra undo entry."""
        region=self._region(ident);report=boundary(self.editor.w,ident)
        if report['unresolved']:raise LiteError('BOUNDARY_UNRESOLVED',issues=report['unresolved'])
        missing={row['net'] for row in report['nets']}-{p.net for p in region.pins.values()}
        if missing:raise LiteError('INTERFACE_INCOMPLETE',nets=sorted(missing))
        self._validate_pins(region)

    def unseal(self,ident):
        self._region(ident)
        raise LiteError('REGION_ALWAYS_ACTIVE','操作区始终有效；可直接调整本地 PIN。')

    def update_details(self,ident,name,note,blocked_layers):
        region=self._region(ident)
        if set(blocked_layers)-set(metals(self.editor.profile)):raise LiteError('UNKNOWN_ROUTING_METAL')
        self._update(region,name=name.strip(),note=note,blocked_layers=tuple(blocked_layers))

    def set_exempt(self,uids,exempt=True):
        w=self.editor.w
        if self.editor.work_sessions._actor is not None:
            raise LiteError('EXEMPT_OBJECT_READ_ONLY','Agent 不能更改全局豁免标记。')
        uids=tuple(dict.fromkeys(uids))
        if not uids:raise LiteError('SELECT_OBJECTS')
        objects=projected(w);owners=owner_map(w)
        for uid in uids:
            if uid not in objects:raise LiteError('UID_MISSING',uid)
            if uid in w.baseline.text_owners:raise LiteError('INVALID_EXEMPT_OBJECT','文本对象不能设为豁免。',uid=uid)
        regions=dict(w.local_data.regions)
        def ancestors_of(rid):
            chain={None};cur=regions[rid].parent_id
            while cur is not None and cur in regions:
                chain.add(cur);cur=regions[cur].parent_id
            return chain
        def scope_regions(uid):
            b=object_bounds(w,objects[uid],self.editor.profile)
            rows=[]
            for r in regions.values():
                if r.id==owners.get(uid) or (b and (contains(r.bbox,b) or overlaps(r.bbox,b))):
                    rows.append(r)
            return rows
        for uid in uids:
            for r in scope_regions(uid):
                self.editor.work_sessions.assert_editable(r.id)
                blocker=self.editor.work_sessions._blocker(r.id,w)
                if blocker:
                    raise LiteError('REGION_WORKING',f'{blocker.owner} 正在此操作层级工作；相关操作区豁免不可更改。',region_id=blocker.region_id,owner=blocker.owner)
        local_exempt=set(w.local_data.exempt_uids)
        def with_regions(cur_regions):
            return w.model_copy(update={'local_data':w.local_data.model_copy(update={'regions':cur_regions})})
        recompute_ids=set()
        bumped=set()
        def bump_revision(cur,rid):
            if rid in bumped:return cur.revision
            bumped.add(rid)
            return cur.revision+1
        if exempt:
            local_exempt.update(uids)
            for uid in uids:
                owner_id=owners.get(uid)
                effective_owner=owner_id
                if owner_id and owner_id in regions and uid in regions[owner_id].object_uids:
                    r=regions[owner_id]
                    regions[r.id]=r.model_copy(update={
                        'object_uids':tuple(u for u in r.object_uids if u!=uid),
                        'exempt_uids':tuple(sorted(set(r.exempt_uids)|{uid})),
                        'revision':bump_revision(r,r.id)})
                    recompute_ids.add(r.id)
                    effective_owner=r.parent_id
                    if r.parent_id and r.parent_id in regions:
                        p=regions[r.parent_id]
                        regions[p.id]=p.model_copy(update={'object_uids':tuple(dict.fromkeys(p.object_uids+(uid,))),'revision':bump_revision(p,p.id)})
                        recompute_ids.add(p.id)
                b=object_bounds(w,objects[uid],self.editor.profile)
                if b:
                    for rid,r in list(regions.items()):
                        if rid!=effective_owner and effective_owner in ancestors_of(rid) and (contains(r.bbox,b) or overlaps(r.bbox,b)):
                            if uid not in r.exempt_uids:
                                regions[rid]=r.model_copy(update={'exempt_uids':tuple(sorted(set(r.exempt_uids)|{uid}))})
            while recompute_ids:
                rid=max(recompute_ids,key=lambda x:len(ancestors_of(x)))
                recompute_ids.remove(rid)
                cur=regions[rid]
                new_pins=self._suggested_pins(cur,boundary(with_regions(regions),rid))
                if new_pins!=cur.pins:
                    regions[rid]=cur.model_copy(update={'pins':new_pins,'revision':bump_revision(cur,rid)})
                    if cur.parent_id and cur.parent_id in regions and regions[cur.parent_id].interface_policy=='reference_v2':
                        recompute_ids.add(cur.parent_id)
        else:
            owner_checks=set()
            for uid in uids:
                b=object_bounds(w,objects[uid],self.editor.profile)
                owner_id=owners.get(uid)
                straddling=[r for r in regions.values() if uid in r.exempt_uids and b and overlaps(r.bbox,b) and not contains(r.bbox,b)]
                if straddling:
                    raise LiteError('EXEMPT_REQUIRED_BY_REGION','豁免对象跨界操作区，不能取消豁免。',uid=uid,region=straddling[0].id)
                siblings=[r for r in regions.values() if r.parent_id==owner_id and r.id!=owner_id and b and (contains(r.bbox,b) or overlaps(r.bbox,b))]
                if len(siblings)>1:
                    raise LiteError('EXEMPT_REQUIRED_BY_REGION','豁免对象与多个同级操作区重叠，不能取消豁免。',uid=uid)
                containing=[r for r in regions.values() if uid in r.exempt_uids and owner_id in ancestors_of(r.id) and b and contains(r.bbox,b)]
                local_exempt.discard(uid)
                for rid,r in list(regions.items()):
                    if uid in r.exempt_uids:
                        regions[rid]=r.model_copy(update={'exempt_uids':tuple(u for u in r.exempt_uids if u!=uid)})
                if containing:
                    target=max(containing,key=lambda row:len(ancestors_of(row.id)))
                    cur=regions[target.id]
                    regions[cur.id]=cur.model_copy(update={
                        'object_uids':tuple(sorted(set(cur.object_uids)|{uid})),
                        'revision':bump_revision(cur,cur.id)})
                    if owner_id and owner_id in regions and uid in regions[owner_id].object_uids:
                        p=regions[owner_id]
                        regions[p.id]=p.model_copy(update={'object_uids':tuple(u for u in p.object_uids if u!=uid),'revision':bump_revision(p,p.id)})
                    chain_id=target.id
                    while chain_id is not None and chain_id!=owner_id and chain_id in regions:
                        recompute_ids.add(chain_id)
                        chain_id=regions[chain_id].parent_id
                    if owner_id and owner_id in regions:
                        owner_checks.add(owner_id)
            pins_changed=set()
            while recompute_ids:
                rid=max(recompute_ids,key=lambda x:len(ancestors_of(x)))
                recompute_ids.remove(rid)
                cur=regions[rid]
                new_pins=self._suggested_pins(cur,boundary(with_regions(regions),rid))
                if new_pins!=cur.pins:
                    regions[rid]=cur.model_copy(update={'pins':new_pins,'revision':bump_revision(cur,rid)})
                    pins_changed.add(rid)
            while owner_checks:
                oid=max(owner_checks,key=lambda x:len(ancestors_of(x)))
                owner_checks.remove(oid)
                cur=regions[oid]
                if cur.interface_policy=='reference_v2' or any(regions[rid].parent_id==oid for rid in pins_changed):
                    new_pins=self._suggested_pins(cur,boundary(with_regions(regions),oid))
                    if new_pins!=cur.pins:
                        regions[oid]=cur.model_copy(update={'pins':new_pins,'revision':bump_revision(cur,oid)})
                        pins_changed.add(oid)
                        if cur.parent_id and cur.parent_id in regions:
                            owner_checks.add(cur.parent_id)
        self._publish(regions=regions,exempt_uids=tuple(sorted(local_exempt)))

    def dissolve(self,ident):
        region=self._region(ident)
        self.editor.work_sessions.assert_editable(ident,action='dissolve')
        is_agent=self.editor.work_sessions._actor is not None
        if is_agent:
            self.editor.check_revision(None)
            if region.parent_id!=self.editor.scope_id:raise LiteError('REGION_SCOPE_VIOLATION','请返回上层后选择要解散的操作区。')
        w=self.editor.w;objs=projected(w)
        returned=tuple(u for u in region.object_uids if u in objs and u not in w.baseline.text_owners)
        local=w.local_data;regions=dict(local.regions);regions.pop(ident)
        for child in children(w,ident):
            regions[child.id]=child.model_copy(update={'parent_id':region.parent_id})
        if region.parent_id:
            p=regions[region.parent_id]
            merged=tuple(dict.fromkeys(p.object_uids+returned))
            regions[p.id]=p.model_copy(update={'object_uids':merged,'revision':p.revision+1})
        alive=set(objs)
        exempt_uids=tuple(u for u in local.exempt_uids if u in alive)
        regions={rid:r.model_copy(update={
            'exempt_uids':tuple(u for u in r.exempt_uids if u in alive),
            **({'object_uids':tuple(u for u in r.object_uids if u in alive)} if not is_agent else {}),
        }) for rid,r in regions.items()}
        markups={k:m.model_copy(update={'scope_id':region.parent_id}) if m.scope_id==ident else m for k,m in local.markups.items()}
        keepouts={k:m.model_copy(update={'scope_id':region.parent_id}) if m.scope_id==ident else m for k,m in local.keepouts.items()}
        candidate=w.model_copy(update={'local_data':local.model_copy(update={'regions':regions,'exempt_uids':exempt_uids,'markups':markups,'keepouts':keepouts})})
        from .models import validate_hierarchy
        validate_hierarchy(candidate.local_data.regions)
        if is_agent:
            self._publish(regions=regions,exempt_uids=exempt_uids,markups=markups,keepouts=keepouts)
        else:
            old_scope=self.editor.scope_id
            if self.editor.scope_id==ident:self.editor.scope_id=region.parent_id
            try:
                self.editor.publish(candidate,allow_recovery_state=True)
            except Exception:
                self.editor.scope_id=old_scope
                raise

    def add_markup(self,bounds,text='',scope_id=None):
        ident='note-'+uuid4().hex
        self._publish(markups={**self.editor.w.local_data.markups,ident:MarkupBox(id=ident,bbox=self.snap_box(bounds),text=text,scope_id=scope_id)})
        return ident

    def add_keepout(self,bounds,layers=None,note=''):
        layers=metals(self.editor.profile) if layers is None else layers
        if set(layers)-set(metals(self.editor.profile)):raise LiteError('KEEPOUT_LAYERS_REQUIRED','请选择允许布线的金属层。')
        ident='keepout-'+uuid4().hex;item=RoutingKeepout(id=ident,bbox=self.snap_box(bounds),layers=tuple(layers),note=note)
        for r in self.editor.w.local_data.regions.values():
            for p in r.pins.values():
                if fully_blocked(p,layers,self.editor.profile) and overlaps(p.bbox,item.bbox):raise LiteError('KEEPOUT_COVERS_FIXED_PIN',p.id)
        self._publish(keepouts={**self.editor.w.local_data.keepouts,ident:item});return ident

    def remove_box(self,ident):
        if ident not in self.editor.w.local_data.markups and ident not in self.editor.w.local_data.keepouts:raise LiteError('LOCAL_BOX_MISSING')
        from ..human_edit import HumanEdit
        HumanEdit(self.editor).delete([ident])

    def update_box(self,ident,text,layers=()):
        local=self.editor.w.local_data
        if ident in local.markups:
            self._publish(markups={**local.markups,ident:local.markups[ident].model_copy(update={'text':text})})
        elif ident in local.keepouts:
            if set(layers)-set(metals(self.editor.profile)):raise LiteError('KEEPOUT_LAYERS_REQUIRED')
            keep=local.keepouts[ident]
            for r in local.regions.values():
                for p in r.pins.values():
                    if fully_blocked(p,layers,self.editor.profile) and overlaps(p.bbox,keep.bbox):raise LiteError('KEEPOUT_COVERS_FIXED_PIN',p.id)
            self._publish(keepouts={**local.keepouts,ident:keep.model_copy(update={'note':text,'layers':tuple(layers)})})
        else:raise LiteError('LOCAL_BOX_MISSING')

    def native_policy(self,uid,layers):
        w=self.editor.w
        if not w.layout_connectivity or uid not in w.layout_connectivity.instances or not w.layout_connectivity.instances[uid].black_box:
            raise LiteError('EXPECTED_NATIVE_MODULE','请选择 Virtuoso 原生黑盒模块。')
        if set(layers)-set(metals(self.editor.profile)):raise LiteError('UNKNOWN_ROUTING_METAL')
        self._publish(native_blocked_layers={**w.local_data.native_blocked_layers,uid:tuple(layers)})
