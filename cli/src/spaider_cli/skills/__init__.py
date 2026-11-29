"""Packaged skill files shipped alongside the CLI.

These are read at install time by ``spaider mcp install`` and written to the
target MCP client's skill directory (e.g. ``~/.claude/skills/spaider/SKILL.md``).

Files in this directory are included in the wheel via the
``[tool.setuptools.package-data]`` block in ``pyproject.toml``.
"""
