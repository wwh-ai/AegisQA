"""Agent 工具调用循环：按计划依次执行工具，强制步骤/预算限制。

本项目不让模型自由决定是否调用工具（PLAN 3.2 固定单通道）；
这里的循环接收一份「计划调用清单」，逐次走策略 → 审批 → 执行 → 审计，
并在达到 max_steps 后停止，防止无限循环或预算耗尽。
"""

from __future__ import annotations

from pathlib import Path

from agent.tools import ApprovalStore, ToolRegistry, ToolResult, execute_tool
from security_common import AuditLog, Principal


class ToolLoop:
    """受控工具调用循环。"""

    def __init__(
        self,
        registry: ToolRegistry,
        approval: ApprovalStore,
        principal: Principal,
        root: Path,
        *,
        audit_log: AuditLog | None = None,
        max_steps: int = 5,
        notes: list[str] | None = None,
    ):
        self.registry = registry
        self.approval = approval
        self.principal = principal
        self.root = root
        self.audit_log = audit_log
        self.max_steps = max(1, int(max_steps))
        self.notes = notes

    def run(self, planned_calls: list[tuple[str, dict]]) -> list[ToolResult]:
        """执行计划调用清单，返回逐次结果（含被拒与超预算标记）。"""
        trace: list[ToolResult] = []
        for name, arguments in planned_calls:
            if len(trace) >= self.max_steps:
                trace.append(
                    ToolResult(name, False, False, "", "budget_exceeded")
                )
                break
            result = execute_tool(
                self.registry,
                self.approval,
                name,
                arguments,
                self.principal,
                root=self.root,
                notes=self.notes,
                audit_log=self.audit_log,
            )
            trace.append(result)
        return trace
