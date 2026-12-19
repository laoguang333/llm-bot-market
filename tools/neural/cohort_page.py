"""Render the companion report after editing results.md. Needs markdown-it-py."""

import html
import os
from pathlib import Path

from markdown_it import MarkdownIt
from retail_run import windows_build_budget

HOME = Path(__file__).resolve().parents[2] / "docs/retail-cohorts"
STYLE = """
:root{--ink:#192f3b;--dim:#58707b;--teal:#0e6c5c;--line:#dfe9e7}
*{box-sizing:border-box}
body{margin:0;background:#f1f5f4;color:var(--ink);font:16px/1.85 'Segoe UI','Microsoft YaHei UI',sans-serif}
a{color:var(--teal);text-underline-offset:4px}
a:hover{color:#00392d}
header{background:white;border-bottom:1px solid var(--line)}
.bar,main{width:min(1340px,95%);margin:auto;display:flex;gap:25px}
.bar{padding:12px 0;justify-content:space-between;align-items:center;flex-wrap:wrap;font-size:14px}
.bar a{font-weight:600;text-decoration:none}
.bar b{color:var(--dim);font-weight:500}
main{align-items:flex-start;margin:26px auto 72px}
aside{width:245px;flex:none;position:sticky;top:15px;max-height:96vh;overflow:auto}
nav{display:grid;gap:4px}
nav a{display:flex;align-items:baseline;gap:10px;padding:6px 10px;line-height:1.7;font-size:13px;text-decoration:none;border-radius:6px;color:#345560}
nav a span{color:var(--teal);font-size:11px;font-variant-numeric:tabular-nums;font-weight:700}
nav a:hover,nav a.active{background:#dceee9;color:#064b41}
article{flex:1;min-width:0;padding:32px clamp(18px,3vw,48px);border-radius:14px;background:white;box-shadow:0 1px 4px #183c3520}
h1,h2,h3{line-height:1.45;text-wrap:balance}
h1{font-size:32px;letter-spacing:.03em;margin:0}
h2{font-size:23px;margin:40px 0 14px;border-top:1px solid var(--line);padding-top:26px;scroll-margin-top:6px}
h3{color:var(--teal);font-size:18px;margin-top:28px}
p,li{margin:10px 0}
ul,ol{padding-left:1.65em}
h1+p{font-size:14px}
article strong{color:#0a5249}
article a{overflow-wrap:anywhere}
code{font:14px/1.7 Consolas,monospace;background:#eef5f3;padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}
pre{background:#17303b;color:#ebfaf6;border-radius:10px;padding:16px;overflow:auto}
pre code{background:none;color:inherit;padding:0}
.sheet{overflow:auto;margin:18px 0;border:1px solid var(--line);border-radius:9px}
table{width:100%;border-collapse:collapse;font-size:14px;line-height:1.5;font-variant-numeric:tabular-nums}
td,th{text-align:right;padding:10px 11px;white-space:nowrap}
th{background:#edf5f2;color:#244f4b;font-weight:600}
td{border-top:1px solid var(--line)}
td:first-child,th:first-child{text-align:left;color:#184f46;font-weight:600}
tr:nth-child(even){background:#f8faf9}
tbody tr:hover{background:#e4f4ee}
.explain td,.explain th{white-space:normal;text-align:left;min-width:120px;vertical-align:top}
.explain td:first-child{width:22%}
@media(max-width:980px){main{display:block}aside{width:100%;position:static;margin-bottom:18px;max-height:none}nav{grid-template-columns:1fr 1fr}body{font-size:15px}article{padding:22px}}
@media(max-width:560px){.bar{gap:5px}.bar b{display:none}nav a{padding:4px 5px;font-size:12px;gap:4px}article{padding:17px}h1{font-size:26px}h2{font-size:20px}td,th{font-size:13px}}
@media print{header,aside{display:none}main{display:block;width:auto}article{padding:0;box-shadow:none}body{background:white;font-size:12px}.sheet,pre{overflow:visible}pre{white-space:pre-wrap}td,th{font-size:10px;padding:5px 4px;white-space:normal}h2,h3{break-after:avoid}tr{break-inside:avoid}}
"""


def render():
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    tokens = md.parse((HOME / "results.md").read_text("utf8"))
    links = []
    for i, token in enumerate(tokens):
        if token.type == "heading_open" and token.tag == "h2":
            title = html.escape(tokens[i + 1].content)
            number = len(links) + 1
            token.attrSet("id", f"part-{number}")
            links.append(
                f'<a href="#part-{number}"><span>{number:02d}</span>{title}</a>'
            )
        if token.type == "table_open":
            n = next(
                j for j in range(i, len(tokens)) if tokens[j].type == "thead_close"
            )
            if sum(t.type == "th_open" for t in tokens[i:n]) <= 3:
                token.attrSet("class", "explain")
    article = md.renderer.render(tokens, md.options, {})
    article = article.replace("<table", '<div class="sheet"><table').replace(
        "</table>", "</table></div>"
    )
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>四周期交易实验 · 实验报告</title>
<style>{STYLE}</style>
</head>
<body>
<header><div class="bar"><a href="index.html">← 返回市场回放</a><b>四周期交易实验　/　研究记录</b><a href="results.md">Markdown 原稿 ↗</a></div></header>
<main>
<aside><nav aria-label="章节">{"".join(links)}</nav></aside>
<article>{article}</article>
</main>
<script>
const headings=Array.from(document.querySelectorAll("h2"));
const entries=document.querySelectorAll("nav a");
function active(){{
  let at=0;
  headings.forEach((h,i)=>{{if(h.getBoundingClientRect().top<90)at=i;}});
  entries.forEach((link,i)=>link.classList.toggle("active",i===at));
}}
window.addEventListener("scroll",active,{{passive:true}});
active();
</script>
</body>
</html>
"""
    (HOME / "results.html").write_text(page, encoding="utf8", newline="\n")


if __name__ == "__main__":
    if os.name == "nt":
        windows_build_budget()
    render()
