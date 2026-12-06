# QueryWise public demo deployment

The public demo is a separate entry point (`app_cloud.py`). It uses the prepared public UCI Online Retail II dataset bundled at `data/cloud_demo/online_retail_clean.parquet`; it does not accept file uploads or connect to private databases. The original `app.py` remains the full local app and continues to use Ollama.

## Deploy on Streamlit Community Cloud

1. Push the latest `main` branch to GitHub.
2. Sign in to [Streamlit Community Cloud](https://share.streamlit.io/) with the GitHub account that owns the public QueryWise repository.
3. Choose **Create app**, then select repository `mahammadhidayatulla/QueryWise`, branch `main`, and main file path `app_cloud.py`.
4. In **Advanced settings → Secrets**, add this TOML entry with a Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey):

   ```toml
   GEMINI_API_KEY = "paste-your-key-here"
   ```

   Keep the key in Streamlit Cloud secrets. Do not commit it or paste it into a chat.
5. Deploy. Streamlit will provide a public `*.streamlit.app` link.

The app uses Gemini 3.8 Flash to write SQL and limits each browser session to 20 model requests per hour. Google AI Studio access and free quotas depend on account, region, model and current limits. Free-tier requests can be used by Google to improve its products; the cloud app therefore sends only the user's typed question and this public dataset's schema to Gemini. Do not enter private or sensitive information. If the key setup offers API restrictions, restrict the key to the Gemini API.

Streamlit Community Cloud is free and laptop-independent, but apps with no visits for 12 hours sleep. A visitor can wake the app from its link. This is not an always-running service.

## Dataset credit

Chen, D. (2012). *Online Retail II* [Dataset]. UCI Machine Learning Repository. https://doi.org/10.24432/C5CG6D. Licensed under CC BY 4.0. The bundled Parquet file was prepared by QueryWise from the source workbook using the documented cleaning steps in `prepare_data.py`.
