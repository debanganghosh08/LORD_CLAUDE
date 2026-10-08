"""Security primitives for the engine.

`env` is one of exactly two modules permitted to read the environment
(ADR 0005). Keeping credential handling in a single package means a reviewer can
audit every path a key can take by reading one directory.
"""

from __future__ import annotations
