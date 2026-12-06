> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# valve_spec_query — 工业阀门公称通径别名查询改写与承压词典换版引擎

面向工业管道工程师与阀门检索系统的纯 Python 3.11 标准库后端服务：将通径/压力简写混合检索词（如 `＂ＤＮ５０＂ 闸阀 Class150 突面`、`2" PN16 RF`）扫描为字符偏移精确对齐的词法单元，完成国标（GB/T、HG/T）与美标（ASME、API）别名图消环归并，结合 SQLite WAL 持久化承压词典版本进行温压降额插值、超压禁代件硬拦截、温度校准与 OOD 拒识，并生成长度归一化束搜索改写树与审计回放账本。

## 目录结构

- `src/valve_spec_query/core/wal_vault.py`：`sqlite3.Row` 字典工厂 WAL 存储与乐观锁事务控制
- `src/valve_spec_query/dn_pn_lexer/`：显式字符 FSM 扫描器与 Unicode/NFKC 原串 `[start, end)` 偏移对齐
- `src/valve_spec_query/flange_canon_map/`：国标/美标等价图与 Tarjan 强连通分量环路检测打破
- `src/valve_spec_query/pressure_dict_hub/`：承压-温度降额词典仓储、按 `(体系, 压力档, 材质)` 隔离的分段线性插值与半开 UTC 生效窗仲裁
- `src/valve_spec_query/overpressure_blocker/`：Max-shifted LogSumExp/Softmax 稳定校准、能量 OOD 拒识与超压禁代件拦截（拦截单携带体系归属与降额比）
- `src/valve_spec_query/valve_beam_rewriter/`：长度惩罚 + n-gram 阻断 + 槽位语法掩码束搜索、体系优先级排序、跨标降级策略与 SHA-256 配置指纹缓存失效
- `src/valve_spec_query/dict_edition_gate/`：承压词典版本发布状态机与乐观锁门控
- `src/valve_spec_query/spec_rewrite_journal/`：改写树、超压拦截单与拒识分支 WAL 落账、历史版本回放与漂移核验（保留体系归属）
- `src/valve_spec_query/cli.py`：`demo`、`degraded`、`rewrite`、`replay` 命令行子命令
- `src/valve_spec_query/server.py`：基于 `ThreadingHTTPServer` 与正则分发表的 JSON HTTP 服务（端口 `18401`）

## 快速运行

```bash
# 运行全部单元测试（Python 3.11 纯标准库）
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行标准演示与退化场景 CLI
PYTHONPATH=src python3 -m valve_spec_query.cli demo
PYTHONPATH=src python3 -m valve_spec_query.cli degraded

# 启动 HTTP 服务
PYTHONPATH=src python3 -m valve_spec_query.server --host 127.0.0.1 --port 18401
```
