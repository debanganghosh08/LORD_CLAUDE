# engine/: forge, the LORD engine

This directory holds the second LORD product, `forge`, shipped as its own
distribution (`lord-forge`, see `pyproject.toml` here). Where the core
(`lord/`, `plugin/`, distribution `lord-harness`) advises and gates an IDE's
agent, forge owns the loop itself: model calls, retries, tool execution,
budget and sandboxing. LORD is a library to it.

## Relationship to the core

- The dependency is one-way: `forge` may import `lord`; `lord` must never
  import `forge`. Root `tests/test_boundary.py` proves this mechanically and
  also proves that nothing under `engine/` can reach the `lord-harness` wheel
  or the installable plugin bundle.
- Nothing here is loaded by the core, the plugin or the root test run.

## Rules enforced by `tests/test_net_boundary.py`

- Standard library only. No third-party import anywhere under `forge/`.
- `urllib.request`, `urllib.error`, `http.client`, `socket` and `ssl` may be
  imported only by `forge/net/transport.py` (outbound) and `forge/server/`
  (the local listener).
- `subprocess` only under `forge/exec/`.
- `os.environ` and `os.getenv` only in `forge/config.py` and
  `forge/security/env.py`.

## Running the tests

From the repository root:

    python -m pytest -q -p no:cacheprovider engine/tests

The root run (`python -m pytest`) does not collect these tests and this
directory's tests do not collect the root suite.

## Plan

Architecture, phases and gates: `docs/plans/lord-engine-plan.md`
(sections 6.2 and 6.3 for the layout and this boundary).
