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
| `OOD_SPEC_REJECTED` | 未知/噪声检索词自由能超出 OOD 阈值 |
| `LOW_CONFIDENCE_REJECTED` | 温度校准后最大置信度低于阈值 |
