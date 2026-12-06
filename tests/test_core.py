from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from cloud_backend import (
    REQUIRED_DEMO_COLUMNS,
    build_demo_database,
    generate_cloud_sql,
)
from data_manager import (
    normalize_column_names,
    prepare_large_local_dataset,
    prepare_uploaded_dataset,
)
from query_engine import (
    ModelResponseError,
    ReadOnlyRequestError,
    generate_sql,
    run_read_only_query,
    validate_postgres_query_tables,
    validate_retail_query_semantics,
)


class ColumnAndUploadTests(unittest.TestCase):
    def test_normalized_names_are_safe_and_unique(self) -> None:
        names, originals = normalize_column_names(
            ["Order ID", "Order-ID", "  ", "2026 Amount"]
        )
        self.assertEqual(names, ["order_id", "order_id_2", "column_3", "column_2026_amount"])
        self.assertEqual(originals[0], "Order ID")

    def test_csv_upload_auto_detects_header_and_keeps_numeric_measure(self) -> None:
        contents = (
            "Quarterly Sales Report\n\nOrder ID,Region,Revenue ($)\n"
            "1,North,10.5\n2,South,20\n"
        ).encode("utf-8")
        profile = prepare_uploaded_dataset(contents, "sales.csv")
        database = Path(profile["database_path"])
        try:
            self.assertEqual(profile["row_count"], 2)
            self.assertIn("revenue", profile["numeric_columns"])
            self.assertEqual(profile["header_row_number"], 3)
            with closing(sqlite3.connect(database)) as connection:
                rows = connection.execute(
                    "SELECT order_id, region, revenue FROM uploaded_data ORDER BY order_id"
                ).fetchall()
            self.assertEqual(rows, [(1, "North", 10.5), (2, "South", 20.0)])
        finally:
            database.unlink(missing_ok=True)

    def test_headerless_csv_gets_generated_column_names(self) -> None:
        profile = prepare_uploaded_dataset(
            b"Mina,UK,479\nNoor,US,32\n",
            "people.csv",
            has_header=False,
        )
        database = Path(profile["database_path"])
        try:
            self.assertEqual(
                [column["name"] for column in profile["columns"]],
                ["column_1", "column_2", "column_3"],
            )
            self.assertEqual(profile["row_count"], 2)
        finally:
            database.unlink(missing_ok=True)

    def test_large_csv_header_detection_handles_title_and_blank_rows(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "report.csv"
            source.write_text(
                "Monthly sales report\n\nOrder ID,Region,Revenue\n"
                "1,North,10\n2,South,20\n",
                encoding="utf-8",
            )
            profile = prepare_large_local_dataset(source, batch_size=1)
            database = Path(profile["database_path"])
            try:
                self.assertEqual(profile["row_count"], 2)
                self.assertEqual(profile["header_row_number"], 3)
                with closing(sqlite3.connect(database)) as connection:
                    self.assertEqual(
                        connection.execute(
                            "SELECT SUM(revenue) FROM uploaded_data"
                        ).fetchone()[0],
                        30,
                    )
            finally:
                database.unlink(missing_ok=True)


class ReadOnlyQueryTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "fixture.db"
        with closing(sqlite3.connect(self.database)) as connection:
            with connection:
                connection.execute("CREATE TABLE sales (country TEXT, amount REAL)")
                connection.executemany(
                    "INSERT INTO sales VALUES (?, ?)",
                    [("UK", 10.0), ("US", 25.0)],
                )
                connection.execute("CREATE TABLE private_data (secret TEXT)")
                connection.execute("INSERT INTO private_data VALUES ('hidden')")

    def test_read_query_returns_dataframe_and_truncation_flag(self) -> None:
        frame, truncated = run_read_only_query(
            self.database,
            "SELECT country, SUM(amount) AS total FROM sales GROUP BY country ORDER BY total DESC",
            {"sales"},
        )
        self.assertEqual(frame.iloc[0].to_list(), ["US", 25.0])
        self.assertFalse(truncated)

    def test_rejects_unselected_table(self) -> None:
        with self.assertRaises(sqlite3.DatabaseError):
            run_read_only_query(self.database, "SELECT secret FROM private_data", {"sales"})

    def test_rejects_write_and_multiple_statements_without_changing_data(self) -> None:
        with self.assertRaises(sqlite3.DatabaseError):
            run_read_only_query(self.database, "DELETE FROM sales", {"sales"})
        with self.assertRaises(sqlite3.ProgrammingError):
            run_read_only_query(
                self.database,
                "SELECT * FROM sales; DROP TABLE sales",
                {"sales"},
            )
        with closing(sqlite3.connect(self.database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 2)


class PostgresQueryScopeTests(unittest.TestCase):
    def test_allows_selected_bare_and_qualified_table_names(self) -> None:
        validate_postgres_query_tables(
            "SELECT country FROM sales",
            {"public.sales"},
        )
        validate_postgres_query_tables(
            "SELECT country FROM public.sales",
            {"public.sales"},
        )

    def test_allows_cte_but_checks_tables_inside_it(self) -> None:
        validate_postgres_query_tables(
            "WITH country_sales AS (SELECT country FROM public.sales) "
            "SELECT country FROM country_sales",
            {"public.sales"},
        )

    def test_rejects_unselected_tables_and_non_select_statements(self) -> None:
        for sql in (
            "SELECT * FROM public.private_data",
            "DELETE FROM public.sales",
            "SELECT 1; SELECT 2",
        ):
            with self.subTest(sql=sql), self.assertRaises(ReadOnlyRequestError):
                validate_postgres_query_tables(sql, {"public.sales"})

    def test_rejects_ambiguous_bare_names_when_schemas_differ(self) -> None:
        with self.assertRaises(ReadOnlyRequestError):
            validate_postgres_query_tables(
                "SELECT * FROM sales",
                {"public.sales", "archive.sales"},
            )

    def test_quoted_identifier_case_is_preserved(self) -> None:
        validate_postgres_query_tables(
            'SELECT * FROM public."Sales"',
            {"public.Sales"},
        )
        with self.assertRaises(ReadOnlyRequestError):
            validate_postgres_query_tables(
                'SELECT * FROM public."SALES"',
                {"public.sales"},
            )


class ModelAdapterTests(unittest.TestCase):
    @patch("query_engine.requests.post")
    def test_local_model_sql_extraction(self, post: Mock) -> None:
        post.return_value.json.return_value = {
            "message": {"content": "```sqlite\nSELECT COUNT(*) FROM sales;\n```"}
        }
        result = generate_sql("How many rows?", "Table sales has columns id.")
        self.assertEqual(result, {"kind": "sql", "sql": "SELECT COUNT(*) FROM sales"})

    @patch("query_engine.requests.post")
    def test_write_request_is_blocked_before_model_call(self, post: Mock) -> None:
        with self.assertRaises(ReadOnlyRequestError):
            generate_sql("Delete every row", "Table sales.")
        post.assert_not_called()

    @patch("query_engine.requests.post")
    def test_local_model_clarification_is_preserved(self, post: Mock) -> None:
        post.return_value.json.return_value = {
            "message": {"content": "CLARIFY: Which date range do you mean?"}
        }
        result = generate_sql("What were sales?", "Table sales has columns.")
        self.assertEqual(result["kind"], "clarify")

    def test_retail_semantic_guard_rejects_customer_filter_on_country_rank(self) -> None:
        sql = (
            "SELECT country, SUM(product_sales) FROM sales "
            "WHERE is_product = 1 AND customer_id IS NOT NULL "
            "GROUP BY country ORDER BY SUM(product_sales) DESC LIMIT 1"
        )
        with self.assertRaisesRegex(ValueError, "not a customer analysis"):
            validate_retail_query_semantics(
                "Which country had the highest merchandise product sales?",
                "Dataset: UCI Online Retail II.",
                sql,
            )

    def test_retail_semantic_guard_requires_product_filter(self) -> None:
        with self.assertRaisesRegex(ValueError, "is_product = 1"):
            validate_retail_query_semantics(
                "Which product had the highest sales?",
                "Dataset: UCI Online Retail II.",
                "SELECT stockcode, SUM(product_sales) FROM sales GROUP BY stockcode",
            )

    def test_retail_semantic_guard_allows_customer_rank_and_country_rank(self) -> None:
        validate_retail_query_semantics(
            "Which customer had the most product sales?",
            "Dataset: UCI Online Retail II.",
            "SELECT customer_id FROM sales WHERE is_product = 1 "
            "AND customer_id IS NOT NULL GROUP BY customer_id",
        )
        validate_retail_query_semantics(
            "Which country had the highest merchandise product sales?",
            "Dataset: UCI Online Retail II.",
            "SELECT country FROM sales WHERE is_product = 1 GROUP BY country",
        )
        validate_retail_query_semantics(
            "What is the total line amount from non-merchandise charges?",
            "Dataset: UCI Online Retail II.",
            "SELECT SUM(line_amount) FROM sales WHERE is_product = 0",
        )

    @patch("cloud_backend.requests.post")
    def test_cloud_model_extracts_sql_from_fence(self, post: Mock) -> None:
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "```sql\nSELECT COUNT(*) FROM sales;\n```"}]}}]
        }
        post.return_value = response
        self.assertEqual(generate_cloud_sql("How many sales lines?", "dummy"), "SELECT COUNT(*) FROM sales")

    @patch("cloud_backend.requests.post")
    def test_cloud_model_uses_uploaded_schema_and_safe_table_name(self, post: Mock) -> None:
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "SELECT SUM(revenue) FROM uploaded_data"}]}}]
        }
        post.return_value = response
        sql = generate_cloud_sql(
            "What is total revenue?",
            "dummy",
            schema_context="Table uploaded_data has region and revenue columns.",
            table_name="uploaded_data",
        )
        self.assertEqual(sql, "SELECT SUM(revenue) FROM uploaded_data")
        prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("Table uploaded_data has region and revenue columns", prompt)
        self.assertIn("Use only table uploaded_data", prompt)

    def test_cloud_model_rejects_unsafe_table_name(self) -> None:
        with self.assertRaisesRegex(ValueError, "safe SQL identifier"):
            generate_cloud_sql(
                "Show rows",
                "dummy",
                schema_context="columns",
                table_name="uploaded_data; DROP TABLE sales",
            )

    @patch("cloud_backend.requests.post")
    def test_cloud_model_rejects_multiple_statements(self, post: Mock) -> None:
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [{"content": {"parts": [{"text": "SELECT 1; SELECT 2"}]}}]
        }
        post.return_value = response
        with self.assertRaises(ValueError):
            generate_cloud_sql("Show a result", "dummy")


class CloudDatasetTests(unittest.TestCase):
    def test_database_builder_validates_schema_and_imports_rows(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_path = root / "small.parquet"
            database_path = root / "sales.db"
            frame = pd.DataFrame(
                {
                    "invoice": ["1", "2"],
                    "stockcode": ["10", "X1"],
                    "description": ["A", "B"],
                    "quantity": [1, 2],
                    "invoicedate": ["2020-01-01", "2020-01-02"],
                    "price": [2.5, 3.0],
                    "customer_id": [1.0, None],
                    "country": ["UK", "US"],
                    "line_amount": [2.5, 6.0],
                    "is_product": [1, 1],
                    "product_sales": [2.5, 6.0],
                }
            )
            pq.write_table(pa.Table.from_pandas(frame), data_path)
            manifest = build_demo_database(data_path, database_path, expected_rows=2)
            self.assertEqual(manifest["row_count"], 2)
            self.assertEqual(manifest["total_product_sales"], 8.5)
            with closing(sqlite3.connect(database_path)) as connection:
                self.assertEqual(
                    connection.execute("SELECT COUNT(*) FROM sales").fetchone()[0],
                    2,
                )

    def test_database_builder_rejects_wrong_row_count(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data_path = root / "small.parquet"
            columns = {name: [None] for name in REQUIRED_DEMO_COLUMNS}
            columns["line_amount"] = [0.0]
            columns["product_sales"] = [0.0]
            pq.write_table(pa.Table.from_pandas(pd.DataFrame(columns)), data_path)
            with self.assertRaisesRegex(ValueError, "Unexpected demo row count"):
                build_demo_database(data_path, root / "sales.db", expected_rows=2)


if __name__ == "__main__":
    unittest.main()
