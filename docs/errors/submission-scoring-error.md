# Submission Scoring Error

**Symptom.** Your submission was accepted by Kaggle, but scoring failed with `Submission Scoring Error` and no score was recorded.

**What it means.** The submission file itself could not be scored. This is different from a notebook that threw an exception: the notebook ran and produced a file, but Kaggle could not score that file, often because its shape, columns, or values do not match what the competition expects.

**What compkeeper does.** compkeeper records the failed submission and its error, so the run is not mistaken for a scored result. It does not resubmit the same file for you.

**What to do.** Check the submission against the competition's sample submission: same columns, same number of rows, no missing or unexpected values. Fix the file, then submit again. If the file looks correct, check the competition page for a scoring outage before spending another submission.

**See also.** [Notebook threw an exception](notebook-threw-exception.md) · [Submissions left today](submissions-left-today.md)
