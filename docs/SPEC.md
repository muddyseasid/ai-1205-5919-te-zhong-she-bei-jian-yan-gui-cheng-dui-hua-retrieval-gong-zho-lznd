# 技术规格说明书（SPEC）

## 1. 模块依赖 DAG

项目严格保持无环有向依赖（DAG），跨模块仅允许导入 `__init__.py`、`contracts.py` 与 `service.py`：

```text
core/boiler_wal_store.py  (基础设施层，不依赖任何业务子包)
  ├── vessel_turn_resolver (M1)
  ├── trade_role_acl_gate (M2)
  └── standard_supersede_dag (M3)
        └── pressure_clause_search (M4 -> M1, M2, M3)
              └── evidence_span_verifier (M5 -> M1, M2, M3, M4)
                    └── boiler_rag_dossier (M7 -> M1..M5)
                          └── boiler_doc_epoch_db (M6 -> M3, M4, M7)

regulation_release (M8 -> M4 的 ranker 数学原语与 ClauseRecord 契约；
                     经 integration 监听器向 M4.replace_corpus / M3.sync_epoch_state / M7.sync_epoch_hash 广播)
```

M8 自身不被 M1..M7 任何模块导入，因此不引入环；别名包 `clause_release`、`clause_release_batch`、`regulation_release_batch` 仅重导出 M8 公开 API。

## 2. 核心算法与数学公式

### 2.1 混合检索与 Logit 构造（M4）

对每条经过 M2 ACL 过滤且在 M3 判定为现行有效的候选条文 $i$：

$$
s_{\text{sparse}}(q, d_i) = \text{BM25}(q, d_i; k_1=1.5, b=0.75)
$$

$$
s_{\text{dense}}(q, d_i) = \frac{\langle \phi(q), \phi(d_i) \rangle}{\|\phi(q)\|_2 \|\phi(d_i)\|_2}, \quad \phi(\cdot) \in \mathbb{R}^{64}
$$

其中 $\phi(\cdot)$ 为基于 2-gram 与 3-gram 字符序列的 SHA-256 符号投影（Signed Feature Hashing）。融合未归一化 Logit 为：

$$
z_i = 6.0 w_s \frac{s_{\text{sparse}}(q, d_i)}{\max_j s_{\text{sparse}}(q, d_j)} + 5.0 w_d \max(s_{\text{dense}}(q, d_i), 0) + 0.45\, s_{\text{sparse}}(q, d_i) + b_{\text{eq}} + b_{\text{press}} - 2.0
$$

### 2.2 局部极值平移稳定 Softmax

给定温度参数 $T > 0$ 与缩放序列 $u_i = z_i / T$，记 $m = \max_j u_j$：

$$
p_i = \frac{\exp(u_i - m)}{\sum_j \exp(u_j - m)}
$$

与 50 位精度 `decimal.Decimal` 参考实现的最大绝对误差容限：$\max_i |p_i - p_i^{(\text{Decimal})}| < 10^{-6}$。

### 2.3 自由能 OOD 拒识与温度缩放校准

Helmholtz 自由能定义为：

$$
E(q) = -T \cdot \left( m + \ln \sum_{j=1}^{N} \exp\left(\frac{z_j}{T} - m\right) \right)
$$

当 $E(q) > \tau_E$（默认 `-1.2`）且稀疏最大分 $< 0.8$ 或最大余弦 $< 0.14$ 时，判定为分布外查询并拒识（`OOD_REJECTED`）。

### 2.4 原文字符与 UTF-8 字节偏移对齐

对原始输入串 $S$ 的每个 Unicode 码点 $S[k]$，设其 UTF-8 编码字节区间为 $[b_k, b_k + |S[k]_{\text{utf8}}|)$。经 NFKC 展开后得到的每个规范字符均保留对应原串的字符区间 $[k, k+1)$ 与字节区间，任意实体切片 $[c_s, c_e)$ 必满足：

$$
S[c_s:c_e] = \text{decode}_{\text{utf8}}\big(S_{\text{bytes}}[b_s:b_e]\big) = \text{surface}
$$

### 2.5 批次发布闸门与世代原子切换（M8）

局部修订以批次 `ReleaseBatchRequest` 提交，每条文变更动作 $a_i \in \{\text{ADDED}, \text{AMENDED}, \text{CARRIED\_OVER}, \text{REVOKED}\}$。候选快照由当前活跃快照 $S_{g}$ 按 `clause_id` 合并得到：

$$
S_{g+1} = \operatorname{merge}\big(S_g, B\big),\qquad
\operatorname{merge}:\ \text{upsert(ADDED/AMENDED/CARRIED)} \;\cup\; \text{remove(REVOKED)} \;\cup\; \text{implicit-carry}(S_g\setminus B)
$$

即未在批次中出现的同族条文一律隐式沿用并随合并快照归并到新规程 `standard_id`；只有显式 `REVOKED` 能令条文离开活跃语料，被移除原文同时归档到不可变快照的 `revoked_clauses`。

发布闸门 $G(B,S_g)$ 为合取式，任一不满足即拒绝且不推进世代：

1. **可引用原文**：$\exists\, c\in B,\ a(c)\in\{\text{ADDED},\text{AMENDED},\text{CARRIED\_OVER}\},\ \operatorname{strip}(c.text)\neq\varnothing$，且候选快照至少含一条 citable 条文；
2. **同组完整性**：对每个作用域检查组 $G$（请求显式 `group_ids`/内嵌 `groups`，或与批次变更条文集合相交的注册组），$\forall id\in \text{required}(G): id\in S_{g+1}\ \land\ \operatorname{citable}(S_{g+1}(id))$；缺失集合 $M_G$ 写入拒绝明细；
3. **沿用保真**：`CARRIED_OVER` 草稿原文与现行原文逐字一致（否则应改标 `AMENDED`）；现行同族条文中未被显式 `REVOKE` 者必须全部出现在候选快照（防误删）；
4. **废止配对**：`AMENDED` 以不同 `replaces_clause_id` 换号时，旧 `clause_id` 必须在同批 `REVOKED` 集合中；
5. **乐观世代**：`expected_generation` 非空时必须等于当前世代 $g$；日期必须为 `YYYY-MM-DD`。

通过后计算快照规范哈希

$$
h_{g+1} = \operatorname{SHA256}\big(\operatorname{canonicalJSON}(\text{release\_id},g{+}1,\text{clauses},\text{revoked})\big)
$$

并**离线**构建同一快照上的 BM25 关键词索引 $\mathcal{I}_{kw}$ 与 64 维特征哈希余弦语义索引 $\mathcal{I}_{sem}$，随后以单次引用赋值把活跃 `VersionedSearchView` 从 $V_g$ 换为 $V_{g+1}$（读路径先取视图引用再查询，无锁读）。响应中每个命中均携带 $(g+1,h_{g+1})$，且 `keyword_generation == semantic_generation == generation`，故同一规程族的一次检索不可能混用两个世代的条文。失败批次仅写入 `rejection_log` 与 JSONL 审计日志，$V_g$、$g$ 与旧版检索结果保持不变；历史快照（含 `BASELINE`）可经 `release_id` / `generation` 只读检索，被废止原文可经 `get_revoked_clause` 审计。

## 3. 退化状态码与错误码表

| 错误/状态码 | 触发模块 | 含义 |
|---|---|---|
| `ERR_CROSS_TRADE_QUERY_BLOCKED` | M2 | 持证工种与查询意图存在跨工种越权冲突（如锅炉定检员索取 RT 底片评定细则） |
| `ERR_CREDENTIAL_EXPIRED` | M2 | 检验员证照有效期早于当前检验日期 `as_of_date` |
| `ERR_SUPERSEDE_CYCLE` | M3 | 规程替代边形成有向环或自环 |
| `ERR_EFFECTIVE_INTERVAL_OVERLAP` | M3 | 同规程族两个有效版本的 `[effective_from, effective_until)` 存在交集 |
| `NO_AUTHORIZED_ACTIVE_CLAUSES` | M4 | 经工种 ACL 与现行规程过滤后可用条文集合为空（安全防除零） |
| `ERR_OOD_QUERY_REJECTED` | M4 | 自由能超过阈值触发分布外拒识 |
| `ERR_REVOKED_STANDARD_CITATION` | M5 | 核对单引用了已废止或未生效的规程版本 |
| `ERR_UNAUTHORIZED_CLAUSE_CITATION` | M5 | 核对单引用了超出授权工种集合的条文 |
| `ERR_SPAN_GROUNDING_MISMATCH` | M5 | 引文切片字符或 UTF-8 字节偏移与条文原文不匹配 |
| `ERR_STALE_REVISION` | M6 | WAL `BEGIN IMMEDIATE` 乐观锁检测到过期 `expected_revision` |
| `ERR_RELEASE_INVALID_REQUEST` | M8 | 发布批次缺少 `release_id/family/new_standard_id/base_standard_id/effective_from` 等必填字段 |
| `ERR_RELEASE_INVALID_EFFECTIVE_DATE` | M8 | 批次生效日期不是 `YYYY-MM-DD` |
| `ERR_RELEASE_NO_CITABLE_CLAUSES` | M8 | 批次不含任何非空可引用原文（空稿件/纯空白/仅废止），拒绝发布且活跃版本不变 |
| `ERR_RELEASE_DUPLICATE_CHANGE` | M8 | 同一批次内同一 `clause_id` 出现多次变更 |
| `ERR_RELEASE_UNKNOWN_CHANGE_ACTION` | M8 | 变更动作不在 `ADDED/AMENDED/CARRIED_OVER/REVOKED` 及别名集合内 |
| `ERR_RELEASE_CLAUSE_NOT_FOUND` | M8 | `AMENDED/CARRIED_OVER` 目标条文在现行快照中不存在且未提供原文 |
| `ERR_RELEASE_UNKNOWN_CHECK_GROUP` | M8 | 批次引用了未注册且未内联定义的检查项条文组 |
| `ERR_RELEASE_CARRIED_TEXT_MISMATCH` | M8 | 标记为沿用的条文草稿原文与现行原文不一致（误改沿用条文） |
| `ERR_RELEASE_CARRIED_CLAUSE_DROPPED` | M8 | 合并后现行同族条文在未显式 `REVOKE` 的情况下消失（局部修订误删沿用条文） |
| `ERR_RELEASE_OLD_TEXT_NOT_REVOKED` | M8 | 修订换号替代旧条文但同批未废止旧条文，旧原文可能继续被引用 |
| `ERR_RELEASE_CO_REQUIRED_GROUP_INCOMPLETE` | M8 | 检查项同组必看条文在候选快照中缺失或不可引用（防止先发漏看同组条文） |
| `ERR_STALE_RELEASE_GENERATION` | M8 | 批次携带的 `expected_generation` 与当前活跃发布世代不一致 |
