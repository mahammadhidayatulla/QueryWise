from __future__ import annotations

import unittest
import os
from pathlib import Path
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest


APP_CLOUD = Path(__file__).resolve().parents[1] / "app_cloud.py"


class StreamlitSmokeTests(unittest.TestCase):
    def test_cloud_entrypoint_renders_without_key_or_database(self) -> None:
        app = AppTest.from_file(str(APP_CLOUD)).run(timeout=30)
        self.assertFalse(app.exception)
        self.assertEqual([item.value for item in app.title], ["QueryWise"])

    def test_clear_button_resets_query_without_widget_state_error(self) -> None:
        app = AppTest.from_file(str(APP_CLOUD)).run(timeout=30)
        app.session_state["cloud_sql"] = "SELECT COUNT(*) FROM sales"
        app.session_state["cloud_sql_editor"] = "SELECT COUNT(*) FROM sales"
        app.run(timeout=30)
        self.assertFalse(app.exception)
        clear_button = next(button for button in app.button if button.label == "Clear")
        clear_button.click().run(timeout=30)
        self.assertFalse(app.exception)
        self.assertNotIn("cloud_sql", app.session_state)

    def test_cloud_question_review_and_full_dataset_query(self) -> None:
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": "SELECT stockcode, SUM(product_sales) AS total "
                                "FROM sales WHERE is_product = 1 GROUP BY stockcode "
                                "ORDER BY total DESC LIMIT 1"
                            }
                        ]
                    }
                }
            ]
        }
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "cloud_backend.requests.post", return_value=response
        ):
            app = AppTest.from_file(str(APP_CLOUD)).run(timeout=30)
            app.text_input[0].set_value("Which product sold the most?")
            generate_button = next(
                button for button in app.button if button.label == "Generate SQL"
            )
            generate_button.click().run(timeout=30)
            self.assertFalse(app.exception)
            self.assertIn("FROM sales", app.text_area[0].value)

            run_button = next(button for button in app.button if button.label == "Run query")
            run_button.click().run(timeout=60)
            self.assertFalse(app.exception)
            result = app.session_state["cloud_result"]["frame"]
            self.assertEqual(result.iloc[0]["stockcode"], "22423")
            self.assertAlmostEqual(result.iloc[0]["total"], 330590.32, places=2)


if __name__ == "__main__":
    unittest.main()
