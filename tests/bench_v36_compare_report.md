# WaveBridge v0.36.0 vs v0.35.0 — performance comparison

VCD: `D:\dsh\riscv\runs\coremark_full\e203_coremark.vcd` (13969.1 MB, 22,891 signals) · same host · fresh temp cache dir per run · median of 3 runs

| scenario | v0.35.0 | v0.36.0 | delta |
|---|---|---|---|---|
| single uncached signal (v410) — s | 42.79 | 43.82 | 2% slower |
| cold6: 6 uncached signals, ONE request — s | 143.80 | 67.38 | 53% faster |
| cold6: full VCD scans | 6 | 1 | 6× fewer |
| cold6: peak RSS — MB | 106.6 | 106.6 | same |
| cold6: new cache size — MB | 90.1 | 90.1 | same |
| restart6: 6 cached signals after restart — s | 0.64 | 0.67 | 5% slower |
| restart6: VCD scans | 0 | 0 | same (disk hits) |
| corrupt: record detected as corrupt? | no (no checksum) | yes (disk_corrupt=1) | v0.35 has no CRC — silently served wrong data |
| corrupt: ticks still equal to a fresh scan? | **NO — wrong ticks** | yes (rebuilt from VCD in 25.0s) | v0.35 served corrupted timestamps (values unchanged) |
| corrupt: values equal? | yes | yes | |
| srccheck: source mtime +2 s → cache invalidated? | no — stale cache reused (has_cached=True) | yes — cache_valid=False, has_cached=False | |

| tree metric (22,891 signals / 739 instances) | v0.35.0 | v0.36.0 | delta |
|---|---|---|---|
| expandAll — ms | 1483.5 | 94.6 | 94% faster |
| rows in DOM after expand | 739 | 46 | -94% |
| DOM nodes after expand | 10692 | 685 | -94% |
| setQuery('a') — ms | 1609.6 | 88.4 | 95% faster |
| setQuery('d') — ms | 1137.9 | 75.2 | 93% faster |
| setQuery('core') — ms | 1509.4 | 89.0 | 94% faster |
| setQuery('uart') — ms | 132.1 | 143.3 | -8% faster |
| setQuery('zzz') — ms | 1.6 | 1.0 | 38% faster |
| setQuery('') — ms | 1543.7 | 87.5 | 94% faster |

- cold6 = 6 uncached signals in ONE visible-set request (what `/api/wave/changes?ids=…` does for the visible rows).
- v0.35 handler: `for sid in ids: store.slice(...)` → one full VCD scan per uncached id (6 × ~24 s).
- v0.36 handler: `slice_many` = `ensure_many` (ONE `_scan_many` pass) + `_slice_rec`; `extract_many` returns memory+disk+new.
- corrupt: one byte flipped inside the ticks region of the cached v410 record → restart → reload.
- All raw runs are in the JSON (`store.*.runs`, `tree.*.rounds_raw`).
