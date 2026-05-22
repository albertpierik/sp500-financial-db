"""
Build a historical financial database for S&P 500 companies.

This script:
1. Loads historical S&P 500 data from csv-file
2. Matches the companies with SEC
3. Downloads historical stock prices from Yahoo Finance
4. Downloads company fundamentals from the SEC EDGAR API
5. Filters companies with incomplete data
6. Stores the final dataset in a SQLite database

Local caching is used for:
- SEC API responses
- Historical price data
- Processed fundamentals data

Main data sources:
- SEC EDGAR API
- yfinance
"""


import json
import os
import re
import sqlite3
import time

import pandas as pd
import requests
import yfinance as yf


HEADERS = {"User-Agent": "JohnDoe johndoe@gmail.com"}

START_DATE = "2012-01-01"
END_DATE = None
MIN_REQUIRED_DATE = "2012-12-31"

FORCE_REFRESH = False

SP500_DIR = "data/ticker-data.csv"
MANUAL_REVIEW_DIR = "data/manual_cik_review.csv"
DB_DIR = "data.db"
SEC_CACHE_DIR = "cache/sec"
PRICE_CACHE_DIR = "cache/prices"
PROCESSED_CACHE_DIR = "cache/processed"

PRICE_CACHE = os.path.join(PRICE_CACHE_DIR, "prices.parquet")
EQUITY_CACHE = os.path.join(PROCESSED_CACHE_DIR, "equity.parquet")
SHARES_CACHE = os.path.join(PROCESSED_CACHE_DIR, "shares.parquet")


def create_directories():
    """Create required cache directories."""
    directories = [
        SEC_CACHE_DIR,
        PRICE_CACHE_DIR,
        PROCESSED_CACHE_DIR,
    ]

    for directory in directories:
        os.makedirs(directory, exist_ok=True)


def clean_ticker(ticker):
    """
    Standardize ticker symbols.

    Converts tickers to uppercase, removes whitespace,
    and replaces periods with hyphens to match Yahoo Finance
    ticker formatting.
    """
    return str(ticker).upper().strip().replace(".", "-")


def normalize_name(name):
    """
    Normalize company names for approximate string matching.

    Removes punctuation, common company suffixes, and
    standardizes capitalization and spacing.
    """
    if pd.isna(name):
        return ""

    name = str(name).upper()
    name = name.replace("&", " AND ")
    name = re.sub(r"[^\w\s]", " ", name)

    remove_words = [
        "CO", "COMPANY", "CORP", "CORPORATION", "GROUP", "HOLDING",
        "HOLDINGS", "INC", "LIMITED", "LLC", "LTD", "PLC", "THE"
    ]

    name = re.sub(r"\b(" + "|".join(remove_words) + r")\b", " ", name)
    name = re.sub(r"\s+", " ", name).strip()

    return name


def match_names(name_a, name_b):
    """
    Check whether two company names approximately match.

    Returns
    -------
    int
        1 if one normalized name is contained within the other,
        otherwise 0.
    """
    a = normalize_name(name_a)
    b = normalize_name(name_b)

    if not a or not b:
        return 0
    
    return int(a in b or b in a)
    

def get_cached_json(url, cache_path):
    """
    Download JSON data with local file caching.

    If the cache file already exists and FORCE_REFRESH is False,
    the cached version is loaded instead of making a new request.

    Parameters
    ----------
    url : str
        API endpoint URL.
    cache_path : str
        Local path used for cache storage.
    """
    if (not FORCE_REFRESH and os.path.exists(cache_path)):
        with open(cache_path, "r") as f:
            return json.load(f)

    response = requests.get(url, headers=HEADERS, timeout=10)
    response.raise_for_status()

    data = response.json()

    with open(cache_path, "w") as f:
        json.dump(data, f)

    time.sleep(0.11)  # Max 10 requests per second allowed for EDGAR API
    return data


def extract_factor_sec(sec_companyfacts, factor, unit):
    """
    Extract a specific accounting factor from SEC companyfacts data.

    Parameters
    ----------
    sec_companyfacts : dict
        SEC companyfacts subsection.
    factor : str
        Accounting tag to extract.
    unit : str
        Measurement unit (e.g. "USD", "shares").

    Returns
    -------
    pandas.DataFrame
        DataFrame containing the extracted SEC fact data.
    """
    if factor not in sec_companyfacts:
        return pd.DataFrame()

    factor_data = sec_companyfacts.get(factor, {})
    factor_data = factor_data.get("units", {})

    if unit not in factor_data:
        return pd.DataFrame()
    
    return pd.DataFrame(factor_data[unit])


def clean_data_sec(df, value_name):
    """
    Clean and standardize SEC accounting data.
    
    Removes missing values, sorts by filing date,
    removes duplicate reporting periods, and standardizes
    column names.
    """
    if df.empty:
        return pd.DataFrame(columns=[value_name, "end_date", "file_date"])

    df = df[["val", "end", "filed"]].copy()

    df = (
        df
        .dropna()
        .sort_values("filed")
        .drop_duplicates("end")
        .rename(columns={
            "val":   value_name, 
            "end":   "end_date", 
            "filed": "file_date"
        })
        [[value_name, "end_date", "file_date"]]
    )

    return df


def load_sp500(path, starting_date):
    """
    Load historical S&P 500 constituents.

    Filters companies that were members of the index
    at the specified starting date.
    """
    starting_date = pd.to_datetime(starting_date, format="%Y-%m-%d")

    sp500 = pd.read_csv(path)
    sp500["ticker"] = sp500["ticker"].map(clean_ticker)
    sp500["t1"] = pd.to_datetime(sp500["t1"], format="%Y-%m-%d")
    sp500["t2"] = pd.to_datetime(sp500["t2"], format="%Y-%m-%d")
    sp500 = sp500[(sp500["t1"] <= starting_date) &
                  (sp500["t2"] >= starting_date)]
    return sp500[["ticker", "name"]]


def load_sec_tickers():
    """
    Load SEC ticker-to-CIK mappings.
    
    Downloads and caches the SEC company ticker dataset.
    """
    cache_file = os.path.join(SEC_CACHE_DIR, "company_tickers.json")
    sec_raw = get_cached_json(
        "https://www.sec.gov/files/company_tickers.json",
        cache_file,
    )

    sec_tickers = pd.DataFrame.from_dict(sec_raw, orient="index")
    sec_tickers["ticker"] = sec_tickers["ticker"].map(clean_ticker)
    sec_tickers["cik"] = sec_tickers["cik_str"].astype(str).str.zfill(10)
    return sec_tickers[["ticker", "cik", "title"]]


def filter_companies(companies, sec_tickers, manual_review_path):
    """
    Match S&P 500 companies to SEC CIK identifiers.
    
    Uses ticker matching, approximate company-name matching,
    and a manual review file for edge cases.
    """
    companies = companies.merge(sec_tickers, on="ticker", how="inner")

    companies["match"] = companies.apply(
        lambda x: match_names(x["name"], x["title"]),
        axis=1,
    )

    manual_review = pd.read_csv(manual_review_path)
    companies = companies.merge(manual_review, on="ticker", how="left")
    companies = companies[companies["decision"] != "reject"]
    companies = companies.rename(columns={"title": "company_name"})
    return companies[["ticker", "cik", "company_name"]]


def download_prices(companies, start, end, min_required_date):
    """
    Download and cache historical stock prices from Yahoo Finance.

    Filters out companies without sufficiently early price data.
    """
    if (
        not FORCE_REFRESH
        and os.path.exists(PRICE_CACHE)
    ):
        return pd.read_parquet(PRICE_CACHE)
    
    tickers = companies["ticker"].tolist()
    prices = yf.download(
        tickers, 
        start=start, 
        end=end, 
        auto_adjust=False, 
        progress=False, 
        group_by="ticker",
    )
    
    prices = (
        prices
        .stack(level=0, future_stack=True)
        .reset_index()
        .rename(columns={
            "Date":      "date",
            "Ticker":    "ticker",
            "Open":      "open",
            "High":      "high",
            "Low":       "low",
            "Close":     "close",
            "Adj Close": "adj_close", 
            "Volume":    "volume",
        })
        .sort_values(["ticker", "date"])
        .reset_index(drop=True)
        .dropna()
    )
    # Filter to tickers with 2010 data
    first_dates = prices.groupby("ticker")["date"].min()
    min_required_date = pd.to_datetime(min_required_date)
    valid_tickers = first_dates[first_dates <= min_required_date].index

    prices = prices[prices["ticker"].isin(valid_tickers)].copy()

    prices.to_parquet(PRICE_CACHE, index=False)

    return prices


def download_sec_fundamentals(companies):
    """
    Download and process SEC fundamentals data.

    Extracts:
    - Stockholders' equity
    - Shares outstanding

    Results are cached locally as parquet files.
    """
    if (
        not FORCE_REFRESH
        and os.path.exists(EQUITY_CACHE)
        and os.path.exists(SHARES_CACHE)
    ):
        equity = pd.read_parquet(EQUITY_CACHE)
        shares = pd.read_parquet(SHARES_CACHE)
    
        return equity, shares

    equity = []
    shares = []

    for row in companies.itertuples(index=False):
        ticker = row.ticker
        cik = row.cik
        print(f"Getting SEC fundamentals: {ticker}")
        try:
            cache_file = os.path.join(SEC_CACHE_DIR, f"{cik}.json")

            companyfacts = get_cached_json(
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                cache_file,
            )
        except Exception as e:
            print(f"  Failed SEC facts for {ticker}: {e}")
            continue

        companyfacts = companyfacts.get("facts", {})

        dei = companyfacts.get("dei", {})
        us_gaap = companyfacts.get("us-gaap", {})

        company_equity = extract_factor_sec(
            us_gaap, 
            "StockholdersEquity", 
            "USD",
        )
        company_equity = clean_data_sec(
            company_equity, 
            "stockholders_equity",
        )

        company_shares_dei = extract_factor_sec(
            dei, 
            "EntityCommonStockSharesOutstanding", 
            "shares",
        )
        company_shares_dei = clean_data_sec(
            company_shares_dei, 
            "shares_outstanding",
        )

        company_shares_gaap = extract_factor_sec(
            us_gaap, 
            "CommonStockSharesOutstanding", 
            "shares",
        )
        company_shares_gaap = clean_data_sec(
            company_shares_gaap, 
            "shares_outstanding",
        )

        company_shares = [
            df for df in [company_shares_dei, company_shares_gaap]
            if not df.dropna(how="all").empty
        ]

        if not company_shares:
            continue

        company_shares = (
            pd.concat(company_shares, ignore_index=True)
            .sort_values("file_date")
            .drop_duplicates(subset=["end_date", "shares_outstanding"])
            .reset_index(drop=True)
        )

        company_equity["ticker"] = ticker
        company_shares["ticker"] = ticker
        company_equity = company_equity.rename(columns={
            "stockholders_equity": "value"
        })
        company_shares = company_shares.rename(columns={
            "shares_outstanding": "value"
        })

        equity.append(company_equity)
        shares.append(company_shares)


    equity, shares = (
        pd.concat(x, ignore_index=True) if x else pd.DataFrame()
        for x in [equity, shares]
    )

    equity.to_parquet(
        EQUITY_CACHE,
        index=False
    )

    shares.to_parquet(
        SHARES_CACHE,
        index=False
)

    return equity, shares


def remove_missing_data(companies, prices, equity, shares, min_required_date):
    """
    Remove companies with incomplete data coverage.

    Keeps only companies with:
    - historical price data
    - equity data
    - shares outstanding data
    available before the specified cutoff date.
    """

    tickers_price = set(
        prices[prices["date"] < min_required_date]["ticker"]
    )
    tickers_equity = set(
        equity[equity["file_date"] < min_required_date]["ticker"]
    )
    tickers_shares = set(
        shares[shares["file_date"] < min_required_date]["ticker"]
    )

    common_tickers = (tickers_price & tickers_shares & tickers_equity)

    dfs = [
        companies,
        prices,
        equity,
        shares,
    ]

    filtered = [
        df[df["ticker"].isin(common_tickers)].copy()
        for df in dfs
    ]

    return filtered


def add_ticker_ids(companies, prices, equity, shares):
    """
    Replace ticker symbols with integer ticker IDs.

    Creates a normalized relational structure for database storage.
    """
    companies = companies.reset_index(drop=True)
    companies.index.name = "ticker_id"
    companies = companies.reset_index()
    ticker_map = companies.set_index("ticker")["ticker_id"]

    for df in [prices, equity, shares]:
        df["ticker_id"] = df["ticker"].map(ticker_map)
        df.drop(columns="ticker", inplace=True)

    return companies, prices, equity, shares


def export_to_db(db_path, companies, prices, equity, shares):
    """
    Export processed datasets to a SQLite database.

    Creates database tables and inserts all processed data.
    """

    # Only create and update the database if there is none yet.
    if os.path.exists(db_path):
        return

    con = sqlite3.connect(db_path)
    con.executescript("""
        PRAGMA foreign_keys = 1;

        CREATE TABLE companies (
            ticker_id    INTEGER PRIMARY KEY, 
            ticker       TEXT UNIQUE, 
            company_name TEXT,
            cik          TEXT
        );

        CREATE TABLE prices (
            ticker_id INTEGER REFERENCES companies(ticker_id), 
            date      TEXT, 
            open      REAL,
            high      REAL,
            low       REAL,
            close     REAL,
            adj_close REAL,
            volume    REAL
        );

        CREATE TABLE equity (
            ticker_id INTEGER REFERENCES companies(ticker_id),
            end_date TEXT,
            file_date TEXT, 
            value     REAL
        );

        CREATE TABLE shares (
            ticker_id INTEGER REFERENCES companies(ticker_id), 
            end_date  TEXT,
            file_date TEXT, 
            value     REAL
        );
    """)

    companies.to_sql("companies", con, if_exists="append", index=False)
    prices.to_sql("prices",       con, if_exists="append", index=False)
    equity.to_sql("equity",       con, if_exists="append", index=False)
    shares.to_sql("shares",       con, if_exists="append", index=False)
    con.close()


if __name__ == "__main__":
    create_directories()
    companies = load_sp500(SP500_DIR, START_DATE)
    sec_tickers = load_sec_tickers()
    companies = filter_companies(
        companies, sec_tickers, MANUAL_REVIEW_DIR
    )

    prices = download_prices(
        companies, START_DATE, END_DATE, MIN_REQUIRED_DATE
    )
    
    # Filter companies to only valid tickers with price data
    companies = companies[companies["ticker"].isin(prices["ticker"])].copy()

    equity, shares = download_sec_fundamentals(companies)

    companies, prices, equity, shares = remove_missing_data(
        companies, prices, equity, shares, MIN_REQUIRED_DATE
    )

    companies, prices, equity, shares = add_ticker_ids(
        companies, prices, equity, shares
    )

    export_to_db(DB_DIR, companies, prices, equity, shares)




