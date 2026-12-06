from __future__ import annotations

import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.parquet as pq
import requests

from query_engine import RETAIL_SCHEMA_CONTEXT


GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_ENDPOINT = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{GEMINI_MODEL}:generateContent"
)
EXPECTED_DEMO_ROWS = 1_007_913
REQUIRED_DEMO_COLUMNS = {
    "invoice",
    "stockcode",
    "description",
    "quantity",
    "invoicedate",
    "price",
    "customer_id",
    "country",
    "line_amount",
    "is_product",
    "product_sales",
}


def build_demo_database(
    data_file: str | Path,
    database_file: str | Path,
    *,
    expected_rows: int | None = EXPECTED_DEMO_ROWS,
) -> dict[str, Any]:
    """Build and validate a SQLite demo database atomically from Parquet."""
    source = Path(data_file)
    destination = Path(database_file)
    if not source.is_file():
        raise FileNotFoundError(f"Demo data file not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    parquet_file = pq.ParquetFile(source)
    source_columns = set(parquet_file.schema_arrow.names)
    missing_columns = REQUIRED_DEMO_COLUMNS - source_columns
    if missing_columns:
        raise ValueError(
            "Demo data is missing required columns: "
            + ", ".join(sorted(missing_columns))
        )
    if expected_rows is not None and parquet_file.metadata.num_rows != expected_rows:
        raise ValueError(
            f"Unexpected demo row count: {parquet_file.metadata.num_rows:,}; "
            f"expected {expected_rows:,}."
        )

    staging = destination.with_name(destination.name + ".building")
    staging.unlink(missing_ok=True)
    row_count = 0
    try:
        with closing(sqlite3.connect(staging)) as connection:
            with connection:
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

                if row_count == 0:
                    raise ValueError("The demo data file contains no rows.")
                for index_name, column_name in (
                    ("idx_sales_product", "is_product"),
                    ("idx_sales_date", "invoicedate"),
                    ("idx_sales_country", "country"),
                    ("idx_sales_customer", "customer_id"),
                ):
                    connection.execute(
                        f'CREATE INDEX "{index_name}" ON sales("{column_name}")'
                    )
                connection.execute(
                    "CREATE INDEX idx_merchandise_stockcode_sales "
                    "ON sales(stockcode, product_sales) WHERE is_product = 1"
                )
                summary = connection.execute(
                    "SELECT COUNT(*), ROUND(SUM(line_amount), 2), "
                    "ROUND(SUM(product_sales), 2) FROM sales"
                ).fetchone()
                connection.execute("PRAGMA optimize")

        if summary[0] != row_count:
            raise ValueError("The row count changed while importing demo data.")
        if expected_rows is not None and row_count != expected_rows:
            raise ValueError(
                f"Imported {row_count:,} rows; expected {expected_rows:,}."
            )
        staging.replace(destination)
    except Exception:
        staging.unlink(missing_ok=True)
        raise

    return {
        "database_path": str(destination),
        "row_count": int(summary[0]),
        "total_line_amount": float(summary[1] or 0),
        "total_product_sales": float(summary[2] or 0),
    }


def default_demo_database_path() -> Path:
    return Path(tempfile.gettempdir()) / "querywise_cloud_demo.db"


def generate_cloud_sql(
    question: str,
    api_key: str,
    *,
    schema_context: str = RETAIL_SCHEMA_CONTEXT,
    table_name: str = "sales",
) -> str:
    """Generate one SQLite read query against the supplied dataset schema."""
    cleaned_question = question.strip()
    if not cleaned_question:
        raise ValueError("Enter a question first.")
    if len(cleaned_question) > 500:
        raise ValueError("Keep the question under 500 characters.")
    cleaned_key = api_key.strip()
    if not cleaned_key:
        raise ValueError("Gemini API key is empty. Add it to the hosting secrets.")

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table_name):
        raise ValueError("The selected table name is not a safe SQL identifier.")
    if len(schema_context) > 20_000:
        raise ValueError("The detected schema is too large for one AI request. Use fewer columns.")

    prompt = f"""Translate the user's question into one SQLite SELECT query for analysis.
Return only SQL, with no explanation and no Markdown. If the request is unclear or cannot be answered from this dataset, return exactly CLARIFY: followed by one short question.

Use only table {table_name} and the columns described below. Never write or modify data. Use SQLite syntax. Do not invent columns, categories, relationships, or business meanings. If the user asks for a total or ranking and multiple numeric fields could match, use the explicitly described main measure; if none is selected or the intent remains ambiguous, return CLARIFY. For rankings, use a matching aggregate expression in ORDER BY, not a raw row-level column. For category comparisons, include the category in SELECT and GROUP BY. Return one SELECT statement only; do not use a WITH clause.

Dataset schema and user-provided definitions:
{schema_context}

User question: {cleaned_question}
"""
    response = requests.post(
        GEMINI_ENDPOINT,
        headers={"x-goog-api-key": cleaned_key},
        json={
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": 384,
            },
        },
        timeout=45,
    )
    if response.status_code == 429:
        raise RuntimeError("Gemini's request limit was reached. Wait a little, then try again.")
    response.raise_for_status()
    try:
        raw = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (KeyError, IndexError, TypeError, AttributeError) as error:
        raise ValueError(
            "Gemini returned an empty or unexpected response. Please rephrase the question."
        ) from error

    if raw.upper().startswith("CLARIFY:"):
        raise ValueError(raw.split(":", 1)[1].strip() or "Please make the question more specific.")

    fenced = re.search(r"```(?:sqlite|sql)?\s*(.*?)```", raw, flags=re.I | re.S)
    candidate = fenced.group(1).strip() if fenced else raw
    match = re.search(r"\bSELECT\b", candidate, flags=re.I)
    if not match:
        raise ValueError("The model did not return a SELECT query. Please rephrase the question.")
    sql = candidate[match.start():].strip().rstrip(";").strip()
    if ";" in sql or not re.match(r"^SELECT\b", sql, flags=re.I):
        raise ValueError("Only one read-only SELECT query is allowed.")
    return sql
