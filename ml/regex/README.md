# regex: hand-written masking, no Drain3, every matcher compared

A new folder. **Nothing outside it was changed.**

- `sre_mask.py` masks timestamps (ISO, nginx, syslog), UUIDs, trace/span ids, hashes, JWTs, base64, URLs, emails, IPv4/IPv6, EC2 hosts, AWS ids/ARNs, k8s pod names, prefixed ids (`ch_…`, `u_7`), query values, versions, sizes, durations, percentages, floats and numbers.
  It keeps HTTP status codes, exit codes, signals, `status=`/`code` values, `HTTP/1.1` and quoted error text.
  The masked line *is* the template: two lines merge only if they are identical after masking.
- `matchers.py` scores two templates with TF-IDF, word n-gram Jaccard, character 3-gram cosine, fuzzy word edit, fuzzy token set, or the bge-small encoder.
- `bench.py` runs 36 probes against 20 baseline lines and prints every table.

    .venv/bin/python bench.py

Results: COMPARISON.md.
