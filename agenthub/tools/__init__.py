"""工具包：导入即完成内置工具注册（注册表单例）。"""
from agenthub.tools import builtin as builtin  # noqa: F401
from agenthub.tools.registry import ToolContext, ToolError, ToolRegistry, registry, tool
from agenthub.tools.specs import ToolInvocation

__all__ = ["ToolContext", "ToolError", "ToolRegistry", "ToolInvocation", "registry", "tool", "builtin"]
