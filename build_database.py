from pathlib import Path

from cloud_backend import build_demo_database


PROJECT_DIR = Path(__file__).resolve().parent
LOCAL_PARQUET = PROJECT_DIR / "online_retail_clean.parquet"
BUNDLED_PARQUET = PROJECT_DIR / "data" / "cloud_demo" / "online_retail_clean.parquet"
DATABASE_FILE = PROJECT_DIR / "online_retail.db"

if LOCAL_PARQUET.is_file():
    data_file = LOCAL_PARQUET
elif BUNDLED_PARQUET.is_file():
    data_file = BUNDLED_PARQUET
else:
    raise FileNotFoundError(
        "Prepared sales data was not found. Add online_retail_clean.parquet or "
        "restore data/cloud_demo/online_retail_clean.parquet from the repository."
    )

print(f"Loading prepared data from {data_file}...")
result = build_demo_database(data_file, DATABASE_FILE)
print(f"Database created: {result['database_path']}")
print(f"Rows in sales table: {result['row_count']:,}")
print(f"Total line amount: £{result['total_line_amount']:,.2f}")
print(f"Merchandise product sales: £{result['total_product_sales']:,.2f}")
