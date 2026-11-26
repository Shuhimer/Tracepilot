---
name: workspace-reports
description: Create downloadable HTML or Markdown reports and interactive report previews in the web workspace. Use when the user wants a report, chart, or preview artifact.
---

Save the requested artifact inside the current workspace. Preserve input files. Choose a name and format that fit the request.

For standalone HTML, a static template is available at `../../html_report.py` relative to this skill directory. Run it with Python, send a JSON object on standard input and write stdout to the desired HTML path. Resolve the script path against the skill directory and keep the working directory in the user's workspace.

    {"title":"매출 요약","summary":"핵심 결과","sections":[{"heading":"분석 결과","text":"해석","columns":["지역","매출"],"rows":[["서울",12]]}],"sources":["서울/sales.json"]}

Use as many sections as needed. Summary, sources, section text and tables are optional. The template embeds its stylesheet for offline use. Custom HTML is also supported. The web preview renders static document text and tables and offers the original file for download.

For Markdown, save a .md file. For the interactive table or chart preview, save report.json in the workspace root with title, columns, rows, sources (input paths), and method. Use up to 50 columns and 5000 rows. An optional chart refers to existing columns, e.g. {"type":"bar","x":"지역","y":"매출"}. Supported types are bar, line, scatter, pie, donut, histogram and box. Use JSON numbers for measured values.
