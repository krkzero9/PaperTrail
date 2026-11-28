# analysis/ – ML and scoring experiments

Owned by the ML engineer. Uses the same Python package and the same DuckDB file as the backend.

## Setup

```bash
cd backend
.venv/bin/pip install -e ".[dev,ml]"      # adds pandas, scikit-learn, jupyterlab
.venv/bin/jupyter lab ../analysis
```

## Reading the data

```python
import duckdb
from papertrail.config import get_settings

con = duckdb.connect(str(get_settings().duckdb_path), read_only=True)
ledger = con.sql("SELECT * FROM practice.ledger").df()
staff = con.sql("SELECT * FROM practice.rec_company_staff_directory").df()
con.close()   # close it: the backend cannot write while a notebook holds the file
```

Column names differ per dataset. Get them from the profile instead of hard-coding:
`GET http://127.0.0.1:8000/admin/profile?dataset=practice` → `roles.entry_id.column` etc.

## Writing results

Write scores into `app.ml_scores` (the backend blends them in if the table exists):

```sql
CREATE TABLE IF NOT EXISTS app.ml_scores (
  dataset VARCHAR, person_id VARCHAR, score DOUBLE, model VARCHAR, features_json VARCHAR,
  created_at TIMESTAMP DEFAULT current_timestamp);
```

Open the file read-write only for the write, then close it. Never write ad-hoc CSVs for the backend.
