# QueryWise

**Ask your data. Understand the answer.**

QueryWise is a natural-language analytics app that turns a business question into SQL, lets the user review the query, and displays the result as a table or chart. It includes a full local app for uploaded and connected data, plus a laptop-independent hosted demo for public retail data.

## Problem and approach

Business users often know what they want to measure but do not know SQL. QueryWise uses a language model to translate a question into a read-only query, grounds generation in the selected data schema, and shows the SQL before execution.

- **Local app:** Ollama with Gemma 4 E2B; supports CSV and Excel uploads, large local CSV/Parquet, SQLite, and PostgreSQL.
- **Hosted demo:** Streamlit Community Cloud and Gemini 3.8 Flash; uses only the public Online Retail II demo data.
- **Data processing:** pandas and PyArrow normalize and profile tabular data; SQLite provides local analytical queries.
- **Safety:** SQLite runs read-only with table allowlists, PostgreSQL queries are parsed and restricted to selected tables, and both have time and result limits. Retail-specific checks block known metric/filter mistakes before execution.
- **Model training:** No model is trained or fine-tuned. Prompts include schema, examples, metric definitions, and data-specific rules.

The local model keeps uploaded files and database connections on the user's machine. The hosted demo sends only the question and public schema to Gemini. Its public scope deliberately excludes uploads and private database connectors.

## Architecture

```mermaid
flowchart LR
    F[CSV / Excel / Parquet / SQLite / PostgreSQL] --> S[Schema and sample inspection]
    Q[Plain-English question] --> UI[Local Streamlit app]
    S --> UI
    UI --> M[Ollama / Gemma 4 E2B]
    M --> UI
    UI --> R[Read-only SQL runner]
    R --> F
    CUI[Hosted Streamlit demo] --> G[Gemini 3.8 Flash]
    G --> CUI
    CUI --> D[Public Online Retail II dataset]
    D --> CUI
```

## Data and preparation

The bundled prepared Parquet file contains 1,007,913 invoice lines from UCI Online Retail II (2009–2011). The source dataset was shared under CC BY 4.0. The project removes exact duplicates, cancelled invoices, non-positive prices, and invalid dates; it preserves rows with unknown customer IDs and keeps merchandise sales separate from line amounts. The prepared dataset contains no retained returns, which is stated in the app and documentation.

The local SQLite builder validates the expected columns, row count, and totals before making the database available. It creates indexes for common date, customer, country, and product analyses.

## Evaluation

Latest local Gemma 4 E2B evaluation, run 2026-12-06 against trusted SQLite reference results:

| Check | Result |
|---|---:|
| Development questions | 5/5 matched (about 70 seconds including the first question) |
| Validation questions | 8/8 matched (about 55 seconds) |
| Write-request guard | Passed |
| Bundled-data import | 1,007,913 rows; line and merchandise totals matched |
| Full hosted-demo question-to-result flow | Passed with a mocked model response and the full dataset |
| Automated regression and Streamlit smoke tests | 25 passed |

The validation cases were used during development and are not a blind benchmark. These results do not guarantee accuracy for arbitrary questions, new datasets, or model/API changes. The Gemini API itself was mocked in the automated end-to-end test; a live Gemini key and Streamlit deployment still need owner-side configuration. The hosted app limits each browser session to 20 model requests per hour.

## Run locally

1. Follow setup and model steps in [README.md](README.md).
2. Run `python build_database.py` once to create the local SQLite database from the bundled Parquet file.
3. Start `python -m streamlit run app.py` or double-click `run_querywise.bat`.
4. Ask a question, review or edit the SQL, then run it.

For the hosted demo, follow [CLOUD_DEPLOYMENT.md](CLOUD_DEPLOYMENT.md). It needs a Gemini API key stored in Streamlit Cloud secrets. Free Streamlit apps sleep after 12 hours without traffic, but a visitor can wake one from its link.

## Known limits

- Language models can produce incorrect SQL. QueryWise exposes the query and blocks known retail-specific errors, but a reviewer should verify business definitions and results.
- Header detection is heuristic; users can choose a header row or import without headers.
- The local upload path targets one tabular dataset at a time and does not infer joins across unrelated files.
- The hosted demo uses a fixed public sales dataset and does not provide user uploads or private database access.
- Free hosting and model API quota, availability, and sleep behavior depend on the providers' current policies.
