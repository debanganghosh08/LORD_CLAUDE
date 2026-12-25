## What and why

<!-- One or two sentences. Link the issue if there is one. -->

## How it was checked

<!-- Paste the Verification block from `python -m lord verify --run`, or the test output. -->

## Checklist

- [ ] I searched for existing code first (`python -m lord reuse "<behaviour>"`)
- [ ] The change stays within what the description says
- [ ] New behaviour has a test, and both suites that it touches pass
- [ ] `lord/` and `plugin/` still use only the Python standard library, with no model API and no network
- [ ] Docs are updated, and nothing untested is described as tested
