# Financial Database Builder

Build a historical financial database for S&P 500 companies using:

- SEC EDGAR Company Facts API
- Yahoo Finance price data
- SQLite

## Features

- Historical S&P 500 constituent filtering
- SEC ticker-to-CIK matching
- Historical stock price downloads
- SEC fundamentals extraction
- Local caching system
- SQLite database export
- Parquet-based intermediate storage

## Data Collected

### Prices
- Open
- High
- Low
- Close
- Adjusted Close
- Volume

### Fundamentals
- Stockholders' equity
- Shares outstanding

## Project Structure

```text
project/
│
├── cache/
│   ├── sec/
│   ├── prices/
│   └── processed/
│
├── data/
│   ├── ticker-data.csv
│   └── manual_cik_review.csv
│
├── build_database.py
├── requirements.txt
└── README.md
```

## Installation

Create a virtual environment:

```bash
python -m venv venv
```

Activate environment:

### macOS/Linux

```bash
source venv/bin/activate
```

### Windows

```bash
venv\Scripts\activate
```

Install dependencies:

```bash
pip install -r requirements.txt
```

## Usage

Run:

```bash
python build_database.py
```

The script will:

1. Download SEC ticker mappings
2. Download historical prices
3. Download SEC fundamentals
4. Filter incomplete companies
5. Export results to SQLite

## Output

The final SQLite database contains:

- `companies`
- `prices`
- `equity`
- `shares`

## Notes

- SEC API requests are cached locally
- Yahoo Finance data is cached as parquet files
- Processed fundamentals are cached as parquet files
- Set `FORCE_REFRESH = True` to rebuild caches
- Dataset is subject to survivorship bias

## Data Sources

- SEC EDGAR API
- Yahoo Finance (`yfinance`)