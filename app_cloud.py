from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pandas as pd
import requests
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

from cloud_backend import (
    EXPECTED_DEMO_ROWS,
    build_demo_database,
    default_demo_database_path,
    generate_cloud_sql,
)
from query_engine import (
    RETAIL_SCHEMA_CONTEXT,
    run_read_only_query,
    validate_retail_query_semantics,
)


ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "cloud_demo" / "online_retail_clean.parquet"
MAX_MODEL_REQUESTS_PER_HOUR = 20


@st.cache_resource(show_spinner=False)
def get_demo_database() -> dict:
    return build_demo_database(DATA_FILE, default_demo_database_path())


def get_api_key() -> str:
    """Read the key from Streamlit secrets, with an environment fallback for local use."""
    try:
        return str(st.secrets.get("GEMINI_API_KEY", os.getenv("GEMINI_API_KEY", ""))).strip()
    except StreamlitSecretNotFoundError:
        return os.getenv("GEMINI_API_KEY", "").strip()


def clear_cloud_query() -> None:
    for state_key in ("cloud_sql", "cloud_sql_editor", "cloud_result", "cloud_question"):
        st.session_state.pop(state_key, None)


st.set_page_config(page_title="QueryWise · Sales AI", page_icon="📊", layout="wide")
st.markdown(
    """
    <style>
    .block-container {max-width: 1100px; padding-top: 2.2rem; padding-bottom: 3rem;}
    [data-testid="stAppViewContainer"] {background: #f7f8fc;}
    [data-testid="stMetric"] {background: white; border: 1px solid #e8eaf2; padding: 1rem; border-radius: 14px;}
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("QueryWise")
st.caption("Ask questions about sales in plain English. Review the SQL before you run it.")

api_key = get_api_key()
if not api_key:
    st.info(
        "The Gemini key is not configured. On Streamlit Community Cloud, add "
        "GEMINI_API_KEY in the app's Secrets settings. For local cloud-demo work, "
        "set GEMINI_API_KEY as an environment variable."
    )

left, right = st.columns([3, 1])
with left:
    st.markdown("### Sales analytics demo")
    st.write(
        "Explore prepared transaction lines from UCI Online Retail II (2009–2011). "
        "The bundled dataset contains over one million rows."
    )
with right:
    st.metric("Prepared rows", f"{EXPECTED_DEMO_ROWS:,}")

with st.expander("Try a question"):
    st.markdown(
        "- Which five products had the highest merchandise sales?\n"
        "- Show merchandise sales by month in 2010.\n"
        "- Which country had the highest product sales?\n"
        "- What were total merchandise sales in March 2010?"
    )

with st.form("querywise_question_form"):
    question = st.text_input(
        "Your question",
        placeholder="Which five products had the highest merchandise sales?",
        max_chars=500,
    )
    generate_clicked = st.form_submit_button(
        "Generate SQL", type="primary", disabled=not api_key
    )

if generate_clicked:
    if not question.strip():
        st.warning("Enter a question first.")
        st.stop()
    now = time.time()
    recent_requests = [
        timestamp
        for timestamp in st.session_state.get("cloud_request_times", [])
        if now - timestamp < 3600
    ]
    if len(recent_requests) >= MAX_MODEL_REQUESTS_PER_HOUR:
        st.warning("This browser session reached its hourly demo limit. Try again later.")
        st.stop()
    recent_requests.append(now)
    st.session_state["cloud_request_times"] = recent_requests
    st.session_state.pop("cloud_sql_editor", None)
    st.session_state.pop("cloud_sql", None)
    st.session_state.pop("cloud_result", None)
    st.session_state["cloud_question"] = question.strip()
    try:
        with st.spinner("Turning your question into SQL…"):
            generated_sql = generate_cloud_sql(question, api_key)
        st.session_state["cloud_sql"] = generated_sql
        st.session_state["cloud_sql_editor"] = generated_sql
    except requests.exceptions.Timeout:
        st.error("Gemini took too long to respond. Please try again.")
    except requests.exceptions.HTTPError as error:
        status = error.response.status_code if error.response is not None else "unknown"
        if status in (400, 401, 403):
            st.error("Gemini rejected the request. Check the API key in Streamlit Cloud secrets.")
        elif status == 429:
            st.error("Gemini's request limit was reached. Wait a little, then try again.")
        else:
            st.error(f"Gemini request failed (HTTP {status}). Try again in a moment.")
    except requests.exceptions.RequestException:
        st.error("Could not connect to Gemini. Check the hosted service status and try again.")
    except ValueError as error:
        st.info(str(error))
    except RuntimeError as error:
        st.warning(str(error))

if st.session_state.get("cloud_sql"):
    st.markdown("#### Review generated SQL")
    st.caption("Edit it if needed. QueryWise will run it read-only against the public sales table.")
    st.text_area("SQLite query", key="cloud_sql_editor", height=150)
    run_query_clicked = st.button("Run query", type="primary")
    st.button("Clear", on_click=clear_cloud_query)

    if run_query_clicked:
        try:
            with st.spinner("Preparing the demo database and running your query…"):
                validate_retail_query_semantics(
                    st.session_state.get("cloud_question", ""),
                    RETAIL_SCHEMA_CONTEXT,
                    st.session_state.get("cloud_sql_editor", ""),
                )
                database = get_demo_database()
                result, truncated = run_read_only_query(
                    database["database_path"],
                    st.session_state.get("cloud_sql_editor", ""),
                    allowed_tables={"sales"},
                    timeout_seconds=20,
                    max_rows=500,
                )
            st.session_state["cloud_result"] = {
                "frame": result,
                "truncated": truncated,
            }
        except (sqlite3.Error, ValueError, FileNotFoundError) as error:
            st.error(f"The query could not run safely: {error}")
        except Exception as error:
            st.error(f"Could not prepare or query the demo data: {error}")

if st.session_state.get("cloud_result"):
    saved_result = st.session_state["cloud_result"]
    result = saved_result["frame"]
    st.markdown("#### Results")
    st.dataframe(result, width="stretch", hide_index=True)
    if saved_result["truncated"]:
        st.info("Showing the first 500 rows.")
    if len(result.columns) >= 2 and len(result) and pd.api.types.is_numeric_dtype(result.iloc[:, -1]):
        if len(result) <= 100:
            st.markdown("#### Quick chart")
            st.bar_chart(result.set_index(result.columns[0]).iloc[:, -1])

st.divider()
st.caption(
    "Public demo dataset: UCI Online Retail II, licensed CC BY 4.0. "
    "The hosted version is limited to this public dataset and does not accept uploads or connect to private databases. "
    "Only the question and public schema are sent to Gemini. Free-tier usage has limits and may be used by Google to improve its products; do not enter private information."
)
