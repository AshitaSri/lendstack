# Ingestion — getting data into the platform

Ingestion = copying data from where it is created into our data platform. LendStack has
several sources, and each one needs a different kind of loader:

| Source | Kind | Loader | Status |
|---|---|---|---|
| Postgres `lending` (loans, payments) | Company database | Week 4 | Planned |
| MongoDB `borrower_events` | Company document database | Week 4 | Planned |
| Payment processor CSV files | Outside company's daily files | Week 4 | Planned |
| **FRED** (interest rates) | **Public REST API** | `ingestion/fred.py` | **In progress** |
| CFPB (consumer complaints) | Public files | Week 3 | Planned |

---

## FRED: US interest rates from a public API

### What it is

**FRED** (Federal Reserve Economic Data) is a free service from the US central bank. Its
**API** is a web address that programs can call to get official numbers. We use it for real
interest rates, so the fake lender's world follows the real market:

| Series | What it is | How often |
|---|---|---|
| `MORTGAGE30US` | 30-year fixed mortgage rate, % | weekly |
| `MORTGAGE15US` | 15-year fixed mortgage rate, % | weekly |
| `DGS10` | 10-year US Treasury yield, % | daily |
| `FEDFUNDS` | Federal funds rate (the central bank's main rate), % | monthly |

One request, one answer:

```
GET https://api.stlouisfed.org/fred/series/observations
    ?series_id=MORTGAGE30US&observation_start=2026-01-01&file_type=json&api_key=…

{"observations": [{"date": "2026-01-01", "value": "6.91"},
                  {"date": "2026-01-08", "value": "."}]}     ← "." means missing
```

### How the loader behaves

1. **Incremental: only ask for new data.** The first load starts in 2020. After that, each
   load starts **30 days before** the last date we already have. Why go back 30 days? FRED
   sometimes **corrects** recent values, and re-reading the last month picks the corrections up.
2. **Retries: brief failures are tried again.** A timeout, a dropped connection, HTTP 429
   ("too many requests") or HTTP 5xx (FRED having a problem): wait 2 s, 4 s, 8 s, 16 s
   (*exponential backoff*), then give up after 5 attempts. A **permanent** error, such as
   HTTP 400 "bad API key", is not retried: trying again won't fix it.
3. **The API key never leaks.** It is read from `.env` (git-ignored) and replaced with `***`
   in every error message, even if FRED's own error text repeats it.

### Testing without the internet: a pretend FRED

The tests (`tests/test_fred.py`) never call the real FRED. They use a **pretend FRED**
(`httpx.MockTransport`): a small fake that answers requests the way FRED would, with
answers the test chooses. For example: *"fail with 503, then time out, then 429, then answer
correctly"*.

Why a fake instead of the real API:

| | Real FRED | Pretend FRED |
|---|---|---|
| Needs internet and an API key | yes | no, so CI can run it |
| Can make FRED fail on purpose | no | yes: test every retry path |
| Same answer every run | no (new data every day) | yes |
| Speed | seconds | milliseconds (waits are skipped) |

What the tests prove:
- the request asks only for dates from the start date
- brief failures are retried with waits of 2, 4, 8 s, and the loader gives up after 5 tries
- a bad key fails at once, without retrying
- the key never appears in an error message
- FRED's `"."` (missing) becomes an empty value

### Set up your API key

1. Create a free account at https://fredaccount.stlouisfed.org → **API Keys** →
   **Request API Key**.
2. Paste it into `.env`: `FRED_API_KEY=your-key`. Never commit it or paste it anywhere else.

### Next

Download the real series and save FRED's raw answers into RustFS (S3 storage), ready to become
bronze tables in Week 4.
