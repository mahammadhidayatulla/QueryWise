from __future__ import annotations

import unittest
import os
from pathlib import Path
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest


APP_CLOUD = Path(__file__).resolve().parents[1] / "app_cloud.py"


class StreamlitSmokeTests(unittest.TestCase):
    def test_cloud_entrypoint_renders_upload_without_fixed_demo_data(self) -> None:
        app = AppTest.from_file(str(APP_CLOUD)).run(timeout=30)
        self.assertFalse(app.exception)
        self.assertEqual([item.value for item in app.title], ["QueryWise"])
        self.assertEqual(len(app.file_uploader), 1)
        self.assertTrue(any("sample retail dataset is not used" in item.value for item in app.info))

    def test_cloud_upload_uses_uploaded_schema_for_query(self) -> None:
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": "SELECT region, SUM(revenue) AS total_revenue "
                                "FROM uploaded_data GROUP BY region "
                                "ORDER BY total_revenue DESC LIMIT 1"
                            }
                        ]
                    }
                }
            ]
        }
        post = Mock(return_value=response)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "cloud_backend.requests.post", post
        ):
            app = AppTest.from_file(str(APP_CLOUD)).run(timeout=30)
            app.file_uploader[0].upload(
                "regional_sales.csv",
                b"Region,Revenue\nNorth,30\nSouth,20\nNorth,10\n",
                "text/csv",
            ).run(timeout=30)
            self.assertFalse(app.exception)
            question = next(item for item in app.text_input if item.label == "Ask a question about your data")
            question.set_value("Which region has the highest total revenue?")
            generate_button = next(
                button for button in app.button if button.label == "Generate SQL"
            )
            generate_button.click().run(timeout=30)
            self.assertFalse(app.exception)
            sql_editor = next(item for item in app.text_area if item.label == "SQLite query")
            self.assertIn("FROM uploaded_data", sql_editor.value)
            sent_prompt = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
            self.assertIn("region (", sent_prompt)
            self.assertIn("revenue (", sent_prompt)

            run_button = next(button for button in app.button if button.label == "Run query")
            run_button.click().run(timeout=60)
            self.assertFalse(app.exception)
            result = app.session_state["cloud_result"]["frame"]
            self.assertEqual(result.iloc[0]["region"], "North")
            self.assertEqual(result.iloc[0]["total_revenue"], 40)


if __name__ == "__main__":
    unittest.main()
