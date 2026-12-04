"""Sorrel: a small from-scratch language model family for Shared Canvas, trained and served on Google Colab."""
FAMILY = "Sorrel"
VARIANTS = {
    "sorrel-tiny-scratch": {"label": "Sorrel Tiny (from scratch)", "kind": "scratch", "config": "config_tiny.json"},
    "sorrel-ft-qwen2.5-1.5b": {"label": "Sorrel Assist (fine-tuned Qwen2.5-1.5B, QLoRA)", "kind": "adapter",
                               "base_model": "Qwen/Qwen2.5-1.5B-Instruct", "license": "apache-2.0"},
}
__version__ = "0.1.0"
