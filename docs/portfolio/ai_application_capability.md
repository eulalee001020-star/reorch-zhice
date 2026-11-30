# ReOrch 智策 · AI 应用能力说明

[项目首页](../../README.md) · [系统架构](../architecture/decision_flow.md) · [在线交互演示](https://reorch-zhice-portfolio.eula-lee001020.chatgpt.site)

## 场景与设计

制造异常发生后，计划员要尽快回答三个问题：影响哪些交付、现在有哪些可执行方案、谁批准下一步。ReOrch 把原计划、异常事件和物料状态汇成一份可追溯的决策输入。系统提供基准方案和恢复候选，计划员可比较交付变化、排程扰动及关联证据。

设计上的核心取舍是把语言任务和排程责任分开。语言模型处理非结构化描述、反馈和证据表达。CP-SAT 等求解方法与独立约束校验负责候选方案；关键业务字段来自快照或明示批准。人工确认形成决策记录。

## 能力与可核验证据

| 能力 | ReOrch 的做法 | 核验入口 |
| --- | --- | --- |
| 从业务问题定义 AI 任务 | 将制造异常拆成识别、影响分析、候选生成、比较、确认与复盘 | [决策工作台 PRD](../product/prd_decision_workbench.md) |
| 设计受控 Agent | 异常理解、规则候选与复盘反馈使用结构化输出。工作流记录模型是否被调用、来源、耗时、token 和降级原因。模型输出缺少证据或超时时走兜底路径 | [Agent 工作流](../../app/services/agent/agent_workflow.py)、[评测与 Guardrail 用例](evaluation_guardrail_cases.md) |
| 把规则和优化接入流程 | 将设备日历、齐套时间、历史冻结和工艺先后编译进同一求解路径，再独立校验。急单比较队尾插单与主动重排，返工绑定已完成工序和未开工后继 | [架构与事件合同](../architecture/decision_flow.md)、[端到端测试](../../app/tests/test_local_demo.py) |
| 保留确认与复盘证据 | 记录快照、候选、评分、所选方案和确认人。将覆盖理由转成待审核反馈，再进入规则回放 | [个人贡献](personal_contribution.md)、[质量门与证据](trust_quality_gate.md) |
| 验证集成和可复现性 | 以合成数据走通四类异常，验证持久化、Odoo 18 沙箱读写与恢复，并保留失败样本 | [Odoo 联调](../integration/odoo_sandbox_validation.md)、[失败样本库](../validation/failure_case_library.md)、[CI](https://github.com/eulalee001020-star/reorch-zhice/actions) |

## 可复现演示

```bash
uv sync --locked --extra dev
uv run python tools/run_local_demo.py --scenario all
uv run python tools/run_agent_eval.py
```

第一个脚本输出影响、候选比较、约束检查和决策记录。第二个脚本评测确定性异常解析的固定样本。本次固定留出集完全匹配 10/12，资源和时长字段各匹配 12/12，仍有两条异常类型判错。另有可配置模型的 [Agent 离线评测](../validation/llm_agent_offline_eval.md)，默认运行走确定性兜底，公开结果以评测命令的实际输出为准。

## 评审边界

公开证据覆盖原型、代码、自动化测试、合成回放和隔离实例联调。真实客户生产上线、模型带来的业务增量及现场 ROI 仍待验证。发运结果供比较，距离和车速采用简化模型。供应商缓冲的合成留出样本只覆盖 3/5，真实供应参数需要新的企业样本校准。
