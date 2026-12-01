---
name: workspace-reports
description: Create downloadable HTML or Markdown reports and interactive report previews in the web workspace. Use when the user wants a report, chart, or preview artifact.
---

Save the requested artifact inside the current workspace. Preserve input files. Choose a name and format that fit the request.

For standalone HTML, a static template is available at `../../html_report.py` relative to this skill directory. Run it with Python, send a JSON object on standard input and write stdout to the desired HTML path. Resolve the script path against the skill directory and keep the working directory in the user's workspace.

    {"title":"Sales summary","summary":"Key findings","sections":[{"heading":"Analysis","text":"Interpretation","columns":["Region","Sales"],"rows":[["Seoul",12]]}],"sources":["Seoul/sales.json"]}

Use as many sections as needed. Summary, sources, section text and tables are optional. The template embeds its stylesheet for offline use. Custom HTML is also supported. The web preview renders static document text and tables and offers the original file for download.

For Markdown, save a .md file. For the interactive table or chart preview, save report.json in the workspace root with title, columns, rows, sources (input paths), and method. Use up to 50 columns and 5000 rows. An optional chart refers to existing columns, e.g. {"type":"bar","x":"Region","y":"Sales"}. Supported types are bar, line, scatter, pie, donut, histogram and box. Use finite JSON numbers for measured values and null for missing observations.

Write report content in the user's language unless they request another language.
