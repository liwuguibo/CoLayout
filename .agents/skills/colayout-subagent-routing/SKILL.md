---
name: colayout-subagent-routing
description: Dispatch, supervise, and verify CoLayout client-only layout routing subagents (especially lightweight models such as Hydrogen/flash_lite) without premature lock release, CLI flag errors, unawaited async batches, or unintended edits to other nets. Use whenever delegating or executing region routing/editing tasks via CoLayout-layout-agent.
---

# CoLayout 子代理布线调度与防坑规范

用于主控会话调度独立客户端目录（`<project>-layout-agent`）中的版图子代理，或供版图子代理自身对照执行。版图子代理依然严格只访问客户端目录与公开本地 HTTP API，绝不读取源码仓库、`.env`、SSH 或 Virtuoso Bridge。

## 1. 轻量级子代理（如 Hydrogen / `flash_lite`）调度门禁

1. **禁止发送中间回执（防 `send_message` 后回合挂起）**
   - 现象：轻量模型在收到指令或触发上下文压缩（Compaction）恢复后，若先调用 `send_message` 回复“已接入/已恢复/正在准备”，往往会立即结束当前回合进入 `state: "idle"`，导致未执行编辑却一直占用操作区锁（`active_regions: 1`）。
   - 规则：在任务提示词中明确要求**“全程连续调用工具直至完成检查并 `release`，严禁发送任何中间或恢复回执 `send_message`”**。主控每次被子代理消息唤醒后，先用 `manage_subagents(Action="list")` 核实其 `state`。

2. **大体积 `inspect` 输出必须重定向落盘（防上下文溢出触发压缩丢指令）**
   - 现象：直接将 `api.py inspect layout` 或 `inspect rules`（常达数百 KB 至数 MB JSON）打印到标准输出会迅速撑爆轻量模型上下文并触发自动压缩（Compaction），导致模型丢失前序约束或重复探索命令语法。
   - 规则：所有大查询统一重定向到客户端 `outputs/` 目录（如 `api.py ... inspect layout > .../layout_full.json`），再用简短 Python 脚本按需过滤提取关键坐标与参数（标准输出控制在数十行以内）。

3. **防“零操作提前释放锁 / 虚报完成”硬性验收门禁**
   - 现象：子代理遇到参数格式报错（如 `unrecognized argument`、`EXPECTED_REVISION_REQUIRED`）后，可能未提交任何有效几何就直接执行 `release --outcome handoff` 并报告已完成。
   - 规则：主控收到交接消息后，**不得仅凭子代理文字汇报采信**，必须运行客户端只读核验：
     - `api.py --client setup-probe workspace status`：确认 `revision` 已较任务前递增、`pending_operations > 0`、且 `active_regions == 0`（锁确实已释放）；
     - 核查最新全区 `check_region` 结果与 `capture` 截图：确认所有目标网络 `logical_component_count == 1`、`partial == []`、`shorted == false`，全区 `shorts == []`，且新建图元无新增本地 DRC 错误（注：Virtuoso 共源极扩散区拼接 `abutment` 器件在裁除重复接触孔后会残留一个纯 `OD` 层裸 PIN，CoLayout 本地检查不提取跨器件 `OD` 内部导通，该纯 `OD` PIN 出现在 `unattached` 中属正常现象，可对照参考级确认）。
     - 任一条件不满足时，立即驳回并指令子代理重新 `claim` 修复。

## 2. 客户端 `api.py` 高频 CLI 参数陷阱

1. **查询单个工具 Schema 与接入/释放操作区**
   - 错误：`api.py --client <id> tools edit_region`、`api.py claim <region_id>`（缺 `--name`）、`api.py release <region_id>`（多传位置参数）或 `api.py handoff`
   - 正确：`api.py --client <id> tools --tool edit_region`；接入用 `api.py --client <id> claim --name "<label>" <region_id>`；释放用 `api.py --client <id> release --outcome handoff --note "<说明>"`（**不带**位置参数 `<region_id>`）

2. **读取指定网络（如参考网络 `S_CLK1`）的已有几何与过孔（两步法）**
   - 错误：`api.py inspect layout --net S_CLK1` 或 `--include-members`（报 `INVALID_ARGUMENTS: net/target/include_members 仅用于 net 查询`）
   - 正确两步法：
     1. 先查网络成员与引脚坐标：`api.py --client <id> inspect net --net <NET> --members`（参数名是 `--members`）；
     2. 从返回结果提取归属对象 UID，再查精确几何参数：`api.py --client <id> inspect layout --uids <UID1> <UID2> ...`（或使用 `--bounds X1 Y1 X2 Y2` 查局部区域内全部图形与障碍）。

3. **截图范围越界（`CAPTURE_OUTSIDE_REGION`）**
   - 错误：对操作区外框坐标做整数取整外扩后传给 `capture --bounds`（哪怕超出 `0.005 µm` 也会报 `CAPTURE_OUTSIDE_REGION`）。
   - 正确：截取整个已接入操作区时**直接省略 `--bounds`**；截取局部窗口时，`--bounds` 四元组必须严格包含在操作区 `bbox` 内部。

## 3. `edit_region` / `route_region` / `check_region` 事务与异步陷阱

1. **模拟定制结构与限定网络任务严禁盲调 `route_region`**
   - 当用户要求“参照已有网络样式连接”（如多指模拟汇流排、对称差分对）或声明“其他任何网络都不要动”时，**严禁调用通用自动布线 `route_region`**，必须通过脚本计算精确坐标并调用 `edit_region`（`create_via`、`create_pathseg90`、`create_polygon`、`create_rect`），且为每个新建图形显式填写目标网络的 `net_intent`。
   - 此外，若工艺金属栈包含未配置完整标准过孔链的顶层金属，不带层栈限制的 `route_region` 会直接失败并报 `ROUTING_LAYER_DISCONNECTED`。

2. **`edit_region` 请求体字段、单位制（µm）、64 项上限与异步 `job_id` 等待**
   - **严防动作名与单位混淆**：`inspect layout` 返回的 `shape_dbu` 使用整数 DBU，但 **`edit_region` 所有动作参数均以微米（`µm`）为单位**（过孔行列数 `cutRows`/`cutColumns` 为整数），且动作名必须为 `create_via`、`create_pathseg90`、`create_polygon`、`create_rect`（放在 `"params": {...}` 内），**绝不能生造 `"action": "add"` 或直接回填整数 DBU 坐标**，更不能把 `edit_region` 的操作列表传给 `call route_region`（会报 `Extra inputs are not permitted`）。
   - **严防器件微偏移导致引脚中心脱网（`OFF_GRID`）**：部分 Virtuoso 器件实例放置原点可能带 `1–2 nm` 偏移（例如引脚 M1 范围 `[5.602, 5.692] µm`、中心 `5.647 µm` 不在 `0.005 µm` 制造网格上），以及复合 `['M1', 'OD']` 引脚总包围盒中心偏离实际 `M1` 条中心。计算过孔/走线坐标时，必须取实际 `M1` 图形范围并对齐到制造网格（如 `5.645 µm`）且保证过孔包封在引脚内。
   - 必填整数 `expected_revision`（取自最新 `workspace status` 或上一批返回结果），操作列表字段名为 `"operations"`（**不是** `"commands"`），单次最多 **64 项**；大网络须拆分为多批依次提交。
   - **关键陷阱**：当单批 `operations` 为 **8–64 项**时，`call edit_region` 转入后台异步校验，立即返回 `state: "queued" | "running"` 与 `job_id`，此时 **`edit_applied` 为 `false`、`revision` 尚未递增**！
   - 必须紧接执行：`api.py --client <id> wait edit_region <job_id> --seconds 60`，直至确认 `state == "completed"` 且 `edit_applied == true`，并提取新 `revision` 后再发下一批或运行检查。若遇超时，使用同一客户端执行 `api.py retry` 核对，严禁换新请求重画导致图元重叠。

3. **`check_region` 异步等待与局部任务释放模式**
   - 启动检查请求体为 `{"action": "start", "expected_revision": <rev>}`，返回 `job_id` 后必须执行 `api.py --client <id> wait check_region <job_id> --seconds 60` 获取完整报告。
   - 当用户仅指定连通操作区内**部分网络**（其余网络按要求保持未连）时，全区 `connectivity.complete` 为 `false` 属预期现象，`release --outcome done` 会被拒绝；应在核实目标网络连通且无短路、无新增 DRC 错误后，执行 `api.py --client <id> release --outcome handoff --note "<完成说明>"` 释放锁。

## 4. 源版图重导入、Virtuoso 协同合并与操作区划界防坑

1. **Virtuoso 复制/切线后的二次导入（防 `DUPLICATE_UID`）**：首次导入打标后，若用户在 Virtuoso 中复制或切分过孔、导线或 `oaRoute`，原生属性 `colayoutObjectId` / `colayoutRouteId` 会被复制；协同 `pull` 对缺身份新/复制图形自动执行 `ltPrepare` 补齐身份，避免人工破坏原 UID。
2. **解耦协同合并（`workspace pull` / `sync` / `create_region` / `dissolve_region` / `release --sync-to-virtuoso`）与整工作区替换（`workspace load`）的区别**：
   - `api.py --client <id> workspace pull`：在保留本地未提交 `operations` 与运行中兄弟操作区租约的前提下，合并人类在 Virtuoso 操作区外保存的修改；无需等待全部操作区空闲。
   - `api.py --client <id> workspace sync [--region-id <id>]` 或 `release --outcome done --sync-to-virtuoso`：将全部非占用操作区或指定已完成 `region_id` 推送到 Virtuoso 最新区外版图并重绘，其余忙碌区域草稿保留。
   - `api.py workspace create_region --bounds X1 Y1 X2 Y2 [--name ...]` / `dissolve_region --region-id <id>` / `sync_regions`：通过 APP API 管理操作区并向 Virtuoso 写入/更新非制造警示边界（`[CoLayout AI Region: ...] DO NOT EDIT INSIDE`）。
   - 遇到 `VIRTUOSO_UNSAVED_CHANGES` 或 `VIRTUOSO_EDIT_IN_REGION`（人类编辑落入操作区）时，直接向用户汇报返回的越界元素名称、图层和微米坐标，让人类在 Virtuoso 删除/移出并按 `F2` 保存后重试；绝不能绕过 APP 访问 Virtuoso。
   - `api.py workspace load --path <file>` 仅用于整工作区 JSON 存档热替换，仍要求所有操作区空闲（`can_load == true`）。
3. **操作区框边跨导线（`REGION_CUTS_OBJECTS`）**：操作区外框不能穿过已有导线包围盒；应扩大外框完整包入长导线（配合禁布区 `Keepout` / 定位框 `Markup` 限定修改范围），或先在边界处断开导线并通过边界接口 PIN 交接。
