from __future__ import annotations

import re
import sqlite3
import tempfile
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import requests
import streamlit as st

from query_engine import RETAIL_SCHEMA_CONTEXT, run_read_only_query


ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "cloud_demo" / "online_retail_clean.parquet"
MODEL = "gemini-3.8-flash"
GEMINI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:generateContent"
)


@st.cache_resource(show_spinner="Preparing the retail demo dataset…")
def get_demo_database() -> tuple[str, int]:
    """Build a cached SQLite database from the committed Parquet demo data."""
    if not DATA_FILE.is_file():
        raise FileNotFoundError("The bundled retail demo dataset is missing.")

    database_path = Path(tempfile.gettempdir()) / "querywise_cloud_demo.db"
    database_path.unlink(missing_ok=True)
    parquet_file = pq.ParquetFile(DATA_FILE)
    row_count = 0
    with sqlite3.connect(database_path) as connection:
        for batch in parquet_file.iter_batches(batch_size=50_000):
            frame = batch.to_pandas()
            frame["stockcode"] = frame["stockcode"].astype("string")
            frame.to_sql(
                "sales",
                connection,
                if_exists="replace" if row_count == 0 else "append",
                index=False,
                chunksize=10_000,
            )
            row_count += len(frame)
        connection.execute("CREATE INDEX idx_sales_product ON sales(is_product)")
        connection.execute("CREATE INDEX idx_sales_date ON sales(invoicedate)")
        connection.execute("CREATE INDEX idx_sales_country ON sales(country)")
        connection.execute("CREATE INDEX idx_sales_customer ON sales(customer_id)")
        connection.execute("PRAGMA optimize")
    return str(database_path), row_count


def generate_sql(question: str, api_key: str) -> str:
    prompt = f"""You translate a user's question into one SQLite SELECT query for analysis.
Return only the query, with no explanation or Markdown fences. If the request is unclear or not answerable from this dataset, return exactly CLARIFY: followed by one short question.

Use only table sales and the columns described below. Never write or modify data. Use SQLite syntax. Merchandise questions must filter is_product = 1 and use product_sales. General line amount questions use line_amount. Exclude NULL customer_id only for customer-level analyses. Dates have times; use inclusive start and exclusive next-day/month boundaries.

Dataset schema and business rules:
{RETAIL_SCHEMA_CONTEXT}

User question: {question}
"""
    response = requests.post(
        GEMINI_ENDPOINT,
        headers={"x-goog-api-key": api_key},
        json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 384,
                "responseMimeType": "text/plain",
            },
        },
        timeout=45,
    )
    if response.status_code == 429:
        raise RuntimeError("Gemini's request limit was reached. Wait a little, then try again.")
    response.raise_for_status()
    payload = response.json()
    try:
        raw = payload["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("Gemini returned an empty or unexpected response. Please rephrase the question.") from error

    if raw.upper().startswith("CLARIFY:"):
        raise ValueError(raw.split(":", 1)[1].strip() or "Please make the question more specific.")
    fence = chr(96) * 3
    if fence in raw:
        raw = re.sub(r"^\s*```(?:sqlite|sql)?\s*|\s*```\s*$", "", raw, flags=re.I).strip()
    match = re.search(r"\bSELECT\b", raw, flags=re.I)
    if not match:
        raise ValueError("The model did not return a SELECT query. Please rephrase the question.")
    sql = raw[match.start():].strip().rstrip(";").strip()
    if ";" in sql or not re.match(r"^SELECT\b", sql, flags=re.I):
        raise ValueError("Only one read-only SELECT query is allowed.")
    return sql


st.set_page_config(page_title="QueryWise · Sales AI", page_icon="📊", layout="wide")
st.markdown(
    """
    <style>
    .block-container {max-width: 1100px; padding-top: 2.2rem; padding-bottom: 3rem;}
    [data-testid="stAppViewContainer"] {background: #f7f8fc;}
    [data-testid="stMetric"] {background: white; border: 1px solid #e8eaf2; padding: 1rem; border-radius: 14px;}
    .qw-card {background:white; border:1px solid #e8eaf2; border-radius:16px; padding:1.1rem 1.3rem;}
    </style>
    """,
    unsafe_allow_html=True,
)

st.title("QueryWise")
st.caption("Ask questions about sales in plain English. Review the SQL, then explore the result.")

if "GEMINI_API_KEY" not in st.secrets:
    st.warning(
        "The demo is deployed, but its Gemini key has not been configured. "
        "The repository owner must add GEMINI_API_KEY in the app's Streamlit Cloud secrets."
    )
    st.stop()

try:
    database_path, row_count = get_demo_database()
except Exception as error:
    st.error(f"Could not prepare the public demo data: {error}")
    st.stop()

left, right = st.columns([3, 1])
with left:
    st.markdown("### Sales analytics demo")
    st.write("Explore more than one million prepared transaction lines from the UCI Online Retail II dataset (2009–2011).")
with right:
    st.metric("Prepared rows", f"{row_count:,}")

with st.expander("Try a question"):
    st.markdown(
        "- Which five products had the highest merchandise sales?\n"
        "- Show merchandise sales by month in 2010.\n"
        "- Which country had the highest product sales?\n"
        "- What were total merchandise sales in March 2010?"
    )

question = st.text_input(
    "Your question",
    placeholder="Which five products had the highest merchandise sales?",
    max_chars=500,
)
ask = st.button("Ask QueryWise", type="primary", disabled=not question.strip())

if ask:
    try:
        with st.spinner("Turning your question into SQL…"):
            sql = generate_sql(question, str(st.secrets["GEMINI_API_KEY"]))
        st.markdown("#### Generated SQL")
        st.code(sql, language="sql")
        with st.spinner("Querying the read-only demo database…"):
            result, truncated = run_read_only_query(
                database_path,
                sql,
                allowed_tables={"sales"},
                timeout_seconds=20,
                max_rows=500,
            )
        st.markdown("#### Results")
        st.dataframe(result, use_container_width=True, hide_index=True)
        if truncated:
            st.info("Showing the first 500 rows.")
        if len(result.columns) >= 2 and len(result) and pd.api.types.is_numeric_dtype(result.iloc[:, -1]):
            if len(result) <= 100:
                st.markdown("#### Quick chart")
                st.bar_chart(result.set_index(result.columns[0]).iloc[:, -1])
    except requests.exceptions.Timeout:
        st.error("Gemini took too long to respond. Please try again.")
    except requests.exceptions.HTTPError as error:
        status = error.response.status_code if error.response is not None else "unknown"
        if status in (400, 401, 403):
            st.error("Gemini rejected the request. Check the API key in Streamlit Cloud secrets.")
        else:
            st.error(f"Gemini request failed (HTTP {status}). Try again in a moment.")
    except requests.exceptions.RequestException:
        st.error("Could not connect to Gemini. Check the hosted service status and try again.")
    except sqlite3.Error as error:
        st.error(f"The generated query could not run safely on this dataset: {error}")
    except Exception as error:
        st.error(f"Could not answer that question: {error}")

st.divider()
st.caption(
    "Public demo dataset: UCI Online Retail II, licensed CC BY 4.0. "
    "The hosted version is limited to this public dataset and does not accept uploads or connect to private databases. "
    "Free Gemini quotas may be limited, and free-tier prompts may be used by Google to improve its products."
)
