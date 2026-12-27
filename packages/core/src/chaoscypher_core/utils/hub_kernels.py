# Copyright (C) 2024-2026 Chaos Cypher, Inc.
# SPDX-License-Identifier: AGPL-3.0-only

"""Keep transformers from fetching compiled code when a local model loads.

Since 5.25, transformers turns "hub kernels" on by default: loading a model on
a GPU (CUDA, ROCm or XPU) downloads compiled kernels from the Hugging Face Hub
and runs them in place of the PyTorch layers. A model load should fetch the
model the user named and nothing else, so every loader of a local model calls
:func:`disable_hub_kernels` first. An operator who wants the kernels sets
``USE_HUB_KERNELS=YES`` in the environment.
"""

from __future__ import annotations

import os


def disable_hub_kernels() -> None:
    """Turn transformers' hub kernels off unless the environment already chose.

    Call before loading any model through sentence-transformers or
    transformers; transformers reads the variable at each load.
    """
    os.environ.setdefault("USE_HUB_KERNELS", "NO")


__all__ = ["disable_hub_kernels"]
