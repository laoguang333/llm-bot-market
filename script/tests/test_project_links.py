"""Local navigation, command examples and module paths in the maintained project."""

import ast
import os
import re
import unittest
from html.parser import HTMLParser
from importlib import import_module
from urllib.parse import unquote, urlsplit

from script import PROJECT_ROOT as ROOT


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        self.urls.extend(
            value for key, value in attrs if key in {"href", "src"} and value
        )


def pages():
    yield from (ROOT / "docs").rglob("*.md")
    for name in (
        "README.md",
        "AGENTS.md",
        "PRD.md",
        "script/README.md",
        "archive/README.md",
    ):
        yield ROOT / name


def module_exists(module):
    path = ROOT.joinpath(*module.split("."))
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


class ProjectLinks(unittest.TestCase):
    def check_link(self, source, url):
        ref = urlsplit(url.strip("<>"))
        if ref.scheme or ref.netloc or not ref.path:
            return
        location = (source.parent / unquote(ref.path)).resolve()
        self.assertTrue(
            location.is_relative_to(ROOT) and location.exists(), f"{source} -> {url}"
        )

    def test_markdown_navigation_and_commands(self):
        for doc in pages():
            with self.subTest(doc=doc):
                body = doc.read_text(encoding="utf-8-sig")
                for href in re.findall(r"\]\(([^)\n]+)\)", body):
                    self.check_link(doc, href)
                for module in re.findall(r"\bscript(?:\.[a-zA-Z_]\w*)+", body):
                    self.assertTrue(module_exists(module), f"{doc} -> {module}")
                if "archive" not in doc.parts:
                    self.assertNotRegex(body, r"(?:-m\s+tools\.|\btools[/\\]dividend_)")

    def test_offline_assets(self):
        for doc in (ROOT / "docs").rglob("*.html"):
            page = Page()
            page.feed(doc.read_text(encoding="utf-8-sig"))
            for ref in page.urls:
                self.check_link(doc, ref)

    def test_local_imports(self):
        for path in (ROOT / "script").rglob("*.py"):
            module = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            for node in ast.walk(module):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    continue
                for name in names:
                    self.assertFalse(
                        name.startswith(("tools.", "dividend_")) or name == "tools",
                        path,
                    )
                    if name.startswith("script."):
                        self.assertTrue(module_exists(name), f"{path} -> {name}")

    @unittest.skipUnless(
        os.environ.get("DIVIDEND_TEST_EXE"), "full research dependencies"
    )
    def test_research_modules_and_deferred_imports(self):
        # Some dependencies are only imported on a specific audit or plotting path.
        for path in (ROOT / "script").rglob("*.py"):
            relative = path.relative_to(ROOT)
            if path.name != "__init__.py" and "tests" not in relative.parts:
                import_module(".".join(relative.with_suffix("").parts))
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                    "script."
                ):
                    source = import_module(node.module)
                    for item in node.names:
                        self.assertTrue(
                            hasattr(source, item.name),
                            f"{path} -> {node.module}.{item.name}",
                        )
