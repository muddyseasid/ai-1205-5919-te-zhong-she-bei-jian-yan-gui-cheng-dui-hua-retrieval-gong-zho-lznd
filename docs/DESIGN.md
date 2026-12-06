# 系统设计文档 · 特种设备检验规程对话检索与工种权限失效（`boiler_inspect_rag`）

## 1. 系统定位与架构概览

- **领域**：AI/ML - 搜索与推荐
- **核心机制**：围绕承压特种设备多轮追问指代还原、持证工种前置 ACL 隔离、TSG/NB/T 规程替代有向图与半开生效区间校验、BM25+特征哈希混合检索、自由能 OOD 拒识、逐句检验核对单 Span 核验以及 SQLite WAL 乐观锁世代哈希跨模块传播，构建零第三方依赖的 Python 3.11 RAG 引擎。
- **使用者与场景**：特检院锅炉定检、固定式压力容器全面检验、无损检测 RT/UT 与安全阀校验人员在现场多轮追问承压检验标准时，获得严格限定在本人持证工种与现行有效规程范围内的逐句核对单，并在规程修订废止时即时失效旧版缓存。
- **业务对象与输出**：对象：特检院检验员多轮承压设备追问与规程替代链及工种 ACL；结果：严防跨工种越权与废止规程引用的逐句检验核对单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 多轮指代与偏移还原 | 追问锅炉/容器/安全阀参数并校验全角与 Emoji 字符/字节偏移 | `POST /api/v1/boiler-rag/ask` | `src/boiler_inspect_rag/vessel_turn_resolver/contracts.py` `src/boiler_inspect_rag/vessel_turn_resolver/turn_lexer.py` `src/boiler_inspect_rag/vessel_turn_resolver/service.py` | `tests/test_vessel_turn_resolver.py` |
| 工种前置 ACL 门禁 | 校验证照有效期与持证工种并阻断跨工种越权条文 | `POST /api/v1/boiler-rag/ask` | `src/boiler_inspect_rag/trade_role_acl_gate/contracts.py` `src/boiler_inspect_rag/trade_role_acl_gate/role_acl_filter.py` `src/boiler_inspect_rag/trade_role_acl_gate/service.py` | `tests/test_trade_role_acl_gate.py` |
| 规程替代有向图 | 检测规程替代环、生效区间冲突并同步世代缓存 | `POST /api/v1/boiler-rag/doc/supersede` | `src/boiler_inspect_rag/standard_supersede_dag/contracts.py` `src/boiler_inspect_rag/standard_supersede_dag/supersede_graph.py` `src/boiler_inspect_rag/standard_supersede_dag/service.py` | `tests/test_standard_supersede_dag.py` |
| 承压条文混合检索 | 稀疏+稠密混合打分、稳定 Softmax、空集保护与 OOD 拒识 | `POST /api/v1/boiler-rag/ask` | `src/boiler_inspect_rag/pressure_clause_search/contracts.py` `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py` `src/boiler_inspect_rag/pressure_clause_search/service.py` | `tests/test_pressure_clause_search.py` |
| 逐句核对单 Span 核验 | 生成逐句核对步并核验原文切片、工种授权与现行有效状态 | `POST /api/v1/boiler-rag/ask` | `src/boiler_inspect_rag/evidence_span_verifier/contracts.py` `src/boiler_inspect_rag/evidence_span_verifier/span_grounder.py` `src/boiler_inspect_rag/evidence_span_verifier/service.py` | `tests/test_evidence_span_verifier.py` |
| 规程世代 WAL 乐观锁 | 事务废止/回滚/熔断规程并广播 `config_hash` 至 M3/M4/M7 | `POST /api/v1/boiler-rag/doc/supersede` | `src/boiler_inspect_rag/boiler_doc_epoch_db/contracts.py` `src/boiler_inspect_rag/boiler_doc_epoch_db/epoch_wal_db.py` `src/boiler_inspect_rag/boiler_doc_epoch_db/service.py` | `tests/test_boiler_doc_epoch_db.py` |
| 检验台账与原子导出 | 记录核对单、越权拦截与世代同步日志并原子导出 JSON | `GET /api/v1/boiler-rag/dossiers/recent` | `src/boiler_inspect_rag/boiler_rag_dossier/contracts.py` `src/boiler_inspect_rag/boiler_rag_dossier/dossier_journal.py` `src/boiler_inspect_rag/boiler_rag_dossier/service.py` | `tests/test_boiler_rag_dossier.py` |
| 规程局部修订批次发布闸门（M8） | 液氨储罐换规程时分批发布：可引用原文校验、检查项同组条文完整性、沿用条文合并防误删、废止原文归档；不可变快照世代 + 关键词/语义双索引离线重建与单次引用原子换载；监听器联动 M4 `replace_corpus`、M3 标准状态与 M7 审计 | `POST /api/v1/boiler-rag/release/publish` `POST /api/v1/boiler-rag/release/validate` `GET /api/v1/boiler-rag/release/search`；CLI `ammonia-release-demo` / `publish-release` / `release-search` | `src/boiler_inspect_rag/regulation_release/contracts.py` `src/boiler_inspect_rag/regulation_release/release_gate.py` `src/boiler_inspect_rag/regulation_release/release_index.py` `src/boiler_inspect_rag/regulation_release/service.py` `src/boiler_inspect_rag/regulation_release/integration.py` `src/boiler_inspect_rag/regulation_release/scenario.py` | `tests/test_regulation_release.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 同义图与依赖环路检测 | 规程替代边出现自环或多跳环 `TSG-A -> TSG-B -> TSG-C -> TSG-A`；直觉处理易导致：递归追查现行替代版本时无限循环或爆栈 | Tarjan 强连通分量与三色 DFS 环检测直接拒绝并输出环路径 | `src/boiler_inspect_rag/standard_supersede_dag/supersede_graph.py:11` | `tests/test_standard_supersede_dag.py::TestStandardSupersedeDag::test_detects_multihop_and_self_loop_cycles` |
| 版本生效时间窗重叠控制 | 同一规程族两份有效版本生效日期区间重叠；直觉处理易导致：同一查询日期命中多个版本，引用哪版具有不确定性 | 统一按左闭右开 `[effective_from, effective_until)` 校验重叠并标记冲突 | `src/boiler_inspect_rag/standard_supersede_dag/supersede_graph.py:124` | `tests/test_standard_supersede_dag.py::TestStandardSupersedeDag::test_detects_overlapping_effective_intervals` |
| 并发更新乐观锁冲突拦截 (并发或陈旧端携带过期 `expected_revision` 尝试废止或回滚规程) | 无条件覆盖更新导致新发布规程状态回退或错乱 | SQLite WAL `BEGIN IMMEDIATE` + `WHERE revision = ?` 乐观锁拒绝陈旧提交 | `src/boiler_inspect_rag/boiler_doc_epoch_db/epoch_wal_db.py:169` | `tests/test_boiler_doc_epoch_db.py::TestBoilerDocEpochDb::test_stale_revision_supersede_rejected_without_overwriting` |
| 极端得分数值溢出稳定性 | 混合打分 Logits 达到 `±500` 极端幅值；直觉处理易导致：直接 `math.exp(x)` 上溢抛出 `OverflowError` 或产生 `NaN` | 局部极值平移 `max(scaled)` 后求指数，并与 50 位 `Decimal` 基线对齐 | `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py:25` | `tests/test_pressure_clause_search.py::TestPressureClauseSearch::test_extreme_logits_softmax_numerical_stability` |
| 空集与零正样本安全评测 | 证照过期或全条文被 ACL/废止过滤导致授权集合为空，或评测无正样本；直觉处理易导致：排序归一化或指标分母除以 0 崩溃 | 空集合短路返回 `EMPTY_AUTHORIZED_CORPUS` 且 `evaluate_retrieval_metrics` 显式计数防除零 | `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py:185` | `tests/test_pressure_clause_search.py::TestPressureClauseSearch::test_empty_authorized_corpus_no_zero_division` |
| 置信度校准与分布外拒识 | 分布外金融/噪声查询进入检索排序；直觉处理易导致：未校准 Softmax 强行把某条承压条文归为高置信匹配 | 温度缩放校准配合基于局部极值平移 LogSumExp 的自由能阈值拒识 `OOD_REJECTED` | `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py:53` | `tests/test_pressure_clause_search.py::TestPressureClauseSearch::test_ood_query_rejected_via_free_energy` |
| 多字节混排与偏移映射保真 | 追问包含全角字母/数字、`ＭＰａ`、组合音符、`①` 与 Emoji 混排；直觉处理易导致：先做 NFKC 归一再分词导致切回原文的字符和 UTF-8 字节位置错位 | 逐码点建立归一串到原串字符区间 `[c_start, c_end)` 及 UTF-8 字节区间映射 | `src/boiler_inspect_rag/vessel_turn_resolver/turn_lexer.py:97` | `tests/test_vessel_turn_resolver.py::TestVesselTurnResolver::test_fullwidth_mpa_emoji_offset_alignment` |
| 版本与参数变更缓存自动失效 | M6 发布规程废止/替代或回滚后，下游检索与替代图仍命中旧世代缓存；直觉处理易导致：陈旧缓存继续返回已废止的 `TSG 21-2016` 条文 | M6 事务提交后即时广播 `config_hash` 至 M3、M4、M7，触发缓存全量失效重算 | `src/boiler_inspect_rag/boiler_doc_epoch_db/service.py:68` | `tests/test_boiler_doc_epoch_db.py::TestBoilerDocEpochDb::test_supersede_broadcasts_config_hash_to_three_modules` |
| 空批次/无原文稿件误发布 | 液氨新规稿件分批补齐，空批次或仅含空白原文的批次若直接换版，问答将无新规原文可引 | 发布闸门要求批次至少含一条非空 `text` 的 ADDED/AMENDED/CARRIED 变更，否则返回 `ERR_RELEASE_NO_CITABLE_CLAUSES`（strict 模式抛 `ReleasePublishError`/HTTP 422），不推进世代、不换索引，旧版照常可查 | `src/boiler_inspect_rag/regulation_release/release_gate.py`（`evaluate_release` 第 3 步） | `tests/test_regulation_release.py::TestReleaseRejectionKeepsOldVersion::test_empty_batch_rejected_and_old_version_still_queryable` |
| 先发部分批次漏掉同组必看条文 | 同一检验项（如耐压+气密性）的多条条文分属不同稿件批次，先发一条修订可能使现场只看到半组要求 | 每个检查项声明 `required_clause_ids` 同组束；批次作用域 = 显式 `group_ids` ∪ 与变更条文相交的注册组；候选合并快照中任一条缺失/不可引用即 `ERR_RELEASE_CO_REQUIRED_GROUP_INCOMPLETE` 并列出缺失 id（如 `NH3-9.2.3`） | `src/boiler_inspect_rag/regulation_release/release_gate.py`（第 6 步） | `tests/test_regulation_release.py::TestReleaseRejectionKeepsOldVersion::test_incomplete_co_required_group_rejected_lists_missing_clause` |
| 局部修订误删沿用条文 / 误改沿用原文 | 批次只携带改动条文，若用批次语料整体替换规程语料，未列出的沿用条文会被删除；把修改稿误标 CARRIED 会静默篡改“沿用”文本 | 合并以当前快照为底做 upsert/remove，未提及同族条文隐式沿用并归并到新规程 id；CARRIED 草稿与现行原文逐字比对（不一致即 `ERR_RELEASE_CARRIED_TEXT_MISMATCH`）；现行同族条文非显式 REVOKE 而消失即 `ERR_RELEASE_CARRIED_CLAUSE_DROPPED`；修订换号必须同批废止旧 id | `src/boiler_inspect_rag/regulation_release/release_gate.py`（`build_candidate_snapshot` 与第 4/5 步） | `tests/test_regulation_release.py::TestB1PublishAtomicDualSwitch::test_carried_clauses_are_preserved_not_deleted`、`TestCustomMergeAndGateRules` |
| 发布后关键词/语义检索新旧混用或需重启 | 分别重建 BM25 索引与向量索引、或多进程/长驻服务持有旧语料，会导致两个检索面世代不一致、同规程结果夹带旧条文 | 每个 `ReleaseSnapshot` 绑定单调 `generation` 与规范 `config_hash`；`VersionedSearchView` 用同一快照离线构建双索引，发布时单次赋值换活跃视图引用（读路径取一次引用）；响应与每个命中携带世代，`consistent_generation` 校验双表面与全部命中同代；M4 侧 `replace_corpus` 同样离线构建 token/vec 后整体换载并清查询缓存，无需重启 | `src/boiler_inspect_rag/regulation_release/release_index.py`、`src/boiler_inspect_rag/regulation_release/service.py`（`publish_batch`/`_search`）、`src/boiler_inspect_rag/pressure_clause_search/service.py`（`replace_corpus`） | `tests/test_regulation_release.py::TestB1PublishAtomicDualSwitch::test_keyword_and_semantic_surfaces_switch_together_to_new_text`、`TestAmmoniaScenarioRunner`（24 项不变量） |
| 旧版与废止原文在换版后不可追溯 | “原版仍可查”要求被替代的旧条文原文与旧检索结果保留 | 每次成功发布保存不可变 `ReleaseSnapshot`（含 `revoked_clauses`）于 `_history`/`_views`，支持 `search(release_id="BASELINE")`、`get_clause(..., release_id=)`、`get_revoked_clause`；批次尝试（含拒绝）写 JSONL 审计日志并可原子导出 ledger | `src/boiler_inspect_rag/regulation_release/service.py`、`release_journal.py` | `tests/test_regulation_release.py::TestB1PublishAtomicDualSwitch::test_previous_version_and_old_text_remain_queryable`、`TestJournalAndLedger` |

## 4. 核心不变式与一致性约束

- **跨工种零越权不变量**：`trade_role_acl_gate` 在检索前拦截非持证工种条文，`evidence_span_verifier` 在生成核对单后二次交叉复核，保证 `zero_unauthorized_citations == True`。
- **废止规程零引用不变量**：`standard_supersede_dag` 与 `evidence_span_verifier` 共同确保任何处于 `SUPERSEDED` / `REVOKED` 状态的规程绝不出现在已核验核对单中（`zero_revoked_citations == True`）。
- **数值对齐不变量**：`stable_softmax` 在 `±500` 极端 Logits 下与 50 位 `Decimal` 参考实现最大绝对误差 `< 1e-6`。
- **跨模块世代一致性**：M6 `supersede_standard` / `rollback_to_revision` / `set_circuit_breaker` 提交后，M3、M4、M7 内存与持久态 `config_hash` 与 WAL `epoch_meta` 严格相等。
- **发布闸门零误发不变量（M8）**：任何被 `publish_batch` 接受的批次都满足 `report.valid == True`——批次含可引用原文、作用域检查项组完整、沿用条文零丢失且逐字保真、旧条文废止配对齐全、世代乐观锁匹配；被拒绝的批次不改变 `active_generation` 与活跃视图。
- **单规程单世代检索不变量（M8）**：一次 M8 检索响应内关键词与语义索引世代相等，且每个命中的 `generation/config_hash/standard_id` 同属一个不可变快照；同一规程族（如 `TSG-NH3`）活跃结果中不出现旧版 `standard_id` 与已废止原文，旧原文仅能经显式历史版本/归档接口读取。
- **沿用条文保留不变量（M8）**：局部修订合并后，当前快照中属于该规程族且未被批次显式 `REVOKED` 的全部条文 id 均存在且可引用；`CARRIED_OVER` 条文文本与前一世代逐字一致。

## 5. 运行边界与非目标范围

- 当前版本基于纯 Python 3.11 标准库实现检索、特征哈希嵌入与 WAL 存储，未接入外部向量数据库、大模型推理服务端点或第三方分词库。
