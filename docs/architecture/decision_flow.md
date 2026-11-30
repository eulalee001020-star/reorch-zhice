# ReOrch 决策架构

[返回项目首页](../../README.md) · [AI 应用能力文档](../portfolio/ai_application_capability.md)

```mermaid
flowchart TD
  Input["MES、ERP、CSV 或人工事件"] --> Intake["异常接入与数据检查"]
  Text["告警文本"] --> Parse["Agent 结构化建议"]
  Parse --> Review["人工核对事件字段"]
  Review --> Intake
  Intake --> Context["读取排程快照、编译恢复约束"]
  Supply["BOM、库存、在途和齐套时间"] --> Context
  Context --> Impact["顺延或队尾插单基准、影响分析"]
  Impact --> Solver["生成候选排程"]
  Solver --> Gate["独立约束校验与质量门"]
  Gate -->|可采纳| Rank["KPI 比较与证据解释"]
  Gate -->|受阻| Stop["返回阻断原因"]
  Rank --> Human["计划员确认或调整"]
  Human --> Record["决策记录与执行草案"]
  Record --> Feedback["案例复盘与待审核规则"]
```

## 模块和数据流

| 环节 | 输入与输出 | 代码入口 |
| --- | --- | --- |
| 接入 | 将 CSV、Odoo 和人工事件映射为 `Incident`、`ScheduleSnapshot` 等模型 | [adapters](../../app/adapters)、[incidents.py](../../app/api/incidents.py) |
| 确定恢复事实 | 保留基准排程，把停机、冻结、齐套和路线变化编译至派生快照。急单与返工绑定批准时的快照 ID | [recovery_flow.py](../../app/services/intake/recovery_flow.py)、[inserted_work.py](../../app/services/intake/inserted_work.py) |
| 生成候选 | 共享基准计算影响范围，结合交期与扰动生成候选。发运使用完工时间计算放行窗口，供并列比较 | [solver](../../app/services/solver)、[dispatch](../../app/services/dispatch) |
| 推荐 | 独立规则校验方案，按业务 KPI 评价。受控 Agent 组装带来源的解释和流程记录 | [recommendation](../../app/services/recommendation)、[agent_workflow.py](../../app/services/agent/agent_workflow.py) |
| 确认与复盘 | 人工确认，保存候选和决策关联。急单与返工确认时重验并保留为草案。反馈可生成待审核规则 | [confirmation.py](../../app/api/confirmation.py)、[evidence](../../app/services/evidence) |
| 持久化与验证 | PostgreSQL 存储完整栈业务状态。供应和发运使用 operational store，支持 SQLite、PostgreSQL 与备份恢复。CI 验证 API、前端构建、Compose 和隔离 Odoo 联调 | [storage](../../app/services/storage)、[CI 工作流](../../.github/workflows/ci.yml) |

完整工作台在 `frontend/`。`portfolio_site/` 是合成交互演示。服务层包的职责见 [服务目录](../../app/services/README.md)。

## 急单与返工事件合同

经批准的事件通过 `POST /api/v1/incidents` 提交。每个时间字段使用带时区的 ISO 8601 值。

| `incident_type` | 顶层 `resource_id` | `raw_payload` |
| --- | --- | --- |
| `rush_order` | 新工单编号 | `schedule_snapshot_id`、`approval_ref`、`product_name`、`due_date`、可选 `priority`（默认 5）、顺序排列的 `route` |
| `quality_rework` | 受影响工单编号 | `schedule_snapshot_id`、`approval_ref`、已完成的 `after_operation_id`、单个 `rework` 工序 |

每个工序包含 `operation_id`、`resource_id`、`duration_minutes`、`material_ready_at`。系统按这些字段锁定设备与开工下限。批准编号和齐套时间由计划或质量人员提供。返工插在指定源工序与其未开工的直接后继之间。急单的对照方案把新工单放到原计划队尾，重排候选可调整尚未开工的工作。

典型接口顺序为 **导入快照 → 创建事件 → 获取影响和策略 → 求解 → 推荐 → 确认 → 查询决策记录**。结构化事件也可进入 `POST /api/v1/agents/decision-flow`。样例请求和端到端调用见 [本地演示代码](../../app/services/validation/local_demo.py)。

## 深入阅读

- [恢复上下文与顺延基准](recovery_context.md)
- [物料侧计划](supply_planning.md)与[发运比较](dispatch_planning.md)
- [可行性恢复](feasibility_restoration.md)与[回写安全协议](../integration/writeback_safety_protocol.md)
