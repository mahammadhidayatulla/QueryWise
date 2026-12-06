# QueryWise hosted app

The Streamlit Community Cloud entry point is `app_cloud.py`. It accepts a user's own CSV or Excel workbook and does not automatically load the bundled retail demo. The local `app.py` remains available for Ollama, large local files, SQLite, and PostgreSQL connections.

## Deploy or update

1. Push the latest `main` branch to GitHub.
2. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/) with the GitHub account that owns the QueryWise repository.
3. Create or edit the app with repository `mahammadhidayatulla/QueryWise`, branch `main`, and main file path `app_cloud.py`.
4. In **Advanced settings → Secrets**, add a Gemini API key:

   ```toml
   GEMINI_API_KEY = "paste-your-key-here"
   ```

   Get the key from [Google AI Studio](https://aistudio.google.com/apikey). Keep it in Streamlit secrets; do not commit it or paste it in a chat.
5. Save or deploy. Streamlit will provide a public `*.streamlit.app` link.

## Supported hosted inputs

- CSV, XLS, XLSX, and XLSM file uploads.
- One file and one worksheet at a time.
- Automatic heading detection, a manually selected heading row, or no heading row.
- Any tabular schema that fits the hosting service's memory and upload limits. The uploader is capped at 200 MB; a large workbook can still exceed available memory while it is being read.
- One SQL table per upload. The app does not infer joins between files or worksheets.

The hosted service cannot read a path on your laptop, connect to a database listening only on your laptop, or reach your local Ollama server. Use the local `app.py` for those sources. A remotely reachable database connector can be added separately using securely stored credentials and a least-privilege account.

## Data and privacy

The selected file is uploaded to the Streamlit hosting service and temporarily imported into SQLite there. The SQL connection is opened read-only and is restricted to the uploaded table. The app sends the typed question, detected column names and types, and descriptions you enter to Gemini to create SQL. It does not deliberately include data cell values in that Gemini prompt. Column names and user descriptions can themselves contain sensitive information, so do not upload confidential data to a public app unless you are authorized to do so.

The app shows the generated SQL before running it and displays up to 500 result rows. Queries are read-only and have a time limit. These safeguards reduce risk, but the model can still misunderstand a question or select the wrong metric; review SQL and results.

The app limits each browser session to 20 Gemini requests per hour. Google AI Studio's model access, quotas, and data terms can vary by account, region, and current policy. Review Google's current terms before using sensitive data.

Streamlit Community Cloud is laptop-independent, but apps can sleep after inactivity and need a short wake-up when next visited.
