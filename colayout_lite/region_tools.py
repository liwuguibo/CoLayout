"""Read-only GUI adapters that bind existing DRC jobs to a local region ID."""
from .editor import projected
from .model import LiteError


def target_region(window):
    e=window.editor
    if not e:return None
    ids=window.human.ids() if hasattr(window,'human') else []
    if ids:return ids[0] if len(ids)==1 and ids[0] in e.w.local_data.regions else None
    return e.scope_id if e.scope_id in e.w.local_data.regions else None


def dissolve_target_region(window):
    e=window.editor
    if not e:return None
    ids=window.human.ids() if hasattr(window,'human') else []
    if ids:
        uid=ids[0] if len(ids)==1 else None
        if uid and uid in e.w.local_data.regions:return uid
    studio=getattr(window,'studio',None)
    if studio and getattr(studio,'inspector',None):
        uid=studio.inspector._uid()
        if uid and uid in e.w.local_data.regions:return uid
    return e.scope_id if e.scope_id in e.w.local_data.regions else None


def can_human_dissolve(window,region_id=None):
    e=getattr(window,'editor',None)
    if not e:return False
    rid=region_id or dissolve_target_region(window)
    return bool(rid in e.w.local_data.regions
                and not getattr(window,'communication_active',False)
                and not e.work_sessions.readonly_reason(rid,action='dissolve'))


def human_dissolve_region(window,region_id=None):
    from .regions.actions import RegionActions
    rid=region_id or dissolve_target_region(window)
    if rid is None:raise LiteError('REGION_REQUIRED','请选择或进入一个操作区。')
    e=window.editor
    if not e or rid not in e.w.local_data.regions:raise LiteError('REGION_MISSING',rid)
    if getattr(window,'drc',None) and getattr(window.drc,'bound_region_id',None)==rid:
        window.drc.detach_region(rid)
    RegionActions(e).dissolve(rid)
    if hasattr(window,'human'):window.human.escape()
    if hasattr(window,'selection_ui'):window.selection_ui.set_ids([])
    window.refresh_workspace_overlay();window.save_local();window.selected()


def selected_physical_uids(window):
    e=getattr(window,'editor',None)
    if not e:return []
    ids=list(window.human.ids()) if hasattr(window,'human') else []
    if not ids and hasattr(window,'selection_ui'):
        ids=sorted(window.selection_ui.ids())
    if not ids and hasattr(window,'studio') and getattr(window.studio,'inspector',None):
        uid=window.studio.inspector._uid()
        if uid:ids=[uid]
    objects=projected(e.w)
    return [u for u in dict.fromkeys(ids) if u in objects and u not in e.w.baseline.text_owners]


def human_set_exempt(window,add=True):
    from .regions.actions import RegionActions
    e=window.editor
    if not e:raise LiteError('EDITOR_MISSING')
    ids=selected_physical_uids(window)
    if not ids:raise LiteError('SELECT_OBJECTS')
    RegionActions(e).set_exempt(ids,exempt=add)
    window.refresh_workspace_overlay();window.save_local();window.selected()


def check_region(window,engine=None,region_id=None):
    if window.busy:return
    region_id=region_id or target_region(window)
    if not window.editor or region_id not in window.editor.w.local_data.regions:
        raise LiteError('DRC_REGION_REQUIRED','请选中或进入一个本地操作区；此入口不按原生模块或普通图形取范围。')
    if engine=='calibre' and not getattr(window,'remote_enabled',True):raise LiteError('OFFLINE_TRIAL','离线试用窗口不能执行服务器检查。')
    from .tool_panels import show_tool
    window.drc.bind_region(region_id);show_tool(window,window.drc_dock)
    if engine:window.drc.start(engine)
