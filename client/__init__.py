"""IdleCafe Grid local-yield prototype (issue #5).

This package is a synthetic-load harness, not a GPU client.  It demonstrates
the local stop path (named event, lease expiry, release bookkeeping) that can
be measured on an authorized Windows test machine without any accelerator.
"""
