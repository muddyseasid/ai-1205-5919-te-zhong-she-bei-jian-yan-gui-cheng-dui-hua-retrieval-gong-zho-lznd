> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 特种设备检验规程对话检索与工种权限失效（boiler_inspect_rag）

面向特检院承压设备检验员的多轮对话检索（RAG）与规程权限/版本失效引擎，基于 **Python 3.11 纯标准库**构建（零第三方依赖），围绕多轮指代还原、持证工种前置 ACL 门禁、TSG/NB/T 规程替代有向无环图（DAG）、混合稀疏-稠密检索与 OOD 拒识、逐句检验核对单 Span 核验、SQLite WAL 乐观锁世代同步以及**规程局部修订批次发布闸门（M8：检查项同组条文完整性、可引用原文校验、沿用条文防误删、关键词/语义索引世代原子切换）**和审计台账持久化，严防跨工种越权、废止规程引用与同一规程新旧条文混用。

## 架构与八大独立模块

1. `vessel_turn_resolver`（M1）：锅炉、压力容器、锅筒、安全阀多轮追问指代还原，以及全角字符/压力单位/Emoji 混排的原文字符与 UTF-8 字节偏置精确对齐（``）。
2. `trade_role_acl_gate`（M2）：持证工种（锅炉定期检验 `BOILER_PERIODIC`、压力容器全面检验 `VESSEL_COMPREHENSIVE`、无损检测 `NDT_RT_UT`、安全阀校验 `SAFETY_VALVE_BENCH`）前置 ACL 过滤与跨工种越权意图阻断。
3. `standard_supersede_dag`（M3）：TSG 11 / TSG 21 / NB/T 47013.2 / TSG ZF001 规程替代有向图 Tarjan SCC + 三色 DFS 环检测（``）、左闭右开半开区间 `[effective_from, effective_until)` 冲突检查（``）与世代哈希缓存失效（``）。
4. `pressure_clause_search`（M4）：承压条文 BM25 稀疏检索 + 64 维确定性特征哈希余弦检索混合打分、局部极值平移稳定 Softmax（``）、空授权集合 `0/0` 安全保护（``）、温度缩放校准与自由能 OOD 拒识（``），联动世代哈希失效（``），并支持 `replace_corpus` 离线重建关键词+语义双索引后整体换载。
5. `evidence_span_verifier`（M5）：逐句检验核对单构造与三重核验（授权集合、现行有效规程状态、原文字符与 UTF-8 字节切片对齐），确保零引用废止规程或未授权工种条文。
6. `boiler_doc_epoch_db`（M6）：SQLite WAL（`PRAGMA journal_mode=WAL`）`BEGIN IMMEDIATE` 乐观锁版本废止、替代与回滚（``），同步广播 `config_hash` 至 `standard_supersede_dag`、`pressure_clause_search` 与 `boiler_rag_dossier`（``）。
7. `boiler_rag_dossier`（M7）：逐句核对单、越权拦截明细与世代同步事件审计台账持久化，以及基于临时文件与 `os.replace` 的原子 JSON 导出。
8. `regulation_release`（M8，别名包 `clause_release` / `clause_release_batch` / `regulation_release_batch`）：液氨储罐规程（`TSG-NH3-2019` → `TSG-NH3-2026` 局部修订第1号修改单）**分批稿件发布闸门**。批次合并采用 `ADDED/AMENDED/CARRIED_OVER/REVOKED` 四类变更与“未提及条文隐式沿用”语义，发布前强制校验：①批次必须携带非空可引用原文，否则 `ERR_RELEASE_NO_CITABLE_CLAUSES` 拒绝且活跃世代不变、原版仍可查；②每个受影响检查项的**同组必看条文**（`InspectionClauseGroup.required_clause_ids`）在合并候选快照中完整可引用，否则 `ERR_RELEASE_CO_REQUIRED_GROUP_INCOMPLETE` 并列出缺失条文；③沿用条文原文一致性与“仅允许显式 REVOKE 消失”防误删校验（`ERR_RELEASE_CARRIED_TEXT_MISMATCH` / `ERR_RELEASE_CARRIED_CLAUSE_DROPPED`）；④修订换号必须同批废止旧条文（`ERR_RELEASE_OLD_TEXT_NOT_REVOKED`）与批次世代乐观锁（`ERR_STALE_RELEASE_GENERATION`）。发布成功后生成不可变 `ReleaseSnapshot`（单调 `generation` + 规范 `config_hash`），`VersionedSearchView` 用同一份快照离线重建 BM25 关键词索引与特征哈希语义索引并以单次引用赋值原子换载——关键词与语义检索无需重启即一次性切换到新版，所有命中绑定同一世代，同一规程结果绝不混用新旧条文；旧快照与被废止原文保留在历史中可按 `release_id=BASELINE` 检索。成功发布还通过监听器把新快照推进 M4 `replace_corpus`、M3 标准生命周期与 M7 审计事件。

## 快速验证

### 运行全量单元测试（Python 3.11 标准库 `unittest`）

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### 运行 CLI 场景

```bash
# 完整多轮检验问答 + TSG 21 规程替代发布 + 跨模块 config_hash 传播演练
PYTHONPATH=src python3 -m boiler_inspect_rag.cli demo

# 脏数据与 8 类异常边界退化验证
PYTHONPATH=src python3 -m boiler_inspect_rag.cli degraded

# 单次问答检索
PYTHONPATH=src python3 -m boiler_inspect_rag.cli ask-tsg \
  --inspector INSP-3108 \
  --trades BOILER_PERIODIC \
  --history "准备定检蒸汽锅炉 GL-2024-09，工作压力 2.5MPa" \
  --query "查一下这台设备的水压试验压力系数"

# 规程版本替代（乐观锁 revision=1）
PYTHONPATH=src python3 -m boiler_inspect_rag.cli supersede-doc \
  --old-id TSG-21-2016 \
  --new-id TSG-21-2024 \
  --expected-revision 1 \
  --effective-from 2026-01-01

# 液氨储罐换规程：空批次/同组缺条拒绝 → B1 耐压气密性组发布 → 关键词+语义世代原子切换 → B2 安全组增量合并（24 项不变量全过，退出码 0）
PYTHONPATH=src python3 -m boiler_inspect_rag.cli ammonia-release-demo

# 从内置液氨夹具中发布指定批次（闸门拒绝时退出码 2；--strict 改为抛出 ReleasePublishError）
PYTHONPATH=src python3 -m boiler_inspect_rag.cli publish-release \
  --payload sample_data/liquid_ammonia_tank_release.json --batch-key B1_PRESSURE_TIGHTNESS

# 查看被闸门拒绝的批次（退出码 2，活跃世代不变、原版仍可查）
PYTHONPATH=src python3 -m boiler_inspect_rag.cli publish-release \
  --payload sample_data/liquid_ammonia_tank_release.json --batch-key INVALID_GROUP_INCOMPLETE

# 直接检索 M8 发布语料（keyword / semantic / hybrid）
PYTHONPATH=src python3 -m boiler_inspect_rag.cli release-search \
  --query "液氨储罐耐压试验压力系数和保压时间" --mode keyword --family TSG-NH3
```

液氨储罐场景的内置演练数据见 [`sample_data/liquid_ammonia_tank_release.json`](sample_data/liquid_ammonia_tank_release.json)：旧版 `TSG-NH3-2019` 9 条原文、3 个检查项同组条文组，以及 `B1_PRESSURE_TIGHTNESS`（生效日 2026-12-01 前就绪的耐压/气密性组）、`B2_SAFETY_EMERGENCY`（后续补齐的安全附件/紧急切断组，含新增 `NH3-9.2.3`）和 `INVALID_EMPTY` / `INVALID_WHITESPACE_ONLY` / `INVALID_GROUP_INCOMPLETE` 三个应被拒绝的批次。

### 启动 HTTP 服务与 Docker Compose

```bash
PYTHONPATH=src python3 -m boiler_inspect_rag.server --host 0.0.0.0 --port 8000
```

或使用 Docker Compose（宿主端口 `18719`，服务名 `boiler-inspect-rag`）：

```bash
docker compose up --build -d
curl -s http://127.0.0.1:18719/healthz
```

## HTTP API 路由

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | 服务健康状态、当前 `epoch_revision` 与三模块同步 `config_hash` |
| `GET` | `/routes` | 已注册 HTTP 路由清单 |
| `POST` | `/api/v1/boiler-rag/ask` | 多轮承压设备追问检索与逐句核对单生成 |
| `POST` | `/api/v1/boiler-rag/doc/supersede` | 乐观锁发布规程替代并广播新世代哈希 |
| `POST` | `/api/v1/boiler-rag/doc/rollback` | 乐观锁回滚规程至指定历史 revision |
| `GET` | `/api/v1/boiler-rag/dossiers/recent` | 查询最近检验核对台账与越权拦截审计记录 |
| `POST` | `/api/v1/boiler-rag/release/validate` | M8 批次发布闸门干跑（返回 `valid` 与逐条拒绝原因，不改状态）；支持 `{"batch_key":"B1_PRESSURE_TIGHTNESS"}` 快捷载荷 |
| `POST` | `/api/v1/boiler-rag/release/publish`（别名 `/release/batch`、`/doc/release`、`/doc/partial-revision`） | 校验并原子发布 M8 批次；业务拒绝返回 200 + `accepted:false`，`{"strict":true}` 时拒绝返回 422 |
| `POST`/`GET` | `/api/v1/boiler-rag/release/search` | 绑定世代的关键词 BM25 / 语义哈希余弦 / 混合检索（`mode=keyword|semantic|hybrid`，可按 `family`、`release_id` 过滤） |
| `GET` | `/api/v1/boiler-rag/release/versions` | 列出不可变发布世代（含 `BASELINE`）与活跃世代哈希 |
| `GET` | `/api/v1/boiler-rag/release/groups` | 列出检查项同组必看条文组 |
| `GET` | `/api/v1/boiler-rag/release/clauses` | 列出当前活跃快照条文（可按 `family` 过滤） |
