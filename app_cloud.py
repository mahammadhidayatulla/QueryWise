from __future__ import annotations

import hashlib
import os
import sqlite3
import time
import uuid
from pathlib import Path

import pandas as pd
import requests
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from cloud_backend import generate_cloud_sql
from data_manager import get_excel_sheets, infer_header_row, prepare_uploaded_dataset
from query_engine import run_read_only_query


MAX_MODEL_REQUESTS_PER_HOUR = 20
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
UPLOAD_TABLE = "uploaded_data"


def get_api_key() -> str:
    """Read the Gemini key from hosting secrets or a local environment variable."""
    try:
        return str(st.secrets.get("GEMINI_API_KEY", os.getenv("GEMINI_API_KEY", ""))).strip()
    except StreamlitSecretNotFoundError:
        return os.getenv("GEMINI_API_KEY", "").strip()


def upload_schema_context(
    profile: dict,
    row_description: str,
    metric_column: str | None,
    metric_description: str,
    column_notes: str,
) -> str:
    """Describe an uploaded table without sending any cell values to Gemini."""
    lines = [
        f"The uploaded dataset has {profile['row_count']:,} rows.",
        f"Table name: {UPLOAD_TABLE}.",
        f"One row represents: {row_description.strip() or 'not specified'}.",
        "Available columns (SQL-safe names; original spreadsheet headings shown in parentheses):",
    ]
    for column in profile["columns"]:
        lines.append(
            f"- {column['name']} ({column['dtype']}; original heading {column['original_name']!r})"
        )
    if metric_column:
        lines.append(
            f"Main measure: {metric_column}. Meaning: "
            f"{metric_description.strip() or 'not specified by the user'}."
        )
        lines.append(
            "Use this measure for totals and rankings when relevant to the question."
        )
    else:
        lines.append(
            "No main measure has been selected. If a total or ranking could use "
            "more than one numeric column, ask the user to clarify."
        )
    if column_notes.strip():
        lines.append("User-provided column meanings: " + column_notes.strip())
    lines.extend(
        [
            "Use only this table and these columns. Do not assume business meanings "
            "that are not described above.",
            "Dates and identifiers may be stored as text; inspect the declared types "
            "and avoid unsupported date functions.",
        ]
    )
    return "\n".join(lines)


def clear_dataset() -> None:
    """Forget the current file and remove its temporary database."""
    database_path = st.session_state.pop("cloud_upload_database", None)
    if database_path:
        path = Path(database_path)
        if path.name.startswith("querywise_upload_"):
            path.unlink(missing_ok=True)
    for key in (
        "cloud_upload_profile",
        "cloud_upload_signature",
        "cloud_question",
        "cloud_sql",
        "cloud_sql_editor",
        "cloud_result",
        "cloud_row_description",
        "cloud_metric",
        "cloud_metric_description",
        "cloud_column_notes",
    ):
        st.session_state.pop(key, None)
    st.session_state["cloud_upload_widget_version"] = (
        st.session_state.get("cloud_upload_widget_version", 0) + 1
    )


def clear_query() -> None:
    for key in ("cloud_question", "cloud_sql", "cloud_sql_editor", "cloud_result"):
        st.session_state.pop(key, None)


def count_query_request() -> bool:
    now = time.time()
    recent = [
        timestamp
        for timestamp in st.session_state.get("cloud_request_times", [])
        if now - timestamp < 3600
    ]
    if len(recent) >= MAX_MODEL_REQUESTS_PER_HOUR:
        st.warning("This browser session reached its hourly AI limit. Try again later.")
        st.session_state["cloud_request_times"] = recent
        return False
    recent.append(now)
    st.session_state["cloud_request_times"] = recent
    return True


def render_chart(results: pd.DataFrame) -> None:
    numeric_columns = list(results.select_dtypes(include="number").columns)
    if len(results) < 2 or not numeric_columns or len(results) > 50:
        return
    value_column = numeric_columns[-1]
    label_columns = [name for name in results.columns if name != value_column]
    if label_columns:
        st.markdown("#### Quick chart")
        st.bar_chart(results, x=label_columns[0], y=value_column)


st.set_page_config(page_title="QueryWise", page_icon="📊", layout="wide")
st.markdown(
    """
    <style>
    .block-container {max-width: 1100px; padding-top: 2rem; padding-bottom: 3rem;}
    .stApp, [data-testid="stAppViewContainer"] {background: #f5f7fb !important; color: #182230 !important;}
    [data-testid="stSidebar"] {background: #ffffff !important; border-right: 1px solid #e5e9f0;}
    [data-testid="stMarkdownContainer"], [data-testid="stWidgetLabel"],
    [data-testid="stCaptionContainer"], .stAlert, p, label {color: #182230 !important;}
    input, textarea, [data-baseweb="select"] > div {background: #ffffff !important; color: #182230 !important;}
    [data-testid="stMetric"] {background: #ffffff !important; color: #182230 !important; border: 1px solid #e2e7ef; padding: 1rem; border-radius: 14px;}
    .qw-privacy-note {background: #eaf0ff; color: #24324a; border: 1px solid #cdd9f4; border-left: 4px solid #465fff; border-radius: 10px; padding: 0.9rem 1rem; line-height: 1.55; margin-top: 1rem;}
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("QueryWise")
st.caption("Upload your own data. Ask a question in plain English. Review the SQL and results.")

api_key = get_api_key()
if not api_key:
    st.info("Add GEMINI_API_KEY in the Streamlit app's Secrets settings to enable AI queries.")

st.markdown("### Use your own dataset")
st.write(
    "Upload a CSV or Excel workbook. QueryWise detects the columns, lets you choose a worksheet "
    "and heading row, then builds a temporary read-only dataset for questions."
)

if "cloud_upload_widget_version" not in st.session_state:
    st.session_state["cloud_upload_widget_version"] = 0
if "cloud_session_id" not in st.session_state:
    st.session_state["cloud_session_id"] = uuid.uuid4().hex

uploaded_file = st.file_uploader(
    "Choose a CSV or Excel file",
    type=["csv", "xlsx", "xls", "xlsm"],
    max_upload_size=200,
    help="Your file is uploaded to the QueryWise hosting service for processing (up to 200 MB).",
    key=f"cloud_upload_{st.session_state['cloud_upload_widget_version']}",
)

profile = None
if uploaded_file is not None:
    file_bytes = uploaded_file.getvalue()
    sheet_name = None
    suffix = Path(uploaded_file.name).suffix.lower()
    if suffix in {".xlsx", ".xls", ".xlsm"}:
        try:
            sheets = get_excel_sheets(file_bytes)
            sheet_name = st.selectbox("Worksheet", sheets)
        except Exception as error:
            st.error(f"Could not open this Excel workbook: {error}")
            st.stop()

    try:
        detected_header = infer_header_row(file_bytes, uploaded_file.name, sheet_name)
    except Exception as error:
        st.error(f"Could not inspect this file's headings: {error}")
        st.stop()

    header_mode = st.selectbox(
        "Column headings",
        ["Auto-detect", "Choose row number", "No header row"],
        help="Choose a row when headings follow a title, or select no header row for unnamed columns.",
    )
    if header_mode == "Auto-detect":
        header_row_number = detected_header
        has_header = True
        st.caption(f"Detected headings on row {header_row_number}.")
    elif header_mode == "Choose row number":
        header_row_number = int(
            st.number_input(
                "Heading row in the file",
                min_value=1,
                max_value=10000,
                value=max(1, min(detected_header, 10000)),
                step=1,
            )
        )
        has_header = True
    else:
        header_row_number = None
        has_header = False
        st.caption("Columns will be named column_1, column_2, and so on.")

    file_digest = hashlib.sha256(file_bytes).hexdigest()
    signature = (uploaded_file.name, file_digest, sheet_name, header_row_number, has_header)
    if st.session_state.get("cloud_upload_signature") != signature:
        try:
            with st.spinner("Inspecting your file and preparing its temporary database…"):
                new_profile = prepare_uploaded_dataset(
                    file_bytes,
                    uploaded_file.name,
                    sheet_name,
                    header_row_number,
                    has_header,
                    cache_namespace=st.session_state["cloud_session_id"],
                )
            old_database = st.session_state.get("cloud_upload_database")
            if old_database and old_database != new_profile["database_path"]:
                old_path = Path(old_database)
                if old_path.name.startswith("querywise_upload_"):
                    old_path.unlink(missing_ok=True)
            st.session_state["cloud_upload_profile"] = new_profile
            st.session_state["cloud_upload_database"] = new_profile["database_path"]
            st.session_state["cloud_upload_signature"] = signature
            clear_query()
        except Exception as error:
            st.error(f"Could not prepare this file: {error}")
            st.stop()
    profile = st.session_state.get("cloud_upload_profile")

if profile:
    st.success(
        f"Ready: {profile['row_count']:,} rows · {len(profile['columns'])} columns"
    )
    if profile.get("header_row_number"):
        st.caption(f"Headings detected on row {profile['header_row_number']}.")

    with st.expander("Review detected columns and sample values"):
        st.dataframe(pd.DataFrame(profile["columns"]), width="stretch", hide_index=True)

    row_description = st.text_input(
        "What does one row represent?",
        placeholder="For example: one transaction or one student",
        key="cloud_row_description",
    )
    numeric_options = ["Not selected"] + profile["numeric_columns"]
    selected_metric = st.selectbox(
        "Main numeric measure (optional)",
        numeric_options,
        help="Choose the number to use for totals and rankings when the question asks for them.",
        key="cloud_metric",
    )
    metric_column = None if selected_metric == "Not selected" else selected_metric
    metric_description = ""
    if metric_column:
        metric_description = st.text_input(
            "What does this measure mean?",
            placeholder="For example: net revenue in dollars",
            key="cloud_metric_description",
        )
    column_notes = st.text_area(
        "Column meanings (optional)",
        placeholder="For example: column_1 = student ID; score = exam mark out of 100",
        key="cloud_column_notes",
    )
    schema_context = upload_schema_context(
        profile,
        row_description,
        metric_column,
        metric_description,
        column_notes,
    )

    with st.expander("Example questions"):
        st.markdown(
            "- How many rows are in this dataset?\n"
            "- Show the five categories with the highest total [measure].\n"
            "- What is the average [numeric column] by [category]?\n"
            "- List all rows where [column] equals [value]."
        )

    with st.form("cloud_query_form"):
        question = st.text_input(
            "Ask a question about your data",
            placeholder="For example: Which country has the highest average age?",
            max_chars=500,
        )
        generate_clicked = st.form_submit_button(
            "Generate SQL", type="primary", disabled=not api_key
        )

    if generate_clicked:
        if not question.strip():
            st.warning("Enter a question first.")
        elif count_query_request():
            clear_query()
            st.session_state["cloud_question"] = question.strip()
            try:
                with st.spinner("Turning your question into SQL…"):
                    sql = generate_cloud_sql(
                        question,
                        api_key,
                        schema_context=schema_context,
                        table_name=UPLOAD_TABLE,
                    )
                st.session_state["cloud_sql"] = sql
                st.session_state["cloud_sql_editor"] = sql
            except requests.exceptions.Timeout:
                st.error("Gemini took too long to respond. Please try again.")
            except requests.exceptions.HTTPError as error:
                status = error.response.status_code if error.response is not None else "unknown"
                if status in (400, 401, 403):
                    st.error("Gemini rejected the request. Check the API key in Streamlit secrets.")
                elif status == 429:
                    st.error("Gemini's request limit was reached. Wait a little, then try again.")
                else:
                    st.error(f"Gemini request failed (HTTP {status}). Please try again.")
            except requests.exceptions.RequestException:
                st.error("Could not connect to Gemini. Check your connection and try again.")
            except ValueError as error:
                st.info(str(error))
            except RuntimeError as error:
                st.warning(str(error))

    if st.session_state.get("cloud_sql"):
        st.markdown("#### Review generated SQL")
        st.caption("Edit if needed. The query runs read-only against this uploaded dataset.")
        st.text_area("SQLite query", key="cloud_sql_editor", height=150)
        run_query_clicked = st.button("Run query", type="primary")
        st.button("Clear question", on_click=clear_query)
        st.button("Remove uploaded dataset", on_click=clear_dataset)

        if run_query_clicked:
            try:
                with st.spinner("Running the read-only query…"):
                    result, truncated = run_read_only_query(
                        profile["database_path"],
                        st.session_state.get("cloud_sql_editor", ""),
                        allowed_tables={UPLOAD_TABLE},
                        timeout_seconds=30,
                        max_rows=500,
                    )
                st.session_state["cloud_result"] = {"frame": result, "truncated": truncated}
            except (sqlite3.Error, ValueError, FileNotFoundError) as error:
                st.error(f"The query could not run safely: {error}")

    if st.session_state.get("cloud_result"):
        result_state = st.session_state["cloud_result"]
        result = result_state["frame"]
        st.markdown("#### Results")
        st.dataframe(result, width="stretch", hide_index=True)
        if result_state["truncated"]:
            st.info("Showing the first 500 rows. Add a filter or aggregation to narrow the result.")
        render_chart(result)

    st.button("Remove uploaded dataset", on_click=clear_dataset, key="remove_dataset_footer")
else:
    st.info("Upload a CSV or Excel file to begin. The sample retail dataset is not used by this hosted app.")

st.divider()
st.markdown(
    '<div class="qw-privacy-note"><strong>Data and privacy</strong><br>'
    "Files are uploaded to the hosting service and processed there. The file contents and result rows "
    "are not included in the Gemini prompt; Gemini receives your question and the detected schema/column "
    "descriptions. Use only data you are authorized to upload. The hosted app supports one CSV/Excel "
    "worksheet at a time, subject to Streamlit Cloud memory and upload limits.</div>",
    unsafe_allow_html=True,
)
