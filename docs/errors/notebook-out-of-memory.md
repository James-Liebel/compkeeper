# Kaggle notebook ran out of memory

A notebook session has a RAM limit, and a GPU or TPU session also has a GPU memory limit. When the notebook asks
for more memory than the machine has, CUDA reports `CUDA out of memory`, or the kernel is killed and the session
restarts. Either way the version fails.

## Fix

Without ck: lower the batch size or the size of the data you load at once, release what you no longer hold
(`del` large objects, `gc.collect()`), and save checkpoints to `/kaggle/working` so a restart does not lose progress.

With ck: `ck kernels fetch owner/notebook/vN` saves the log of the ended run to
`.ck/kernels/<owner>__<notebook>/v<N>/log.txt`, so you can see where it died before the restart. Then run a smaller
version and save checkpoints to `/kaggle/working`.
