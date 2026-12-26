# GitHub CI
Branch: `fix/transaction-category-swap` · Local commits only.

## Specs
S1. “añadir en esta rama” — keep the verified category fix in its own commit.
S2. “estoy de acuerdo tambien. Adelante” — resolve `test_index_renders_header_and_footer` without skipping or weakening it.
S3. “un workflow que corra test unitarios en github” — accepted proposal: `.github/workflows/ci.yml`, pushes to main and pull requests targeting main, independent Ruff checks and formatting, full pytest on Python 3.12 with temporary PostgreSQL 16.

## Tasks
T1 [done] S1 · parent · a457493
T2 [done] S2 · worker investigation + parent test · 28fe463
T3 [done] S3 · worker + parent + independent verification · Risk: item 5 (CI) · 35da634

## Log
L1. creo que podriamos a provechar para añadir en esta rama, un workflow que corra test unitarios en github, que te parece?
L2. estoy de acuerdo tambien. Adelante
L3. Browser: repeated HTML swaps kept 33 rows; 597 passed, only tests/test_web.py:280 failed (missing footer), reproduced independently.
L4. Dashboard intentionally overrides the shared footer (d4c4178). Checked both dashboard and cards layout: 20 web tests passed. Ruff format check flagged eight files.
L5. Formatted all eight with identical Python ASTs. Ruff checks passed on 76 files. Full pytest: 598 passed on local Python 3.13 with isolated PostgreSQL 16. Independent verification: 31 workflow assertions passed after separating lint from test. Python 3.12 on GitHub awaits publication.
