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
```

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
