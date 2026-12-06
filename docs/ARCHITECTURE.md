# 架构与核心设计 · 特种设备检验规程对话检索与工种权限失效（boiler_inspect_rag）

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：围绕承压特种设备多轮追问指代还原、持证工种前置 ACL 隔离、TSG/NB/T 规程替代有向图与半开生效区间校验、BM25+特征哈希混合检索、自由能 OOD 拒识、逐句检验核对单 Span 核验以及 SQLite WAL 乐观锁世代哈希跨模块传播，构建零第三方依赖的 Python 3.11 RAG 引擎。
- **业务场景**：特检院锅炉定检、固定式压力容器全面检验、无损检测 RT/UT 与安全阀校验人员在现场多轮追问承压检验标准时，获得严格限定在本人持证工种与现行有效规程范围内的逐句核对单，并在规程修订废止时即时失效旧版缓存。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| `多轮指代与偏移还原` | 追问锅炉/容器/安全阀参数并校验全角与 Emoji 字符/字节偏移 | `src/boiler_inspect_rag/vessel_turn_resolver/contracts.py` `src/boiler_inspect_rag/vessel_turn_resolver/turn_lexer.py` `src/boiler_inspect_rag/vessel_turn_resolver/service.py` | `tests/test_vessel_turn_resolver.py` |
| `工种前置 ACL 门禁` | 校验证照有效期与持证工种并阻断跨工种越权条文 | `src/boiler_inspect_rag/trade_role_acl_gate/contracts.py` `src/boiler_inspect_rag/trade_role_acl_gate/role_acl_filter.py` `src/boiler_inspect_rag/trade_role_acl_gate/service.py` | `tests/test_trade_role_acl_gate.py` |
| `规程替代有向图` | 检测规程替代环、生效区间冲突并同步世代缓存 | `src/boiler_inspect_rag/standard_supersede_dag/contracts.py` `src/boiler_inspect_rag/standard_supersede_dag/supersede_graph.py` `src/boiler_inspect_rag/standard_supersede_dag/service.py` | `tests/test_standard_supersede_dag.py` |
| `承压条文混合检索` | 稀疏+稠密混合打分、稳定 Softmax、空集保护与 OOD 拒识 | `src/boiler_inspect_rag/pressure_clause_search/contracts.py` `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py` `src/boiler_inspect_rag/pressure_clause_search/service.py` | `tests/test_pressure_clause_search.py` |
| `逐句核对单 Span 核验` | 生成逐句核对步并核验原文切片、工种授权与现行有效状态 | `src/boiler_inspect_rag/evidence_span_verifier/contracts.py` `src/boiler_inspect_rag/evidence_span_verifier/span_grounder.py` `src/boiler_inspect_rag/evidence_span_verifier/service.py` | `tests/test_evidence_span_verifier.py` |
| 事务废止/回滚/熔断规程并广播 `config_hash` 至 M3/M4/M7 | `POST /api/v1/boiler-rag/doc/supersede` | `src/boiler_inspect_rag/boiler_doc_epoch_db/contracts.py` `src/boiler_inspect_rag/boiler_doc_epoch_db/epoch_wal_db.py` `src/boiler_inspect_rag/boiler_doc_epoch_db/service.py` | `tests/test_boiler_doc_epoch_db.py` |
| `检验台账与原子导出` | 记录核对单、越权拦截与世代同步日志并原子导出 JSON | `src/boiler_inspect_rag/boiler_rag_dossier/contracts.py` `src/boiler_inspect_rag/boiler_rag_dossier/dossier_journal.py` `src/boiler_inspect_rag/boiler_rag_dossier/service.py` | `tests/test_boiler_rag_dossier.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 规程替代边出现自环或多跳环 `TSG-A -> TSG-B -> TSG-C -> TSG-A`：Tarjan 强连通分量与三色 DFS 环检测直接拒绝并输出环路径 | `src/boiler_inspect_rag/standard_supersede_dag/supersede_graph.py:11` | `tests/test_standard_supersede_dag.py::TestStandardSupersedeDag::test_detects_multihop_and_self_loop_cycles` |
| INV-02 | 同一规程族两份有效版本生效日期区间重叠：统一按左闭右开 `[effective_from, effective_until)` 校验重叠并标记冲突 | `src/boiler_inspect_rag/standard_supersede_dag/supersede_graph.py:124` | `tests/test_standard_supersede_dag.py::TestStandardSupersedeDag::test_detects_overlapping_effective_intervals` |
| INV-03 | 并发或陈旧端携带过期 `expected_revision` 尝试废止或回滚规程：SQLite WAL `BEGIN IMMEDIATE` + `WHERE revision = ?` 乐观锁拒绝陈旧提交 | `src/boiler_inspect_rag/boiler_doc_epoch_db/epoch_wal_db.py:169` | `tests/test_boiler_doc_epoch_db.py::TestBoilerDocEpochDb::test_stale_revision_supersede_rejected_without_overwriting` |
| INV-04 | 混合打分 Logits 达到 `±500` 极端幅值：局部极值平移 `max(scaled)` 后求指数，并与 50 位 `Decimal` 基线对齐 | `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py:25` | `tests/test_pressure_clause_search.py::TestPressureClauseSearch::test_extreme_logits_softmax_numerical_stability` |
| INV-05 | 证照过期或全条文被 ACL/废止过滤导致授权集合为空，或评测无正样本：空集合短路返回 `EMPTY_AUTHORIZED_CORPUS` 且 `evaluate_retrieval_metrics` 显式计数防除零 | `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py:185` | `tests/test_pressure_clause_search.py::TestPressureClauseSearch::test_empty_authorized_corpus_no_zero_division` |
| INV-06 | 分布外金融/噪声查询进入检索排序：温度缩放校准配合基于局部极值平移 LogSumExp 的自由能阈值拒识 `OOD_REJECTED` | `src/boiler_inspect_rag/pressure_clause_search/clause_ranker.py:53` | `tests/test_pressure_clause_search.py::TestPressureClauseSearch::test_ood_query_rejected_via_free_energy` |
| INV-07 | 追问包含全角字母/数字、`ＭＰａ`、组合音符、`①` 与 Emoji 混排：逐码点建立归一串到原串字符区间 `[c_start, c_end)` 及 UTF-8 字节区间映射 | `src/boiler_inspect_rag/vessel_turn_resolver/turn_lexer.py:97` | `tests/test_vessel_turn_resolver.py::TestVesselTurnResolver::test_fullwidth_mpa_emoji_offset_alignment` |
| INV-08 | M6 发布规程废止/替代或回滚后，下游检索与替代图仍命中旧世代缓存：M6 事务提交后即时广播 `config_hash` 至 M3、M4、M7，触发缓存全量失效重算 | `src/boiler_inspect_rag/boiler_doc_epoch_db/service.py:68` | `tests/test_boiler_doc_epoch_db.py::TestBoilerDocEpochDb::test_supersede_broadcasts_config_hash_to_three_modules` |
