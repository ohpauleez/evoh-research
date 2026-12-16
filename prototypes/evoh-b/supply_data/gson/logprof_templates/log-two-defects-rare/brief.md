## Observed Behavior
The nightly settlement reconciliation failed and no settlement file was generated. The job ingests card transactions from several acquirer and terminal feeds with Gson (`Gson.fromJson` into a record class with `java.util.Date`, `BigDecimal` and enum fields). The feeds and their data did not change; the job was only rebuilt against this revision of Gson.

## Evidence in the Repository
- `logs/settlement-recon-2026-12-01.log`: the complete log of the failed run (several thousand lines, including DEBUG output of every ingested record).

## Expected Behavior
The job must succeed on the unchanged data with every record accepted: no rejected and no quarantined records. Find the cause in Gson of everything that went wrong in this run and fix it.
