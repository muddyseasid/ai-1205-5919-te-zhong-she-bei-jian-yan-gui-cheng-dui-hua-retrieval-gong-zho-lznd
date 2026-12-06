# 数据字典（DATA-DICTIONARY）

## 1. 核心领域对象字段定义

### 1.1 `StandardEpochRecord`（规程版本节点）

| 字段名 | 类型 | 约束/区间 | 说明 |
|---|---|---|---|
| `standard_id` | `str` | 非空唯一主键 | 规程编号，如 `TSG-11-2020`、`TSG-21-2016`、`NBT-47013.2-2023` |
| `family` | `str` | 非空 | 规程族标识，如 `TSG-21`、`TSG-11` |
| `status` | `str` | `ACTIVE`/`SUPERSEDED`/`REVOKED`/`DRAFT` | 规程当前生命周期状态 |
| `effective_from` | `str` | `YYYY-MM-DD` | 生效起始日期（闭区间左端点 `[effective_from`） |
| `effective_until` | `str \| None` | `YYYY-MM-DD` 或 `null` | 失效终止日期（开区间右端点 `effective_until)`，`null` 表示现行长期有效 |
| `supersedes_id` | `str \| None` | 可为空 | 本版本直接替代的前序规程编号 |

### 1.2 `ClauseRecord`（承压设备检验条文）

| 字段名 | 类型 | 单位/枚举 | 说明 |
|---|---|---|---|
| `clause_id` | `str` | 非空唯一 | 条文编号，如 `TSG11-9.2.1` |
| `standard_id` | `str` | 外键 | 所属规程编号 |
| `equipment_types` | `tuple[str, ...]` | `boiler`/`steam_drum`/`pressure_vessel`/`safety_valve`/`weld_seam` | 适用承压设备类型 |
| `allowed_trades` | `tuple[str, ...]` | `BOILER_PERIODIC`/`VESSEL_COMPREHENSIVE`/`NDT_RT_UT`/`SAFETY_VALVE_BENCH` | 允许访问该条文的持证工种集合 |
| `security_tier` | `str` | `PUBLIC_REGULATION` / `INTERNAL_TECH` / `RESTRICTED_NDT` | 条文密级与权限层级 |
| `pressure_min_mpa` | `float` | MPa | 适用承压下限（单位统一换算为 `MPa`） |
| `pressure_max_mpa` | `float` | MPa | 适用承压上限（单位统一换算为 `MPa`） |

### 1.3 `InspectorCredential`（检验员持证信息）

| 字段名 | 类型 | 说明 |
|---|---|---|
| `inspector_id` | `str` | 检验员工号，如 `INSP-3108` |
| `certified_trades` | `tuple[str, ...]` | 当前持有的有效特种设备检验工种代号 |
| `credential_status` | `str` | `ACTIVE` / `SUSPENDED` / `EXPIRED` |
| `valid_until` | `str` | 证照有效截止日期（`YYYY-MM-DD`） |
| `max_security_tier` | `str` | 允许查阅的最高条文权限层级 |

### 1.4 M8 批次发布领域对象（`regulation_release/contracts.py`）

| 对象 | 关键字段 | 说明 |
|---|---|---|
| `ReleaseClause` | `clause_id`、`text`、`standard_id`、`family`、`action`、`clause_revision`、`source_standard_id`、`replaces_clause_id`、`carried`、`release_id` | 批次变更条文/快照条文统一模型；`action` 归一为 `ADDED`/`AMENDED`/`CARRIED_OVER`/`REVOKED`（支持 `NEW`/`REVISED`/`RETAINED`/`ABOLISHED` 等别名）；`citable` 当且仅当 `text.strip()` 非空；可经 `to_clause_record()` 转为 M4 `ClauseRecord` |
| `InspectionClauseGroup` | `group_id`、`inspection_item`、`standard_family`、`required_clause_ids`、`description` | “同一项检查要一起看”的必看条文束，如 `NH3-CHK-PT = [NH3-8.3.1, NH3-8.3.2, NH3-9.1.2]` |
| `ReleaseBatchRequest` | `release_id`、`family`、`new_standard_id`、`base_standard_id`、`effective_from`、`changes`、`group_ids`、`groups`、`batch_no`、`expected_generation` | 一个批次稿件的发布请求，支持 `from_dict` 从 HTTP/JSON/夹具构造 |
| `ReleaseRejection` / `ReleaseValidationReport` | `code`、`message`、`details`；`valid`、`rejections`、`group_checks`、`change_counts`、`preserved_clause_ids`、`revoked_clause_ids`、`candidate_generation`、`config_hash` | 闸门干跑结论；`GroupCheckResult` 记录每组 `present/missing` 条文 |
| `ReleaseSnapshot` | `release_id`、`generation`（BASELINE=0，成功发布单调 +1）、`config_hash`、`published_at`、`family`、`standard_id`、`effective_from`、`clauses`（全量不可变语料）、`revoked_clauses`、`change_counts`、`parent_generation` | 一次成功发布后的不可变世代快照；检索视图与审计均绑定它 |
| `ReleaseSwitchInfo` | `generation`、`keyword_index_generation`、`semantic_index_generation`、`generations_equal`、`restart_required=False`、`callback_errors` | 双索引同代切换证据 |
| `ReleasePublishResult` | `accepted`、`status`（`PUBLISHED`/`REJECTED`）、`generation`、`config_hash`、`report`、`snapshot`、`switch` | 发布尝试结果；拒绝时 `snapshot/switch` 为 `None` 且活跃世代不变 |
| `ReleaseSearchResponse` / `ReleaseSearchHit` | `generation`、`config_hash`、`release_id`、`consistent_generation`、`hits[].clause`、`keyword_bm25`、`semantic_cosine`、`score`、`matched_terms` | 版本绑定检索响应；所有命中同代同哈希 |

液氨储罐内置夹具 `sample_data/liquid_ammonia_tank_release.json` 顶层为 `standards`（`TSG-NH3-2019` 现行 / `TSG-NH3-2026` 局部修订）、`groups`（3 个检查项组）、`base_clauses`（9 条旧版原文）与 `batches`（`B1_PRESSURE_TIGHTNESS`、`B2_SAFETY_EMERGENCY`、`INVALID_EMPTY`、`INVALID_WHITESPACE_ONLY`、`INVALID_GROUP_INCOMPLETE`）。

## 2. SQLite WAL 表结构

- `standard_epochs`：持久化当前各规程版本状态与半开生效区间。
- `epoch_meta`：全局单行版本控制表（`id = 1`），保存单调递增的 `revision`、`config_hash` 与 `circuit_open` 标志，写入均使用 `BEGIN IMMEDIATE` + `WHERE id = 1 AND revision = ?` 乐观锁。
- `epoch_history_snapshots`：按 `revision` 保存完整规程快照 JSON，支撑确定性回滚。
- `inspection_dossiers`：保存每次多轮检验问答的输入、改写、ACL 阻断数、世代哈希与逐句核对单明细。
- `dossier_epoch_sync_events`：记录 M6 向 M7 广播 `config_hash` 的完整变更审计日志（M8 发布联动以 `action='RELEASE_BATCH_PUBLISHED'` 写入同一表）。

## 3. M8 发布台账文件（标准库 JSON/JSONL，可选持久化）

- `<journal>.jsonl`：追加式发布事件流，每行一个 JSON 事件（`INITIALIZED` / `RELEASE_REJECTED` / `RELEASE_PUBLISHED`，含世代、拒绝码、切换双索引世代与变更计数），写入即 flush。
- `<ledger>.json`：由 `RegulationReleaseService.export_ledger()` 经临时文件 + `os.replace` 原子导出，包含当前活跃世代、检查项组、全部 `ReleaseVersionSummary`、切换事件、被拒尝试与 journal 事件。
- M8 核心世代状态默认保存在进程内不可变快照/视图中；长驻服务经 HTTP 监听器把每次发布推进 M4/M3/M7（M7 事件落入 SQLite WAL），CLI 演示默认使用临时目录，不产生仓库内运行时文件。
