"""Phase 2A：本地 PDF 抽取闭环（只做季报口径的十项字段）。"""
from __future__ import annotations

from .pipeline import Report, extract_report
from .spec import WANTS, Want, period_context

__all__ = ["Report", "extract_report", "WANTS", "Want", "period_context"]
