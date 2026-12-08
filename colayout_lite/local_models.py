"""Workspace-only user content. References geometry by UID; owns no layout copy."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator
from .regions.models import OperationRegion,MarkupBox,RoutingKeepout,NativeRoutingWindow,validate_hierarchy,enclosing_scope


class LocalRecord(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True)


class LocalGroup(LocalRecord):
    id: str
    name: str = Field(min_length=1)
    object_uids: tuple[str,...] = Field(min_length=1)


class LocalPin(LocalRecord):
    id: str
    name: str = Field(min_length=1)
    net: str = Field(min_length=1)
    lpp: tuple[str,str]
    bbox: tuple[tuple[StrictInt,StrictInt],tuple[StrictInt,StrictInt]]
    group_id: str | None = None
    object_uids: tuple[str,...] = ()

    @model_validator(mode='after')
    def valid_box(self):
        if any(a>=b for a,b in zip(*self.bbox)) or any(abs(v)>2**31-1 for p in self.bbox for v in p):
            raise ValueError('Invalid local PIN bounds')
        return self


class LocalAnnotation(LocalRecord):
    id: str
    kind: Literal['note','requirement'] = 'note'
    text: str
    object_uids: tuple[str,...] = ()
    group_id: str | None = None


class RoutingRecord(LocalRecord):
    """Historical provenance, not a live ownership/reference that blocks deletion."""
    id: str
    region_id: str
    source_revision: int
    candidate_id: str
    algorithms: tuple[dict, ...]
    object_uids: tuple[str, ...]
    metrics: dict


class AnalogRoutingIntent(LocalRecord):
    """Optional region-scoped analog constraints for CleanRoute (currents, mirrors, matching)."""
    supply_nets: tuple[str, ...] = ()
    output_nets: tuple[str, ...] = ()
    input_pair_source_nets: tuple[str, ...] = ()
    matched_pairs: tuple[tuple[str, str], ...] = ()
    self_mirrored_nets: tuple[str, ...] = ()
    symmetry_axis_dbu: StrictInt | None = None
    device_currents_ua: dict[str, float] = Field(default_factory=dict)
    heavy_branch_ratio: float = Field(default=0.25, gt=0.0, le=1.0)
    entry_pins: dict[str, str] = Field(default_factory=dict)


class LocalData(LocalRecord):
    schema_version: Literal['colayout-local-data-1'] = 'colayout-local-data-1'
    groups: dict[str,LocalGroup] = Field(default_factory=dict)
    pins: dict[str,LocalPin] = Field(default_factory=dict)
    annotations: dict[str,LocalAnnotation] = Field(default_factory=dict)
    instructions: str | None = None
    regions:dict[str,OperationRegion]=Field(default_factory=dict)
    markups:dict[str,MarkupBox]=Field(default_factory=dict)
    keepouts:dict[str,RoutingKeepout]=Field(default_factory=dict)
    native_blocked_layers:dict[str,tuple[str,...]]=Field(default_factory=dict)
    native_routing_windows:dict[str,NativeRoutingWindow]=Field(default_factory=dict)
    exempt_uids:tuple[str,...]=()  # Workspace-level physical geometry exemption marks.
    # Explicit human associations for otherwise ambiguous reference top nets.
    reference_net_map:dict[str,str]=Field(default_factory=dict)
    routing_records:dict[str,RoutingRecord]=Field(default_factory=dict)
    analog_routing_intents:dict[str,AnalogRoutingIntent]=Field(default_factory=dict,exclude_if=lambda v:not v)

    @model_validator(mode='after')
    def identities(self):
        for records in (self.groups,self.pins,self.annotations,self.routing_records,self.native_routing_windows):
            if any(key!=record.id for key,record in records.items()):
                raise ValueError('Local object ID mismatch')
        if any(rid not in self.regions for rid in self.analog_routing_intents):
            raise ValueError('Analog routing intent references missing region')
        if len({p.name for p in self.pins.values()})!=len(self.pins):
            raise ValueError('Local PIN names must be unique')
        if len(self.exempt_uids)!=len(set(self.exempt_uids)):
            raise ValueError('Duplicate workspace exempt UID')
        for item in (*self.pins.values(),*self.annotations.values()):
            if item.group_id and item.group_id not in self.groups:
                raise ValueError('Local group reference is missing')
        validate_hierarchy(self.regions)
        # Repair older documents that placed all boxes at root. Geometry and
        # stable IDs remain unchanged; grouping does not limit keepout coverage.
        for field in ('markups','keepouts'):
            records=getattr(self,field)
            object.__setattr__(self,field,{key:row.model_copy(update={'scope_id':enclosing_scope(self.regions,row.bbox)}) for key,row in records.items()})
        for records in (self.markups,self.keepouts):
            if any(key!=row.id for key,row in records.items()):raise ValueError('Local box ID mismatch')
        if any(m.scope_id and m.scope_id not in self.regions for m in (*self.markups.values(),*self.keepouts.values())):
            raise ValueError('Markup scope is missing')
        return self


def require_references(local,known_uids):
    from .model import LiteError
    missing={uid for item in (*local.groups.values(),*local.pins.values(),*local.annotations.values(),*local.regions.values())
             for uid in item.object_uids if uid not in known_uids}
    missing.update(uid for uid in local.exempt_uids if uid not in known_uids)
    missing.update(uid for region in local.regions.values() for uid in region.exempt_uids if uid not in known_uids)
    missing.update(set(local.native_blocked_layers)-set(known_uids))
    missing.update(row.owner_uid for row in local.native_routing_windows.values() if row.owner_uid not in known_uids)
    if missing:raise LiteError('LOCAL_REFERENCES_MISSING','本地内容引用的版图对象已不存在；内容未丢弃。',uids=sorted(missing))
