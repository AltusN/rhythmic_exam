# rhythmic/tests — package markers and the scoring ban

Moved here from the root `CLAUDE.md` on 2026-11-14. Loads when working under
`rhythmic/tests/`.

**`tests/` and every subdirectory need an `__init__.py`.** Two different failures
otherwise, both reproduced in this tree rather than recalled:

- **No `__init__.py` anywhere:** pytest's default `prepend` import mode names a module
  by its bare filename, so `tests/scoring/test_smoke.py` and `tests/config/test_smoke.py`
  collide — `import file mismatch`, which aborts collection rather than failing a test.
- **Subdirectories marked but `tests/` not:** worse and less obvious. pytest inserts the
  first unmarked ancestor on `sys.path`, so the module becomes `questions.test_theory`
  and `questions` resolves to **the real app package**. Result:
  `ModuleNotFoundError: No module named 'questions.test_theory'` on eight files at once.
  The test directory name shadowing the package it tests is the trap here.

**`tests/scoring/ruff.toml` re-applies the framework ban to scoring's own tests.**
Ruff resolves the nearest config per file, so `tests/scoring/` cannot inherit
`scoring/ruff.toml` — different subtree. Without that file, a scoring test could
`import django` and nothing would object, which is a hole in exactly the boundary
`scoring/` exists to hold. **Keep the two banned-api lists identical.** The Django test
directories deliberately do not get it — verified with `ruff check --no-cache` in both
places, and note ruff's cache will happily report a stale pass right after you add a
config, so use `--no-cache` when checking that one.
