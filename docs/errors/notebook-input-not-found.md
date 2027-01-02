# Kaggle notebook can't find a file in /kaggle/input

`FileNotFoundError: [Errno 2] No such file or directory: '/kaggle/input/...'`, `OSError: ... is not a valid model
identifier`, or no error at all while the run quietly uses something else: the notebook reads a folder under
`/kaggle/input` that isn't mounted.

Kaggle only mounts the sources listed in the notebook's settings (in `kernel-metadata.json`: `dataset_sources`,
`model_sources`, `competition_sources` and `kernel_sources`). It doesn't warn when the code reads one that isn't
listed, so a push from the command line runs anyway. The run then crashes when it gets there (sometimes hours in, with
the GPU time spent), or code with a fallback carries on without it.

Each source has a fixed folder:

| Source in kernel-metadata.json | Folder (current layout) | Folder (older notebooks) |
|---|---|---|
| `competition_sources: ["titanic"]` | `/kaggle/input/competitions/titanic` | `/kaggle/input/titanic` |
| `dataset_sources: ["alice/my-data"]` | `/kaggle/input/datasets/alice/my-data` | `/kaggle/input/my-data` |
| `model_sources: ["alice/enc/pytorch/base/2"]` | `/kaggle/input/models/alice/enc/pytorch/base/2` | `/kaggle/input/enc/pytorch/base/2` |
| `kernel_sources: ["alice/train-nb"]` | `/kaggle/input/notebooks/alice/train-nb` | `/kaggle/input/train-nb` |

A model source names one version. If the code reads version 3 and version 2 is attached, the folder for 3 isn't there.

## Fix

Without ck: compare every `/kaggle/input/...` path in the code with the lists in `kernel-metadata.json` before each
push, and in the notebook run `!ls /kaggle/input/*` as the first cell to see what is mounted.

With ck: run this before `kaggle kernels push`:

```bash
ck preflight path/to/notebook-folder            # local files only
ck preflight path/to/notebook-folder --remote   # also asks Kaggle that each source and file exists (read-only)
```

It lists every path the code reads that no attached source mounts, with the line to add, and exits with code 2 so a
script can stop before the push.
