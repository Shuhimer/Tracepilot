# Worker startup and input transfer

English | [한국어](runtime-inputs.ko.md)

## Understand the default

Each analysis still gets an isolated Job and an empty working directory. The worker sees all regular inputs by default. File copies in a workspace can refer to the same immutable object. At startup the worker downloads each version once per run, computes the digest while streaming, then creates separate local copies for the other paths. Editing a copy never modifies another path. Independent uploads of equal bytes have different object IDs and are fetched separately.

All paths still count toward workspace quotas. The optimization reduces repeated object transfers, not the disk space needed for all the copies. It never shares input files across Jobs, users or workspaces.

## Defer large files in a focused analysis

1. Apply migration 057 and roll out matching web and worker images. On the **web** deployment, set `TRACEPILOT_DEFER_INPUT_MIB=128` and restart its replicas. Use the same setting on every replica. Omit it or use `0` for full downloads. Positive whole numbers from 1 to 9999 are in MiB.
2. For example, reference `@"Sales data/2026"` in the initial prompt. The worker loads that folder's inputs and all other files under the threshold. Files at or above the threshold outside the selection stay in the captured input manifest. The rule also works for individual files and multiple references. If no path matches a reference, all inputs are downloaded. The rule uses the submitted prompt, not subsequent steering messages.
3. The worker tells Pi how to list and read deferred inputs. They are absent from ordinary directory listings. If a program requires the original path, explicitly mention it in a new run or disable deferral. Direct writes at deferred paths stop finalization. Use a new output path.

These commands run inside the worker, with its existing run-scoped credentials. The helper prints a JSON object mapping deferred paths to sizes in bytes. It streams data to standard output without exposing bucket credentials.

```sh
python "$TRACEPILOT_INPUT_TOOL" list
python "$TRACEPILOT_INPUT_TOOL" cat --offset 0 --length 4096 -- 'archive/old.csv' | head -c 4096
python "$TRACEPILOT_INPUT_TOOL" cat -- 'archive/old.csv' > "$TRACEPILOT_RUNTIME_DIR/old.csv"
```

A range uses a zero-based byte offset and positive byte count. It must fit inside the captured version. S3-compatible storage must honor a single-byte-range GET and return Content-Range. A local store seeks directly. Revoked or canceled runs cannot start another read. Full downloads still require sufficient temporary space. Preserve storage isolation and network policies. Deferral is a performance feature, not a tool access policy.

## Measure changes

Open **Admin console → Operations**. Compare the P50 and P95 startup and workspace preparation times for similar workloads. The 24-hour input totals show planned initial downloads, bytes copied locally, and bytes deferred. Retries replace an individual plan. Failed preparations can still appear. Later on-demand reads, virtual datasets and network overhead are outside the totals. Treat them as planning data rather than billing figures.

Prompt caching uses the sum of cached tokens divided by total input tokens for calls reporting both counts over 24 hours. Counts are capped at input tokens per call. Missing measurements are excluded. Coverage is shown separately, and a dash means there is no measurable denominator. The first-output P95 includes measured calls only.

See [monitoring](monitoring.md) for scraping. The additional series have prefix `tracepilot_` and suffixes `prompt_cache_ratio_24h`, `model_calls_24h`, `model_cache_samples_24h`, `first_output_p95_ms_24h`, `input_download_bytes_24h`, `input_reused_bytes_24h` and `input_deferred_bytes_24h`. Undefined ratios and percentiles are omitted.

Run `python scripts/run-tests.py runtime_inputs` with the [verification setup](verification.md). The fixture times a local worker download, checks the number of simulated object GETs and exercises real HTTP range reads. Measure production latency in staging with the actual storage class and object service.

## Warm capacity

Keep reusing immutable container layers and operator-prepared read-only package caches. TracePilot does not pool live worker containers. A warm worker would have to destroy process state, credentials, package changes, handles, temporary files and mounted input data before another job. Without a verified isolation reset the previous runtime can affect the next user. Prefer pre-pulled images on dedicated nodes when startup time is dominated by image pulls.
