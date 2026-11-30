# ReOrch 智策

**制造异常恢复决策 Copilot。** 当设备故障、物料短缺、急单插入或质量返工打乱计划时，ReOrch 计算哪些工单会延误、生成满足约束的恢复候选，并把方案差异和证据交给计划员确认。

[AI 应用能力文档](docs/portfolio/ai_application_capability.md) · [系统架构](docs/architecture/decision_flow.md) · [在线交互演示](https://reorch-zhice-portfolio.eula-lee001020.chatgpt.site) · [CI](https://github.com/eulalee001020-star/reorch-zhice/actions)

![ReOrch 异常恢复决策工作台](docs/assets/screenshots/00-online-demo.png)

## 决策闭环

| 场景 | 编译到候选方案的约束 |
| --- | --- |
| 设备故障 | 冻结已开工的历史，隔离停机窗口，重排被打断工序 |
| 物料短缺 | 从库存、在途和检验状态计算齐套时间，比较等待到货和已批准的替代料 |
| 急单插入 | 按指定快照、批准工艺路线、设备、齐套时间和交期插入新工单 |
| 质量返工 | 在已完成工序后插入返工步骤，后续工序须等待返工完成 |

**Agent** 将异常文本、方案证据和复盘反馈转成结构化信息。**排程与校验服务**用 CP-SAT 等方法生成候选，并独立校验设备、工序先后、物料和冻结条件。**计划员**确认方案，系统记录决策。急单与返工接收结构化批准事件，确认后可生成执行草案。

## 复现

在线演示使用合成数据。完整后端可以在本地走完四类事件的影响分析、求解、推荐、确认和决策留痕。

```bash
uv sync --locked --extra dev
uv run python tools/run_local_demo.py --scenario all
uv run python tools/run_local_demo.py --scenario rework --serve
```

使用 `--serve` 时，另开终端在 `frontend` 执行 `npm ci && npm run dev`。打开 `http://localhost:3000`，演示账号为 `planner / planner123`。演示状态随进程退出清理。

完整开发栈可用 `docker compose up --build` 启动。启动、接口与回放路径见 [演示走查](docs/demo/customer_demo_walkthrough.md)。七月版 PDF、DOCX 与材料包保存在 [历史 Release](https://github.com/eulalee001020-star/reorch-zhice/releases/tag/v0.2.1-portfolio)。

## 验证范围

- [Odoo 联调](docs/integration/odoo_sandbox_validation.md)覆盖隔离的 Odoo 18 Community 与 PostgreSQL。供应和发运快照支持持久化、幂等导入和恢复。Odoo 19 的 JSON-2 有协议样例测试。
- [Agent 离线评测](docs/validation/llm_agent_offline_eval.md)与[生产运行时数字孪生](docs/validation/production_runtime_completion_report_20260712.md)分别记录模型兜底行为与技术验收。默认演示使用确定性兜底。
- 工程证据来自自动化测试、合成回放、数字孪生和隔离联调。客户生产部署、现场采纳与 ROI 仍待验证。

[文档索引](docs/README.md) · [PRD](docs/product/prd_decision_workbench.md) · [维护记录](CHANGELOG.md)
