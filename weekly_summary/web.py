import argparse
import io
import html
import json
import mimetypes
from pathlib import Path
import re
import sqlite3
from email.message import EmailMessage

from flask import Flask, abort, render_template_string, request, send_file, send_from_directory, url_for
from markdown import markdown

from .config import load_config, load_dotenv_file
from .output import render_markdown
from .regeneration import load_report_for_run, regenerate_section, save_report_for_run, section_definitions
from .storage import get_jira_api_responses, get_run, list_runs

IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_-]+$")

def _safe_identifier(name: str) -> str:
    value = str(name or "").strip()
    if not IDENTIFIER_RE.match(value):
        raise RuntimeError(f"Invalid identifier: {name}")
    return value


def _sqlite_tables(db_path: Path):
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    return [str(row[0]) for row in rows]


def _sqlite_preview(db_path: Path, table_name: str, limit: int = 50):
    table = _safe_identifier(table_name)
    safe_limit = max(1, min(int(limit), 200))
    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(f"SELECT * FROM {table} LIMIT {safe_limit}").fetchall()
    data = [dict(row) for row in rows]
    columns = list(data[0].keys()) if data else []
    return columns, data


def _databricks_tables(databricks_cfg: dict):
    if not bool(databricks_cfg.get("enabled", False)):
        return []
    from databricks import sql

    catalog = _safe_identifier(databricks_cfg.get("catalog", ""))
    schema = _safe_identifier(databricks_cfg.get("schema", ""))
    with sql.connect(
        server_hostname=str(databricks_cfg.get("host", "")).strip(),
        http_path=str(databricks_cfg.get("http_path", "")).strip(),
        access_token=str(databricks_cfg.get("token", "")).strip(),
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"SHOW TABLES IN `{catalog}`.`{schema}`")
            rows = cursor.fetchall()
    names = []
    for row in rows:
        if isinstance(row, (tuple, list)) and row:
            names.append(str(row[-1]))
        else:
            names.append(str(row))
    return sorted(set(names))


def _databricks_preview(databricks_cfg: dict, table_name: str, limit: int = 50):
    from databricks import sql

    catalog = _safe_identifier(databricks_cfg.get("catalog", ""))
    schema = _safe_identifier(databricks_cfg.get("schema", ""))
    table = _safe_identifier(table_name)
    safe_limit = max(1, min(int(limit), 200))

    with sql.connect(
        server_hostname=str(databricks_cfg.get("host", "")).strip(),
        http_path=str(databricks_cfg.get("http_path", "")).strip(),
        access_token=str(databricks_cfg.get("token", "")).strip(),
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT * FROM `{catalog}`.`{schema}`.`{table}` LIMIT {safe_limit}")
            rows = cursor.fetchall()
            columns = [col[0] for col in (cursor.description or [])]

    data = [list(row) if isinstance(row, (tuple, list)) else [row] for row in rows]
    if columns and data:
        dict_rows = [dict(zip(columns, row_values)) for row_values in data]
    else:
        dict_rows = []
    return columns, dict_rows


def _load_section_prompt_sources(config: dict, section_key: str):
    prompts_cfg = config.get("prompts", {})
    prompt_dir = Path(prompts_cfg.get("dir", "./prompts"))
    section_meta = section_definitions()[section_key]
    sources = {}
    for template_key in section_meta["template_keys"]:
        template_name = prompts_cfg.get(template_key, f"{template_key}.j2")
        template_path = prompt_dir / template_name
        if not template_path.exists():
            raise RuntimeError(f"Prompt template not found: {template_path}")
        sources[template_key] = {
            "path": template_path,
            "filename": template_name,
            "content": template_path.read_text(encoding="utf-8"),
        }
    return sources


def _section_preview(report: dict, section_key: str) -> str:
    if section_key == "executive_summary":
        return report.get("executive_summary", "")
    if section_key == "individual_summaries":
        payload = {
            member_id: {
                "member_name": data.get("member_name"),
                "ticket_count": data.get("ticket_count"),
                "summary": data.get("summary", "")[:1200],
            }
            for member_id, data in report.get("member_summaries", {}).items()
        }
        return json.dumps(payload, indent=2)
    sample_rows = report.get("detailed_ticket_rows", [])[:10]
    return json.dumps(sample_rows, indent=2)


def _build_outlook_eml(run: dict, markdown_text: str) -> bytes:
    body_html = markdown(markdown_text, extensions=["tables", "fenced_code"])
    cid_by_path = {}

    def replace_image_src(match: re.Match[str]) -> str:
        prefix, src, suffix = match.group(1), match.group(2), match.group(3)
        if src.startswith("cid:") or src.startswith("http://") or src.startswith("https://"):
            return match.group(0)
        cleaned = src.lstrip("./")
        image_path = (Path(run["output_dir"]) / cleaned).resolve()
        if not image_path.exists() or not image_path.is_file():
            return match.group(0)
        image_key = str(image_path)
        if image_key not in cid_by_path:
            cid_by_path[image_key] = f"chart_{len(cid_by_path) + 1}"
        return f"{prefix}cid:{cid_by_path[image_key]}{suffix}"

    html_with_cid = re.sub(r'(<img[^>]*\bsrc=")([^"]+)(")', replace_image_src, body_html)
    wrapped_html = f"<!doctype html><html><body>{html_with_cid}</body></html>"

    message = EmailMessage()
    message["Subject"] = f"Weekly Summary {run.get('start_date', '')} to {run.get('end_date', '')}"
    message.set_content("Weekly summary report attached as HTML with inline images.")
    message.add_alternative(wrapped_html, subtype="html")
    html_part = message.get_payload()[1]

    for image_path_str, cid in cid_by_path.items():
        image_path = Path(image_path_str)
        mime_type, _ = mimetypes.guess_type(str(image_path))
        if not mime_type:
            mime_type = "application/octet-stream"
        maintype, subtype = mime_type.split("/", 1)
        image_bytes = image_path.read_bytes()
        html_part.add_related(
            image_bytes,
            maintype=maintype,
            subtype=subtype,
            cid=f"<{cid}>",
            filename=image_path.name,
            disposition="inline",
        )

    return message.as_bytes()

INDEX_TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset=\"utf-8\" />
  <title>Weekly Summary Runs</title>
  <style>
    :root { --bg:#f4f6fb; --card:#fff; --text:#1f2937; --muted:#6b7280; --accent:#0f766e; }
    body { margin:0; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--bg); color: var(--text); }
    .wrap { max-width: 1080px; margin: 24px auto; padding: 0 16px; }
    .card { background: var(--card); border-radius: 12px; padding: 16px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.08); margin-bottom: 12px; }
    h1 { margin: 4px 0 12px; }
    .menu { margin: 0 0 14px; display:flex; gap:14px; font-size:14px; }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 10px; border-bottom: 1px solid #e5e7eb; }
    th { color: var(--muted); font-weight: 600; font-size: 13px; text-transform: uppercase; }
    a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <div class=\"wrap\">
    <h1>Weekly Summary Runs</h1>
    <nav class="menu">
      <a href="{{ url_for('index') }}">Weekly Summary</a>
      <a href="{{ url_for('table_browser') }}">Data Tables</a>
    </nav>
    <div class=\"card\">
      {% if runs %}
      <table>
        <thead><tr><th>Run ID</th><th>Created</th><th>Date Range</th><th>Total Issues</th><th>Open</th></tr></thead>
        <tbody>
          {% for run in runs %}
          <tr>
            <td>{{ run.run_id }}</td>
            <td>{{ run.created_at }}</td>
            <td>{{ run.start_date }} to {{ run.end_date }}</td>
            <td>{{ run.total_issues }}</td>
            <td><a href="{{ url_for('run_detail', run_id=run.run_id) }}">View</a></td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
      {% else %}
      <p>No runs found.</p>
      {% endif %}
    </div>
  </div>
</body>
</html>
"""

SECTIONS_TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Prompt Sections - {{ run.run_id }}</title>
  <style>
    :root { --bg:#f4f6fb; --card:#fff; --text:#1f2937; --muted:#6b7280; --accent:#0f766e; }
    body { margin:0; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--bg); color: var(--text); }
    .wrap { max-width: 1080px; margin: 24px auto; padding: 0 16px; }
    .menu { margin: 0 0 14px; display:flex; gap:14px; font-size:14px; }
    .card { background: var(--card); border-radius: 12px; padding: 16px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.08); margin-bottom: 12px; }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 10px; border-bottom: 1px solid #e5e7eb; vertical-align: top; }
    th { color: var(--muted); font-weight: 600; font-size: 13px; text-transform: uppercase; }
    a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Prompt Sections for Run {{ run.run_id }}</h1>
    <nav class="menu">
      <a href="{{ url_for('index') }}">Weekly Summary</a>
      <a href="{{ url_for('table_browser') }}">Data Tables</a>
      <a href="{{ url_for('run_detail', run_id=run.run_id) }}">Run Detail</a>
    </nav>
    <div class="card">
      <table>
        <thead><tr><th>Section</th><th>Templates</th><th>Actions</th></tr></thead>
        <tbody>
          {% for section in sections %}
          <tr>
            <td>{{ section.label }}</td>
            <td>{{ section.template_keys | join(', ') }}</td>
            <td><a href="{{ url_for('edit_run_section', run_id=run.run_id, section_key=section.key) }}">Edit Prompt + Regenerate</a></td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""

SECTION_EDITOR_TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>{{ section.label }} - {{ run.run_id }}</title>
  <style>
    :root { --bg:#f4f6fb; --card:#fff; --text:#1f2937; --muted:#6b7280; --accent:#0f766e; }
    body { margin:0; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--bg); color: var(--text); }
    .wrap { max-width: 1080px; margin: 24px auto; padding: 0 16px 24px; }
    .menu { margin: 0 0 14px; display:flex; gap:14px; font-size:14px; }
    .card { background: var(--card); border-radius: 12px; padding: 16px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.08); margin-bottom: 12px; }
    textarea { width: 100%; min-height: 220px; font-family: Consolas, monospace; font-size: 13px; }
    .actions { display:flex; gap:12px; margin-top: 10px; }
    label { font-size: 13px; color: var(--muted); display: block; margin-bottom: 8px; }
    input[type="number"] { width: 160px; padding: 6px 8px; border-radius: 6px; border: 1px solid #d1d5db; }
    button { background: var(--accent); color: #fff; border: 0; border-radius: 8px; padding: 8px 12px; cursor: pointer; }
    pre { white-space: pre-wrap; word-break: break-word; margin: 0; background: #0b1020; color: #e5e7eb; padding: 12px; border-radius: 8px; }
    .muted { color: var(--muted); }
    a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{{ section.label }}</h1>
    <nav class="menu">
      <a href="{{ url_for('index') }}">Weekly Summary</a>
      <a href="{{ url_for('table_browser') }}">Data Tables</a>
      <a href="{{ url_for('run_sections', run_id=run.run_id) }}">Prompt Sections</a>
      <a href="{{ url_for('run_detail', run_id=run.run_id) }}">Run Detail</a>
    </nav>

    {% if message %}
    <div class="card"><strong>{{ message }}</strong></div>
    {% endif %}

    <form method="post">
      {% for prompt in prompts %}
      <div class="card">
        <h2>{{ prompt.key }}</h2>
        <p class="muted">File: {{ prompt.filename }}</p>
        <textarea name="prompt_{{ prompt.key }}">{{ prompt.content }}</textarea>
      </div>
      {% endfor %}
      <div class="card">
        <label for="summary_word_count">Summary word count for regeneration</label>
        <input id="summary_word_count" type="number" name="summary_word_count" min="50" max="2000" step="10" value="{{ summary_word_count }}" />
      </div>
      <div class="card actions">
        <button type="submit" name="action" value="save">Save Prompt Files</button>
        <button type="submit" name="action" value="regenerate">Save + Regenerate {{ section.label }}</button>
      </div>
    </form>

    <div class="card">
      <h2>Current Section Preview</h2>
      <pre>{{ section_preview }}</pre>
    </div>
  </div>
</body>
</html>
"""

TABLE_BROWSER_TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Data Table Browser</title>
  <style>
    :root { --bg:#f4f6fb; --card:#fff; --text:#1f2937; --muted:#6b7280; --accent:#0f766e; }
    body { margin:0; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--bg); color: var(--text); }
    .wrap { max-width: 1080px; margin: 24px auto; padding: 0 16px; }
    .menu { margin: 0 0 14px; display:flex; gap:14px; font-size:14px; }
    .card { background: var(--card); border-radius: 12px; padding: 16px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.08); margin-bottom: 12px; }
    ul { margin: 0; padding-left: 20px; }
    li { margin: 6px 0; }
    a { color: var(--accent); text-decoration: none; }
    .muted { color: var(--muted); }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>Data Table Browser</h1>
    <nav class="menu">
      <a href="{{ url_for('index') }}">Weekly Summary</a>
      <a href="{{ url_for('table_browser') }}">Data Tables</a>
    </nav>

    <div class="card">
      <h2>SQLite (local metadata store)</h2>
      <ul>
        {% for table_name in sqlite_tables %}
        <li><a href="{{ url_for('sqlite_table_preview', table_name=table_name) }}">{{ table_name }}</a></li>
        {% endfor %}
      </ul>
    </div>

    <div class="card">
      <h2>Databricks (catalog/schema)</h2>
      {% if databricks_error %}
      <p class="muted">{{ databricks_error }}</p>
      {% elif databricks_tables %}
      <ul>
        {% for table_name in databricks_tables %}
        <li><a href="{{ url_for('databricks_table_preview', table_name=table_name) }}">{{ table_name }}</a></li>
        {% endfor %}
      </ul>
      {% else %}
      <p class="muted">No Databricks tables available (or Databricks disabled).</p>
      {% endif %}
    </div>
  </div>
</body>
</html>
"""

TABLE_PREVIEW_TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset="utf-8" />
  <title>{{ title }}</title>
  <style>
    :root { --bg:#f4f6fb; --card:#fff; --text:#1f2937; --muted:#6b7280; --accent:#0f766e; }
    body { margin:0; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--bg); color: var(--text); }
    .wrap { max-width: 1200px; margin: 24px auto; padding: 0 16px; }
    .menu { margin: 0 0 14px; display:flex; gap:14px; font-size:14px; }
    .card { background: var(--card); border-radius: 12px; padding: 16px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.08); margin-bottom: 12px; }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 8px; border-bottom: 1px solid #e5e7eb; vertical-align: top; }
    th { color: var(--muted); font-weight: 600; text-transform: uppercase; }
    .muted { color: var(--muted); }
    a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <div class="wrap">
    <h1>{{ title }}</h1>
    <nav class="menu">
      <a href="{{ url_for('index') }}">Weekly Summary</a>
      <a href="{{ url_for('table_browser') }}">Data Tables</a>
    </nav>
    <div class="card">
      <p class="muted">Showing up to {{ row_limit }} rows.</p>
      {% if rows %}
      <table>
        <thead>
          <tr>
            {% for col in columns %}
            <th>{{ col }}</th>
            {% endfor %}
          </tr>
        </thead>
        <tbody>
          {% for row in rows %}
          <tr>
            {% for col in columns %}
            <td>{{ row.get(col, '') }}</td>
            {% endfor %}
          </tr>
          {% endfor %}
        </tbody>
      </table>
      {% else %}
      <p>No rows found.</p>
      {% endif %}
    </div>
  </div>
</body>
</html>
"""

RUN_TEMPLATE = """
<!doctype html>
<html>
<head>
  <meta charset=\"utf-8\" />
  <title>Run {{ run.run_id }}</title>
  <base href="{{ artifact_base }}" />
  <style>
    :root { --bg:#f4f6fb; --card:#fff; --text:#1f2937; --muted:#6b7280; --accent:#0f766e; }
    body { margin:0; font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background: var(--bg); color: var(--text); }
    .wrap { max-width: 1200px; margin: 24px auto; padding: 0 16px 40px; }
    .top { display:flex; justify-content:space-between; align-items:center; margin-bottom: 12px; gap: 8px; }
    .top-actions { display:flex; gap: 10px; align-items:center; }
    .menu { display:flex; gap:14px; font-size:14px; margin-bottom: 12px; }
    .card { background: var(--card); border-radius: 12px; padding: 16px 18px; box-shadow: 0 4px 16px rgba(0,0,0,0.08); margin-bottom: 16px; }
    h1,h2 { margin: 0 0 12px; }
    .muted { color: var(--muted); }
    table { width: 100%; border-collapse: collapse; font-size: 13px; }
    th, td { text-align: left; padding: 8px; border-bottom: 1px solid #e5e7eb; vertical-align: top; }
    th { color: var(--muted); font-weight: 600; text-transform: uppercase; }
    .md { line-height: 1.5; }
    .md table { font-size: 14px; }
    pre { white-space: pre-wrap; word-break: break-word; margin: 0; }
    a { color: var(--accent); text-decoration: none; }
  </style>
</head>
<body>
  <div class=\"wrap\">
    <div class="top">
      <h1>Run {{ run.run_id }}</h1>
      <div class="top-actions">
        <a href="{{ url_for('download_outlook_eml', run_id=run.run_id) }}">Download Outlook Email (.eml)</a>
        <a href="{{ url_for('index') }}">Back to runs</a>
      </div>
    </div>
    <nav class="menu">
      <a href="{{ url_for('index') }}">Weekly Summary</a>
      <a href="{{ url_for('table_browser') }}">Data Tables</a>
      <a href="{{ url_for('run_sections', run_id=run.run_id) }}">Prompt Sections</a>
    </nav>

    <div class=\"card\">
      <p><strong>Created:</strong> {{ run.created_at }}</p>
      <p><strong>Date Range:</strong> {{ run.start_date }} to {{ run.end_date }}</p>
      <p><strong>Total Issues:</strong> {{ run.total_issues }}</p>
      <p><strong>Markdown Path:</strong> <span class=\"muted\">{{ run.markdown_path }}</span></p>
    </div>

    <div class=\"card\">
      <h2>Markdown Preview</h2>
      <div class=\"md\">{{ markdown_html|safe }}</div>
    </div>

    <div class=\"card\">
      <h2>Jira API Responses</h2>
      {% if jira_rows %}
      <table>
        <thead><tr><th>ID</th><th>Timestamp</th><th>Method</th><th>Endpoint</th><th>Status</th><th>Payload</th></tr></thead>
        <tbody>
          {% for row in jira_rows %}
          <tr>
            <td>{{ row.id }}</td>
            <td>{{ row.timestamp }}</td>
            <td>{{ row.method or '' }}</td>
            <td>{{ row.endpoint or '' }}</td>
            <td>{{ row.status_code or '' }}</td>
            <td>
              <details>
                <summary>{{ row.prefix }}</summary>
                <pre>{{ row.payload }}</pre>
              </details>
            </td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
      {% else %}
      <p>No Jira API responses stored for this run.</p>
      {% endif %}
    </div>
  </div>
</body>
</html>
"""


def create_generate_app(config_path: str, env_file: str = ".env") -> Flask:
    load_dotenv_file(env_file)
    config = load_config(config_path)
    db_path = Path(config.get("report", {}).get("sqlite_db_path"))
    databricks_cfg = config.get("databricks", {})

    app = Flask(__name__)

    @app.get("/")
    @app.get("/weekly-summary")
    def index():
        runs = list_runs(db_path)
        return render_template_string(INDEX_TEMPLATE, runs=runs)

    @app.get("/data-tables")
    def table_browser():
        sqlite_tables = _sqlite_tables(db_path)
        databricks_tables = []
        databricks_error = ""
        try:
            databricks_tables = _databricks_tables(databricks_cfg)
        except Exception as exc:
            databricks_error = f"Databricks table listing failed: {exc}"
        return render_template_string(
            TABLE_BROWSER_TEMPLATE,
            sqlite_tables=sqlite_tables,
            databricks_tables=databricks_tables,
            databricks_error=databricks_error,
        )

    @app.get("/data-tables/sqlite/<table_name>")
    def sqlite_table_preview(table_name: str):
        try:
            columns, rows = _sqlite_preview(db_path, table_name)
        except Exception as exc:
            abort(400, description=f"Failed to read SQLite table preview: {exc}")
        return render_template_string(
            TABLE_PREVIEW_TEMPLATE,
            title=f"SQLite Table: {table_name}",
            columns=columns,
            rows=rows,
            row_limit=50,
        )

    @app.get("/data-tables/databricks/<table_name>")
    def databricks_table_preview(table_name: str):
        try:
            columns, rows = _databricks_preview(databricks_cfg, table_name)
        except Exception as exc:
            abort(400, description=f"Failed to read Databricks table preview: {exc}")
        return render_template_string(
            TABLE_PREVIEW_TEMPLATE,
            title=f"Databricks Table: {table_name}",
            columns=columns,
            rows=rows,
            row_limit=50,
        )

    @app.get("/runs/<run_id>")
    def run_detail(run_id: str):
        run = get_run(db_path, run_id)
        if not run:
            abort(404)

        markdown_path = Path(run["markdown_path"])
        if markdown_path.exists():
            markdown_text = markdown_path.read_text(encoding="utf-8")
            markdown_html = markdown(markdown_text, extensions=["tables", "fenced_code"])
        else:
            markdown_html = f"<p><em>Markdown file not found: {html.escape(str(markdown_path))}</em></p>"

        jira_rows = get_jira_api_responses(db_path, run_id)
        artifact_base = url_for("artifact_file", run_id=run_id, filename="__FILE__").replace("__FILE__", "")
        return render_template_string(
            RUN_TEMPLATE,
            run=run,
            jira_rows=jira_rows,
            markdown_html=markdown_html,
            artifact_base=artifact_base,
        )

    @app.get("/runs/<run_id>/outlook-email.eml")
    def download_outlook_eml(run_id: str):
        run = get_run(db_path, run_id)
        if not run:
            abort(404)
        report = load_report_for_run(run)
        configured_sections = config.get("report", {}).get("email_sections", [])
        if configured_sections:
            markdown_text = render_markdown(report, included_sections=set(configured_sections))
        else:
            markdown_text = render_markdown(report)
        eml_bytes = _build_outlook_eml(run, markdown_text)
        return send_file(
            io.BytesIO(eml_bytes),
            mimetype="message/rfc822",
            as_attachment=True,
            download_name=f"{run_id}_weekly_summary.eml",
        )

    @app.get("/runs/<run_id>/sections")
    def run_sections(run_id: str):
        run = get_run(db_path, run_id)
        if not run:
            abort(404)
        sections = [
            {
                "key": key,
                "label": meta["label"],
                "template_keys": meta["template_keys"],
            }
            for key, meta in section_definitions().items()
        ]
        return render_template_string(SECTIONS_TEMPLATE, run=run, sections=sections)

    @app.route("/runs/<run_id>/sections/<section_key>", methods=["GET", "POST"])
    def edit_run_section(run_id: str, section_key: str):
        run = get_run(db_path, run_id)
        if not run:
            abort(404)
        sections = section_definitions()
        if section_key not in sections:
            abort(404)

        section = {
            "key": section_key,
            "label": sections[section_key]["label"],
            "template_keys": sections[section_key]["template_keys"],
        }
        prompt_sources = _load_section_prompt_sources(config, section_key)
        message = ""
        summary_word_count = int(config.get("report", {}).get("summary_word_count", 500))

        if request.method == "POST":
            action = request.form.get("action", "save").strip().lower()
            summary_word_count_raw = request.form.get("summary_word_count", "").strip()
            if summary_word_count_raw:
                try:
                    summary_word_count = int(summary_word_count_raw)
                    if summary_word_count <= 0:
                        raise ValueError("summary_word_count must be positive")
                except ValueError:
                    message = "Invalid summary word count. Enter a positive integer."
            for prompt_key, source in prompt_sources.items():
                updated_content = request.form.get(f"prompt_{prompt_key}", "")
                source["path"].write_text(updated_content, encoding="utf-8")
                source["content"] = updated_content

            if action == "regenerate" and not message:
                try:
                    report = load_report_for_run(run)
                    message = regenerate_section(
                        config,
                        report,
                        section_key,
                        summary_word_count_override=summary_word_count,
                    )
                    save_report_for_run(run, report)
                except Exception as exc:
                    message = f"Regeneration failed: {exc}"
            elif action != "regenerate" and not message:
                message = "Prompt files saved."

        report = load_report_for_run(run)
        section_preview = _section_preview(report, section_key)
        prompts = [
            {
                "key": key,
                "filename": source["filename"],
                "content": source["content"],
            }
            for key, source in prompt_sources.items()
        ]
        return render_template_string(
            SECTION_EDITOR_TEMPLATE,
            run=run,
            section=section,
            prompts=prompts,
            section_preview=section_preview,
            message=message,
            summary_word_count=summary_word_count,
        )

    @app.get("/artifacts/<run_id>/<path:filename>")
    def artifact_file(run_id: str, filename: str):
        run = get_run(db_path, run_id)
        if not run:
            abort(404)
        return send_from_directory(run["output_dir"], filename)

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run local web UI for weekly summary runs.")
    parser.add_argument("--config", default="config.yaml", help="Path to config YAML")
    parser.add_argument("--env-file", default=".env", help="Path to .env file")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host")
    parser.add_argument("--port", type=int, default=8000, help="Bind port")
    args = parser.parse_args()

    app = create_generate_app(args.config, args.env_file)
    app.run(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
