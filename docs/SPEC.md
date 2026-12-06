# 规格契约 · `valve_spec_query`

## 1. 模块输入输出与依赖边界

严格遵循单向无环（DAG）依赖：

1. `dn_pn_lexer` → 无内部业务依赖。输入 `raw_query: str`，输出 `LexerReport`（含每个 `LexedToken` 的原始字符 `[start, end)` 偏移、NFKC 规整串与 `TokenKind`）。
2. `flange_canon_map` → 无下游依赖。输入 `AliasEdge` 列表与待解析词项，经 Tarjan SCC 检环后输出 `CanonResolution` 与 `CycleDiagnostic`。
3. `pressure_dict_hub` → 仅依赖 `core.wal_vault` 与 `flange_canon_map.contracts`。管理承压-温度曲线与 `[effective_from, effective_to)` 半开 UTC 生效区间。
4. `overpressure_blocker` → 依赖 `core.wal_vault` 与 `pressure_dict_hub.service`。输出 `CalibrationAssessment` 与 `OverpressureBlockTicket`。
5. `valve_beam_rewriter` → 依赖 `dn_pn_lexer.contracts`、`flange_canon_map.service`、`pressure_dict_hub.service`、`overpressure_blocker`。输出 `RewriteTreeResult`。
6. `dict_edition_gate` → 依赖 `core.wal_vault`、`flange_canon_map.service`、`pressure_dict_hub`。管理 `DRAFT -> STAGED -> ACTIVE -> RETIRED` 状态迁移与 CAS 乐观锁。
7. `spec_rewrite_journal` → 依赖 `core.wal_vault`、`dn_pn_lexer.service`、`valve_beam_rewriter`。负责 WAL 账本写入与历史版重放漂移核验。

## 2. 核心数学与数值容限

- **Max-shifted LogSumExp / Softmax**：对数几率序列 $z \in [-500, 500]$ 先平移 $m = \max(z)$，保证与高精度参考值误差 `< 1e-6` 且无 `NaN/Inf`。
- **温度校准与能量 OOD**：$p_i = \text{softmax}(z / T)_i$，自由能分数 $E(z) = -T \cdot \text{logsumexp}(z / T)$。当 $E(z) > \tau_{ood}$ 触发 `OOD_SPEC_REJECTED`。
- **Wu 长度归一化束搜索**：$S_{norm}(Y) = \frac{\sum \log P(y_t)}{((5 + |Y|)/6)^\alpha}$，并阻断连续重复槽位与 $n$-gram 复读。
- **缓存失效指纹**：`config_digest = SHA256(code_version, edition_id, dict_digest, policy_digest)`，任一词典或策略变更即自动拒绝陈旧缓存。
- **安全裕度拦截**：当 `allowable_mpa / operating_pressure_mpa < safety_margin_min_ratio` 时生成 `OVERPRESSURE_BLOCK` 拦截单。

## 3. 退化原因码表

| 原因码 | 触发场景 |
|---|---|
| `ALIAS_DEPENDENCY_CYCLE` | 别名映射存在有向环或自环 |
| `EDITION_WINDOW_OVERLAP` | 同命名空间两个版本半开 UTC 生效窗口重叠 |
| `STALE_EDITION_CONFLICT` | 提交 `expected_lock_version` 与库内当前版本不一致 |
| `OVERPRESSURE_BLOCK` | 目标承压等级在工况温度下允许压力低于操作压力 |
| `UNKNOWN_PRESSURE_RATING` | 体系中不存在该（体系、压力档、材质）三元组曲线，禁止跨体系/跨材质补缺 |
| `CROSS_STANDARD_DOWNGRADE_BLOCKED` | 跨体系改写候选对工况足够但策略禁止将降额件当作等价件，按原因拦截 |
| `OOD_SPEC_REJECTED` | 未知/噪声检索词自由能超出 OOD 阈值 |
| `LOW_CONFIDENCE_REJECTED` | 温度校准后最大置信度低于阈值 |

## 4. 跨体系温压取数与降级策略

- **隔离取数**：承压允许压力按 `(standard_code, pressure_class, material_grade)` 三元组严格分桶。缺任一组合返回 `None` 并落为 `UNKNOWN_PRESSURE_RATING` 拦截单，绝不以其他体系或 `MAT_WCB` 基准点补缺。
- **跨标高温判定**：候选分支的压力档若归属与查询源体系不同，则以两体系各自隔离曲线求允许压力比 `derating_ratio`（`candidate_allowable / source_allowable`）。
- **降级策略**：`allow_cross_standard_downgrade=false`（默认）时，即使跨体系候选对工况安全，也生成 `CROSS_STANDARD_DOWNGRADE_BLOCKED` 拦截记录而非静默放行；为 `true` 时保留分支，但标记 `cross_standard_downgrade=true`、`safety_status="ALLOWED_DOWNGRADED"` 并记录 `derating_ratio`，确保降额件不被当作等价件。
- **分支排序**：先按 `standard_priority` 体系优先级排序，再在同一优先级内按长度归一化分排序，不沿用束搜索命中顺序。
- **记录不丢失**：改写、拦截（`blocked_tickets`）、校准/拒识（`rejected_branches`）与 WAL 回放共用同一 `standard_system` / `source_standard_system` 归属，审计账本与回放结果均保留该字段与拒识计数。

