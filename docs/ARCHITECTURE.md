# 架构与核心设计 · valve_spec_query — 工业阀门公称通径别名查询改写与承压词典换版引擎

- **运行栈**：Python 3.11 标准库（CLI + HTTP JSON API + SQLite WAL）
- **核心机制**：通过显式字符 FSM 扫描保留 Unicode 原串偏移，Tarjan 强连通分量消环归并国标/美标阀门别名，利用 SQLite WAL + 乐观锁发布承压-温度降额词典版本，执行 Max-shifted LogSumExp/Softmax 温度校准与能量 OOD 拒识、超压禁代件拦截及长度归一化束搜索改写树生成，并借助配置哈希失效缓存与审计回放保障全链路一致。
- **业务场景**：管道工程师输入含全角、英寸、国标/美标混写的阀门检索词与工况温压，系统在最新生效承压词典约束下输出合规型号改写树及超压拦截单。

## 子系统与模块边界

| 子系统 | 核心职责 | 核心源码 | 单元测试 |
| --- | --- | --- | --- |
| 通径压力词法扫描 (`dn_pn_lexer`) | 扫描混合检索词并校验原文字符偏移 | `src/valve_spec_query/dn_pn_lexer/fsm_scanner.py` `src/valve_spec_query/dn_pn_lexer/contracts.py` `src/valve_spec_query/dn_pn_lexer/service.py` | `tests/test_dn_pn_lexer.py` |
| 法兰等价图映射 (`flange_canon_map`) | 解析国标/美标别名并检测循环依赖 | `src/valve_spec_query/flange_canon_map/tarjan_equiv.py` `src/valve_spec_query/flange_canon_map/contracts.py` `src/valve_spec_query/flange_canon_map/service.py` | `tests/test_flange_canon_map.py` |
| 承压词典仓储 (`pressure_dict_hub`) | 注册词典版本、插值温压降额并核验时间窗 | `src/valve_spec_query/pressure_dict_hub/edition_catalog.py` `src/valve_spec_query/pressure_dict_hub/contracts.py` `src/valve_spec_query/pressure_dict_hub/service.py` | `tests/test_pressure_dict_hub.py` |
| 超压禁代拦截 (`overpressure_blocker`) | 计算温压裕度、温度校准概率并拒识 OOD | `src/valve_spec_query/overpressure_blocker/safety_calibrator.py` `src/valve_spec_query/overpressure_blocker/contracts.py` `src/valve_spec_query/overpressure_blocker/service.py` | `tests/test_overpressure_blocker.py` |
| 束搜索改写树 (`valve_beam_rewriter`) | 生成约束改写树并按配置摘要失效缓存 | `src/valve_spec_query/valve_beam_rewriter/beam_decoder.py` `src/valve_spec_query/valve_beam_rewriter/contracts.py` `src/valve_spec_query/valve_beam_rewriter/service.py` | `tests/test_valve_beam_rewriter.py` |
| 词典换版门控 (`dict_edition_gate`) | 乐观锁推进版本状态并触发下游缓存清理 | `src/valve_spec_query/dict_edition_gate/optimistic_gate.py` `src/valve_spec_query/dict_edition_gate/contracts.py` `src/valve_spec_query/dict_edition_gate/service.py` | `tests/test_dict_edition_gate.py` |
| 改写审计台账 (`spec_rewrite_journal`) | 落账改写树与拦截单并执行跨版回放对账 | `src/valve_spec_query/spec_rewrite_journal/replay_auditor.py` `src/valve_spec_query/spec_rewrite_journal/contracts.py` `src/valve_spec_query/spec_rewrite_journal/service.py` | `tests/test_spec_rewrite_journal.py` |

## 关键工程约束与不变量

| 约束编号 | 边界场景与工程实现 | 实现位置 | 回归测试 |
| --- | --- | --- | --- |
| INV-01 | 别名规则 `PN20 -> Class150 -> 150LB -> PN20` 形成环：Tarjan SCC 检测强连通分量并按确定性权重破环或阻断 | `src/valve_spec_query/flange_canon_map/tarjan_equiv.py:41` | `tests/test_flange_canon_map.py::TestFlangeCanonMap::test_tarjan_detects_three_node_alias_cycle` |
| INV-02 | 同命名空间下两版词典 UTC 生效窗重叠：半开区间 `[effective_from, effective_to)` 交集检出并报错 | `src/valve_spec_query/pressure_dict_hub/edition_catalog.py:67` | `tests/test_pressure_dict_hub.py::TestPressureDictHub::test_overlapping_active_windows_flagged` |
| INV-03 | 并发换版或陈旧提交覆盖新生效版本：SQLite WAL 事务内 CAS `expected_lock_version` 校验，冲突返回 409 | `src/valve_spec_query/core/wal_vault.py:211` | `tests/test_dict_edition_gate.py::TestDictEditionGate::test_stale_lock_version_rejected_without_overwriting` |
| INV-04 | 极端对数几率 `±500` 直接计算 `exp`：Max-shifted `stable_logsumexp` 与 `stable_softmax` 平移缩放 | `src/valve_spec_query/overpressure_blocker/safety_calibrator.py:10` | `tests/test_overpressure_blocker.py::TestOverpressureBlocker::test_extreme_logits_logsumexp_and_softmax_precision` |
| INV-05 | 未校准过自信分类与未知噪声 OOD 高置信放行：网格拟合温度缩放降低 ECE 并用自由能阈值 `E(x) > tau` 拒识 | `src/valve_spec_query/overpressure_blocker/safety_calibrator.py:92` | `tests/test_overpressure_blocker.py::TestOverpressureBlocker::test_temperature_calibration_reduces_ece_and_rejects_ood` |
| INV-06 | Emoji、全角数字及组合变音符混排后切片错位：FSM 先在原文切出精确 `[start, end)` 再单段 NFKC 规整 | `src/valve_spec_query/dn_pn_lexer/fsm_scanner.py:113` | `tests/test_dn_pn_lexer.py::TestDnPnLexer::test_multibyte_emoji_and_combining_span_alignment` |
| INV-07 | 束搜索偏爱极短空句、陷入复读或产生非法槽位序列：Wu 长度归一化、n-gram 复读阻断与槽位转移掩码约束 | `src/valve_spec_query/valve_beam_rewriter/beam_decoder.py:78` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_beam_blocks_ngram_repetition_and_illegal_slot_transitions` |
| INV-08 | 词典换版或策略超参修改后仍命中旧缓存：`SHA-256(code_version, edition_id, dict_digest, policy_digest)` 绑定缓存键自动失效 | `src/valve_spec_query/valve_beam_rewriter/beam_decoder.py:55` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_cache_invalidated_when_policy_or_edition_changes` |
| INV-09 | 跨体系温压查表混用曲线：按 `(standard_code, pressure_class, material_grade)` 三元组隔离，缺组合返回 `None` 落 `UNKNOWN_PRESSURE_RATING`，不以别体系或 `MAT_WCB` 点补缺 | `src/valve_spec_query/pressure_dict_hub/edition_catalog.py:128` | `tests/test_pressure_dict_hub.py::TestPressureDictHub::test_missing_system_material_triple_returns_none_without_borrowing` |
| INV-10 | 跨标高温降额件被当等价件：默认按原因拦截 `CROSS_STANDARD_DOWNGRADE_BLOCKED`；策略放行时标 `cross_standard_downgrade`/`derating_ratio`/`ALLOWED_DOWNGRADED`，不无声放行 | `src/valve_spec_query/valve_beam_rewriter/service.py:255` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_cross_standard_downgrade_blocked_by_default_with_reason` |
| INV-11 | 多体系分支沿用命中顺序：先按 `standard_priority` 体系优先级，再按同优先级内长度归一化分排序 | `src/valve_spec_query/valve_beam_rewriter/service.py:342` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_branch_ordering_uses_standard_priority_before_score` |
| INV-12 | 校准拒识分支无声丢失：拒识候选落 `rejected_branches` 并在 WAL 记 `rejected_count`，改写/拦截/回放共用 `standard_system` 归属 | `src/valve_spec_query/valve_beam_rewriter/service.py:327` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_calibration_rejection_is_recorded_not_silently_dropped` |
