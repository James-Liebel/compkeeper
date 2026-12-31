# Copyright 2026 James Liebel
# Licensed under the Apache License, Version 2.0. See LICENSE.
from compkeeper.scan import redact


def test_redact_keeps_dotted_names_and_paths() -> None:
    assert redact("pad_token = tokenizer.eos_token") == "pad_token = tokenizer.eos_token"
    line = "key: /kaggle/input/dataset/train.csv"
    assert redact(line) == line


def test_redact_still_masks_secret_values() -> None:
    masked = redact("WANDB_API_KEY=abc123def456ghi789")
    assert "abc123def456ghi789" not in masked
