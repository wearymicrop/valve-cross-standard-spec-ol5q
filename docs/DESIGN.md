# 系统设计文档 · 工业阀门通径别名查询改写与承压词典换版（`valve_spec_query`）

## 1. 系统定位与架构概览

- 领域：AI/ML - 搜索与推荐
- 核心机制：通过显式字符 FSM 扫描保留 Unicode 原串偏移，Tarjan 强连通分量消环归并国标/美标阀门别名，利用 SQLite WAL + 乐观锁发布承压-温度降额词典版本，执行 Max-shifted LogSumExp/Softmax 温度校准与能量 OOD 拒识、超压禁代件拦截及长度归一化束搜索改写树生成，并借助配置哈希失效缓存与审计回放保障全链路一致。
- 使用者与场景：管道工程师输入含全角、英寸、国标/美标混写的阀门检索词与工况温压，系统在最新生效承压词典约束下输出合规型号改写树及超压拦截单。
- **业务对象与输出**：对象：管道工程师阀门通径压力简写检索词与国标美标承压词典；结果：规范化阀门公称型号改写树与超压禁代件拦截单
- **运行与存储基线**：零第三方运行时依赖；持久化采用本地 SQLite WAL 事务与原子 JSON 快照写入，支持只读目录挂载下自动回退临时运行目录。

## 2. 子系统职责与模块边界

各功能子系统采用物理子包隔离，仅通过公开契约（`contracts.py` / `service.py` / `__init__.py`）交互，模块依赖保持严格有向无环图（DAG）。

| 子系统 | 核心职责 | 调用入口 | 关键源码 | 对应测试 |
| --- | --- | --- | --- | --- |
| 通径压力词法扫描 (`dn_pn_lexer`) | 扫描混合检索词并校验原文字符偏移 | `POST /api/lex` | `src/valve_spec_query/dn_pn_lexer/fsm_scanner.py` `src/valve_spec_query/dn_pn_lexer/contracts.py` `src/valve_spec_query/dn_pn_lexer/service.py` | `tests/test_dn_pn_lexer.py` |
| 法兰等价图映射 (`flange_canon_map`) | 解析国标/美标别名并检测循环依赖 | `POST /api/canon/resolve` | `src/valve_spec_query/flange_canon_map/tarjan_equiv.py` `src/valve_spec_query/flange_canon_map/contracts.py` `src/valve_spec_query/flange_canon_map/service.py` | `tests/test_flange_canon_map.py` |
| 承压词典仓储 (`pressure_dict_hub`) | 注册词典版本、插值温压降额并核验时间窗 | `GET /api/editions` | `src/valve_spec_query/pressure_dict_hub/edition_catalog.py` `src/valve_spec_query/pressure_dict_hub/contracts.py` `src/valve_spec_query/pressure_dict_hub/service.py` | `tests/test_pressure_dict_hub.py` |
| 超压禁代拦截 (`overpressure_blocker`) | 计算温压裕度、温度校准概率并拒识 OOD | `POST /api/rewrite` | `src/valve_spec_query/overpressure_blocker/safety_calibrator.py` `src/valve_spec_query/overpressure_blocker/contracts.py` `src/valve_spec_query/overpressure_blocker/service.py` | `tests/test_overpressure_blocker.py` |
| 束搜索改写树 (`valve_beam_rewriter`) | 生成约束改写树并按配置摘要失效缓存 | `POST /api/rewrite` | `src/valve_spec_query/valve_beam_rewriter/beam_decoder.py` `src/valve_spec_query/valve_beam_rewriter/contracts.py` `src/valve_spec_query/valve_beam_rewriter/service.py` | `tests/test_valve_beam_rewriter.py` |
| 词典换版门控 (`dict_edition_gate`) | 乐观锁推进版本状态并触发下游缓存清理 | `POST /api/editions/{id}/promote` | `src/valve_spec_query/dict_edition_gate/optimistic_gate.py` `src/valve_spec_query/dict_edition_gate/contracts.py` `src/valve_spec_query/dict_edition_gate/service.py` | `tests/test_dict_edition_gate.py` |
| 改写审计台账 (`spec_rewrite_journal`) | 落账改写树与拦截单并执行跨版回放对账 | `POST /api/journal/{id}/replay` | `src/valve_spec_query/spec_rewrite_journal/replay_auditor.py` `src/valve_spec_query/spec_rewrite_journal/contracts.py` `src/valve_spec_query/spec_rewrite_journal/service.py` | `tests/test_spec_rewrite_journal.py` |

## 3. 边界条件与可靠性设计

下表汇总系统在数值计算、时间窗口、并发版本、数据隔离及状态同步等关键边界上的工程保护策略：

| 边界场景 | 异常风险与背景 | 工程实现方案 | 代码位置 | 验证测试 |
| --- | --- | --- | --- | --- |
| 同义图与依赖环路检测 | 别名规则 `PN20 -> Class150 -> 150LB -> PN20` 形成环；直觉处理易导致：递归或拓扑展开死循环/栈溢出 | Tarjan SCC 检测强连通分量并按确定性权重破环或阻断 | `src/valve_spec_query/flange_canon_map/tarjan_equiv.py:41` | `tests/test_flange_canon_map.py::TestFlangeCanonMap::test_tarjan_detects_three_node_alias_cycle` |
| 版本生效时间窗重叠控制 | 同命名空间下两版词典 UTC 生效窗重叠；直觉处理易导致：视查询顺序随机命中某版词典 | 半开区间 `[effective_from, effective_to)` 交集检出并报错 | `src/valve_spec_query/pressure_dict_hub/edition_catalog.py:67` | `tests/test_pressure_dict_hub.py::TestPressureDictHub::test_overlapping_active_windows_flagged` |
| 并发更新乐观锁冲突拦截 | 并发换版或陈旧提交覆盖新生效版本；直觉处理易导致：后写无条件覆盖导致版本回退 | SQLite WAL 事务内 CAS `expected_lock_version` 校验，冲突返回 409 | `src/valve_spec_query/core/wal_vault.py:211` | `tests/test_dict_edition_gate.py::TestDictEditionGate::test_stale_lock_version_rejected_without_overwriting` |
| 极端得分数值溢出稳定性 | 极端对数几率 `±500` 直接计算 `exp`；直觉处理易导致：产生 `inf`/`nan` 或下溢全零 | Max-shifted `stable_logsumexp` 与 `stable_softmax` 平移缩放 | `src/valve_spec_query/overpressure_blocker/safety_calibrator.py:10` | `tests/test_overpressure_blocker.py::TestOverpressureBlocker::test_extreme_logits_logsumexp_and_softmax_precision` |
| 置信度校准与分布外拒识 | 未校准过自信分类与未知噪声 OOD 高置信放行；直觉处理易导致：对分布外杂乱输入给高置信度通过 | 网格拟合温度缩放降低 ECE 并用自由能阈值 `E(x) > tau` 拒识 | `src/valve_spec_query/overpressure_blocker/safety_calibrator.py:92` | `tests/test_overpressure_blocker.py::TestOverpressureBlocker::test_temperature_calibration_reduces_ece_and_rejects_ood` |
| 多字节混排与偏移映射保真 | Emoji、全角数字及组合变音符混排后切片错位；直觉处理易导致：NFKC 后直接拿新索引切原串发生偏位 | FSM 先在原文切出精确 `[start, end)` 再单段 NFKC 规整 | `src/valve_spec_query/dn_pn_lexer/fsm_scanner.py:113` | `tests/test_dn_pn_lexer.py::TestDnPnLexer::test_multibyte_emoji_and_combining_span_alignment` |
| 束搜索预算与合法序列约束 | 束搜索偏爱极短空句、陷入复读或产生非法槽位序列；直觉处理易导致：输出空分支或 `PRESSURE -> PRESSURE` 重复 | Wu 长度归一化、n-gram 复读阻断与槽位转移掩码约束 | `src/valve_spec_query/valve_beam_rewriter/beam_decoder.py:78` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_beam_blocks_ngram_repetition_and_illegal_slot_transitions` |
| 版本与参数变更缓存自动失效 | 词典换版或策略超参修改后仍命中旧缓存；直觉处理易导致：继续返回旧版放行的超压规格 | `SHA-256(code_version, edition_id, dict_digest, policy_digest)` 绑定缓存键自动失效 | `src/valve_spec_query/valve_beam_rewriter/beam_decoder.py:55` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_cache_invalidated_when_policy_or_edition_changes` |
| 跨体系温压取数混用曲线 | 按压力档/材质查表却忽略 `standard_code`，导致 `PN20` 借用 `ASME Class150` 或缺失合金借用 `MAT_WCB` 基准点；直觉处理易导致：以别体系点补缺而放大承压 | 严格按 `(standard_code, pressure_class, material_grade)` 三元组分桶，缺失即返回 `None` 并落 `UNKNOWN_PRESSURE_RATING` 拦截 | `src/valve_spec_query/pressure_dict_hub/edition_catalog.py:128` | `tests/test_pressure_dict_hub.py::TestPressureDictHub::test_missing_system_material_triple_returns_none_without_borrowing` |
| 跨标降额件被当等价件 | 跨标高温许用压力低于源标但够工况：严守会漏件，放宽又怕降额件被当等价件；直觉处理易导致：分支无声放行或无声丢弃 | 默认生成 `CROSS_STANDARD_DOWNGRADE_BLOCKED` 拦截记录；策略放行时保留并标 `cross_standard_downgrade`、`derating_ratio`、`ALLOWED_DOWNGRADED` | `src/valve_spec_query/valve_beam_rewriter/service.py:255` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_cross_standard_downgrade_blocked_by_default_with_reason` |
| 多体系分支排序错用命中顺序 | 多体系候选沿用束搜索命中顺序；直觉处理易导致：体系优先级失效、低分体系分支压过主体系 | 先按 `standard_priority` 体系优先级，再按同优先级内长度归一化分排序 | `src/valve_spec_query/valve_beam_rewriter/service.py:342` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_branch_ordering_uses_standard_priority_before_score` |
| 校准拒识分支无声丢失 | OOD/低置信候选因无拦截单被静默丢弃；直觉处理易导致：审计账本缺失决策与体系归属 | 拒识候选落 `rejected_branches`（含 `reason_code` 与体系归属），WAL 记录 `rejected_count` | `src/valve_spec_query/valve_beam_rewriter/service.py:327` | `tests/test_valve_beam_rewriter.py::TestValveBeamRewriter::test_calibration_rejection_is_recorded_not_silently_dropped` |

## 4. 核心不变式与一致性约束

- 数值精度不变量：`stable_logsumexp` 与 `stable_softmax` 在 `±500` 极端输入下相对 50 位 `Decimal` 基线误差 `< 1e-6`，概率和严格为 `1.0`。
- 版本与安全不变量：任何时候同一命名空间至多存在一个 `ACTIVE` 词典版本，且不允许允许压力低于操作压力的候选分支绕过 `overpressure_blocks` 落入有效改写树。
- 体系隔离不变量：温压查表按 `(standard_code, pressure_class, material_grade)` 隔离，缺失组合不得以其他体系或他材质点补缺。
- 存证不变量：改写、拦截与回放共用 `standard_system` / `source_standard_system` 归属；任何被拦截或拒识的候选分支都必须留有原因记录，不得无声放行或无声丢弃。

## 5. 运行边界与非目标范围

- 当前承压-温度曲线以标准碳钢/奥氏体不锈钢典型锚点为内置样本，特种高温合金蠕变修正曲线需通过词典注册接口补充导入。
