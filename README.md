> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 特种设备检验规程对话检索与工种权限失效（boiler_inspect_rag）

面向特检院承压设备检验员的多轮对话检索（RAG）与规程权限/版本失效引擎，基于 **Python 3.11 纯标准库**构建（零第三方依赖），围绕多轮指代还原、持证工种前置 ACL 门禁、TSG/NB/T 规程替代有向无环图（DAG）、混合稀疏-稠密检索与 OOD 拒识、逐句检验核对单 Span 核验、SQLite WAL 乐观锁世代同步以及审计台账持久化，严防跨工种越权与废止规程引用。

## 架构与七大独立模块

1. `vessel_turn_resolver`（M1）：锅炉、压力容器、锅筒、安全阀多轮追问指代还原，以及全角字符/压力单位/Emoji 混排的原文字符与 UTF-8 字节偏置精确对齐（``）。
2. `trade_role_acl_gate`（M2）：持证工种（锅炉定期检验 `BOILER_PERIODIC`、压力容器全面检验 `VESSEL_COMPREHENSIVE`、无损检测 `NDT_RT_UT`、安全阀校验 `SAFETY_VALVE_BENCH`）前置 ACL 过滤与跨工种越权意图阻断。
3. `standard_supersede_dag`（M3）：TSG 11 / TSG 21 / NB/T 47013.2 / TSG ZF001 规程替代有向图 Tarjan SCC + 三色 DFS 环检测（``）、左闭右开半开区间 `[effective_from, effective_until)` 冲突检查（``）与世代哈希缓存失效（``）。
4. `pressure_clause_search`（M4）：承压条文 BM25 稀疏检索 + 64 维确定性特征哈希余弦检索混合打分、局部极值平移稳定 Softmax（``）、空授权集合 `0/0` 安全保护（``）、温度缩放校准与自由能 OOD 拒识（``），联动世代哈希失效（``）。
5. `evidence_span_verifier`（M5）：逐句检验核对单构造与三重核验（授权集合、现行有效规程状态、原文字符与 UTF-8 字节切片对齐），确保零引用废止规程或未授权工种条文。
6. `boiler_doc_epoch_db`（M6）：SQLite WAL（`PRAGMA journal_mode=WAL`）`BEGIN IMMEDIATE` 乐观锁版本废止、替代与回滚（``），同步广播 `config_hash` 至 `standard_supersede_dag`、`pressure_clause_search` 与 `boiler_rag_dossier`（``）。
7. `boiler_rag_dossier`（M7）：逐句核对单、越权拦截明细与世代同步事件审计台账持久化，以及基于临时文件与 `os.replace` 的原子 JSON 导出。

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
```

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
