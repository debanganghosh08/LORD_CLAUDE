"""forge: the LORD engine.

LORD (`lord/`, `plugin/`, root distribution `lord-harness`) is a model-agnostic
senior-engineer harness that never calls a model API, never needs a key and
never makes a network call. forge is the second product: an engine that owns
the agent loop itself (model calls, retries, tool execution, budget, sandbox)
and uses LORD as a library for its gates, evidence and memory.

The two live in separate distributions (`lord-harness` and `lord-forge`) so
the core's guarantee stays mechanically true. The dependency is one-way:

    forge may import lord.
    lord must never import forge.

Root `tests/test_boundary.py` enforces the second line; `engine/tests/
test_net_boundary.py` confines the engine's own network, subprocess and
environment access to named modules. See docs/plans/lord-engine-plan.md 6.
"""

__version__ = "0.0.1"
