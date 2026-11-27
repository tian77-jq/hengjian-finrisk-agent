"""允许 `python -m finrisk` 直接进内部 CLI（等价于 `python -m finrisk.cli`）。"""
from .cli import main

raise SystemExit(main())
