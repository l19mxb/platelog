# PlateLog performance and server sizing

**Measured 1 December 2026.** These results describe application revision [`d26d2c1612579ce0aa49e6a64efb51a1d190f119`](https://github.com/l19mxb/platelog/commit/d26d2c1612579ce0aa49e6a64efb51a1d190f119). [Deployment overview](DEPLOYMENT.md) · [Machine-readable results](benchmarks/2026-12-01.json)

**Archive release scope — 10 December 2026:** [Functional acceptance](validation/windows-server-archives-2026-12-10.json) covers archive correctness, not an archive backfill or archive-inclusive search/export performance benchmark. The timings below predate archive-inclusive reads. Assess the actual production dataset, storage and concurrent workload before relying on them for archived searches.

## Five-year planning target

The current requirement is approximately **two million passes with five years of photos and ten concurrent desks**. See the [IT server specification](SERVER-SIZING.md) for **8 vCPUs, 32 GB RAM, 120 GB OS, 6 TB usable local SSD data and 24 TB separate backup storage**, assuming one 1 MB JPEG per pass and seven retained full backups. Those are planning allocations, not measured two-million-pass capacity.

Two million passes over five years average about **1,100/day**. A 90-day live window would hold about **99,000 live passes**, with older passes in quarterly archives. The main database also retains searchable archive metadata, so its total size is not bounded by the live window. Several camera packets or images may belong to one pass.

**Recovery and search scope:** format 2 backups stream bounded photo packs rather than creating a ZIP/JSON entry for every photo. A test with millions of small JPEGs establishes count/integrity coverage, not multi-terabyte throughput. Archive-inclusive reads still share a process-wide lock with a one-second acquisition timeout. Extra CPU or RAM does not remove that contention. Complete the [five-year acceptance checks](SERVER-SIZING.md#acceptance-before-five-year-retention) before relying on this target.

## Scope of the existing measurements

The results below use **360,000 passages**, based on the earlier workload estimate of **7,000/week**. They predate archive-inclusive queries and do not measure five years of photos, two million passes, multi-terabyte backup/restore, or concurrent historical searches across quarter files. Keep the recorded timings as historical evidence rather than extrapolating them to the new allocation.

The synthetic database was **593,592,320 bytes (about 594 MB)** before the concurrent test, excluding JPEG files. It is not a measured allowance for the current schema, raw quarter files or every camera's packet shape. The benchmark laptop had eight logical processors. Repeat workload acceptance on the assigned server.

## Single-user database timings

The test called the unchanged `Store.passage_page` method, with 50 rows per page. Each case ran three times; the table shows the median. It includes SQL, row summaries and the history-column calculation, and excludes HTTP and browser work.

| Operation | Median |
| --- | ---: |
| Latest 50, no plate filter | **0.083 s** |
| One-character plate filter, matching every passage | **0.720 s** |
| Partial plate `123` | **1.032 s** |
| Full plate text `B00123` | **1.944 s** |
| Plate with no matches | **1.967 s** |
| Full plate text, restricted to the last seven days; no matches | **0.044 s** |
| Partial plate on one camera | **0.836 s** |
| Unfiltered page 5,000 | **0.107 s** |

The Plate field always supports substring matching, including when the text is a complete plate. The current query scans passages in the date range and checks their packets; it does not become an indexed exact-match query automatically. Search covers all retained pages and respects Camera/From/To filters. The dashboard's 24-hour chart and the optional history column's lookback do not limit that search.

## Ten-desk HTTP timings

The concurrent test used the unchanged FastAPI staff and camera endpoints on separate loopback listeners. Each of ten simulated desks requested **rows, chart, clock and sound events every five seconds**. Each desk/endpoint allowed only one outstanding request, matching the browser's automatic-refresh behaviour. Six polling cycles ran per scenario.

| Scenario | Live rows median / p95 | Full-plate search median / p95 |
| --- | ---: | ---: |
| Ten monitoring desks | **0.367 / 0.431 s** | — |
| Eight monitoring, two searching | **0.377 / 0.408 s** | **3.174 / 3.272 s** |
| Ten simultaneously searching | — | **9.311 / 9.864 s** |

Here **p95** means 95% of the measured requests finished within that time. Search desks kept the full plate filter applied during automatic polling. Under the ten-searcher workload, **30 refresh opportunities were skipped while an earlier search remained pending**; requests were not stacked for those automatic refreshes. The unladen HTTP full-plate baseline was **1.749 s median**. It is a separate run from the database-only table above.

Throughout the concurrent run, another simulated camera sent a new passage every five seconds, with three JSON packets per passage and a JPEG on the first packet. Independent final SQL counts verified **all 51 accepted packets, 17 passages and 17 images**. Camera POST latency was **0.020 s median / 0.043 s p95**, with a maximum of **0.132 s**. There were **no HTTP errors**. Chart, clock and sound polling each stayed below **0.468 s**. SQLite integrity checking passed after the run. Both isolated listeners and the producer stopped afterwards.

## Excel export timings — 7 December 2026

Application revision `9c1b343` was measured through trusted HTTPS on the offline Windows Server VM, using the same fixed selection of **10,000 passages with 10,000 available photos**.

| Export | End-to-end time | Download |
| --- | ---: | --- |
| Without photos | **1.55 s** | One XLSX, 670,962 bytes |
| With photos | **68.95 s** | One ZIP, two XLSX workbooks, 38,405,140 bytes |

All rows, photo references and JPEGs were verified; non-image data matched between exports. During the photo export, 14 live-row requests took **0.114 s median / 0.218 s p95**, with no row/status request errors. The existing Tester continued sending every five seconds.

This was one sequential run, without photos first, with no cache flush. Timing includes generation, TLS, LAN and local download writes; workbook validation and opening in Excel are excluded. It does not measure ten concurrent desks or production hardware. [Exact ZIP, method and results](validation/windows-server-export-2026-12-07.json).

The whole selection is capped at **10,000 passages**. Photo workbooks split at **5,000 photos or 32 MiB of thumbnails**; the byte limit can require additional parts. Photos are optional and off by default. One export prepares at a time; progress and cancellation remain available while the live log continues.

## Historical search test method and limits

- **Environment:** Windows laptop, eight logical processors, Python 3.15.2, SQLite 3.53.4; one staff server and one camera server using production code.
- **Data:** 360,000 passages spread over 360 days, two camera sources, 20,000 repeated synthetic plate keys, three packets per passage, 10,000 registered keys and 90,000 photo metadata rows. The concurrent run used a separate copy; no workplace registrations, credentials or live database were used.
- **Duration:** approximately **94 seconds total** for the HTTP baseline and three load scenarios. This is a short load sample; the p95 values are observations from that sample.
- **Excluded:** LAN/TLS latency, browser rendering, downloading historical photos, rapidly typing successive searches, imports, exports, purge, backup and long-running/overnight behaviour. New camera photos were small synthetic JPEGs.
- **Conclusion:** ten mainly monitoring desks appear workable on the measured host. Full-history searches become slower as simultaneous searchers increase. Query optimisation remains a possible improvement; deployment timing must be measured on the actual server.

The [sanitised JSON](benchmarks/2026-12-01.json) retains request counts, timings, dataset shape and tested source hashes. It contains no database, captured payload, credential or actual registration list. Performance evidence does not replace the [production readiness review](PRODUCTION-READINESS.md), [hardening steps](HARDENING.md) or witnessed real-camera commissioning.
