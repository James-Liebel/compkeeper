# Notebook out of memory (CUDA OOM / RAM restart)

The notebook ran out of memory while running. On a GPU this shows up as a CUDA out-of-memory error; on CPU the session may be killed and restarted when RAM runs out. Either way the run produces no submission.

## What it means

Something in the notebook asked for more memory than the session has: a batch or model too large for the GPU, a dataset loaded whole into RAM, or memory that grows across folds or epochs without being freed. It is a sizing problem in the notebook, not a Kaggle outage.

## Fix without compkeeper

1. Shrink the largest allocation first: smaller batch size, fewer workers, or a smaller model.
2. Load data in chunks or with lighter dtypes instead of holding the whole dataset in RAM.
3. Free memory between folds or epochs (`del` large objects, clear the CUDA cache) so usage does not grow across the run.
4. Re-run interactively and watch memory before committing to a full run.

## Fix with compkeeper

compkeeper records the failed run and its error in the log, so an out-of-memory run is not mistaken for a scored result. It does not shrink your batch or resubmit for you: fix the sizing, then push again with `ck push`.
