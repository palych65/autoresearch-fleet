# quantities

A deliberately small library used as the target of the autoresearch-fleet example. `parse_length("5 km")` returns
metres. It starts out knowing three units; the fleet's job is to make it better without breaking it.

    python -m unittest discover -s tests       # the guard
    python bench/accuracy.py <cases folder>    # the pinned metric
    python bench/doc_coverage.py               # documentation coverage (doctests that pass)
