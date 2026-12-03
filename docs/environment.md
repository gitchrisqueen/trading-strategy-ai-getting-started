# Reproducible environment

The notebooks and strategies need the Trading Strategy framework (`trade-executor`). This repo pins it to one upstream
commit, so a fresh clone builds the same environment as everyone else.

## The pin

| Item | Value |
|---|---|
| Source | https://github.com/tradingstrategy-ai/trade-executor |
| Commit | `28a607a061d3b50c14eecd31ccfa37cbf7442805` (tag `v1487`, committed 2026-12-01) |
| Version string in the commit | `trade-executor` 0.3.2 |
| Python the commit supports | `>=3.11,<3.15` (this repo uses 3.14) |
| Pin file | `requirements-framework.txt` |

Why not a PyPI release: PyPI (https://pypi.org/project/trade-executor/) has `trade-executor` 0.1.0, 0.1.1, 0.2 and 0.3. The newest,
0.3, declares `Requires-Python >=3.10,<3.11`, so it cannot be installed on Python 3.14. The commit above declares
`>=3.11,<3.15`. Its pyproject (https://github.com/tradingstrategy-ai/trade-executor/blob/28a607a061d3b50c14eecd31ccfa37cbf7442805/pyproject.toml)
pulls the data client `trading-strategy` and `web3-ethereum-defi` from a git submodule in the same checkout, which uv and pip fetch themselves.

Why not Poetry: `poetry lock` cannot lock that commit. It tries to build the checkout's path dependencies on the lock machine and stops with
"Source ... does not appear to be a Python project". So the framework is not in `pyproject.toml` or `poetry.lock`; the other dependencies stay there.

## Install

Needs Python 3.14, `git` and network access. The first install clones the framework and its submodules and builds about 260 packages.
It took about 10 minutes on the machine used for the proof below.

```shell
git clone https://github.com/gitchrisqueen/trading-strategy-ai-getting-started.git
cd trading-strategy-ai-getting-started
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements-framework.txt
```

With `pip` instead of `uv`: `python3.14 -m venv .venv && .venv/bin/pip install -r requirements-framework.txt`.

The framework brings Jupyter, pandas and the data client. Start Jupyter from the repository root:

```shell
.venv/bin/python -m jupyter lab
```

### Run the data smoke notebook without a browser

Run from the repository root. The key goes in the environment, never in a file; use your own way of supplying it (a shell prompt that does not
save history, or a secrets manager's run command) in place of the placeholder. `--output-dir` writes the executed copy there and leaves the committed notebook unchanged. Without `--output-dir`, `nbconvert` writes the executed copy beside the input (the committed notebook itself is only overwritten if you add `--inplace`). The coverage numbers drift as new candles arrive, so a later run prints slightly different counts and end dates than `docs/data-coverage.md`.

```shell
TRADING_STRATEGY_API_KEY=<your key> \
BASE_BINANCE_API_URL=https://data-api.binance.vision \
.venv/bin/python -m jupyter nbconvert --to notebook --execute notebooks/supply_demand/data-smoke.ipynb \
  --output-dir /tmp/smoke-out --output smoke-run.ipynb --ExecutePreprocessor.timeout=1800
```

The notebook finds `data_tools` by walking up from its own folder, so the command works from any folder inside the checkout. A first run downloads
the data; later runs use the cache (`TS_CACHE_PATH` sets where).

### Other dependencies of this repository

This change covers the framework only. The other packages in `pyproject.toml` (lightgbm, torch-geometric, and `nbclient ^0.10` for the helper scripts
`jupyter-execute-agent` and `notebook-static-server`) are installed by `poetry install`, which gives a separate environment without the framework (the lock
no longer contains it). Those two helper scripts need both sets of packages, and no environment holding both has been built or tested here, so they are
not covered by this change. For information only: a dry run on 2026-12-03 of `uv pip install -e .` into the framework environment resolved with one
change to it (nbclient 0.11.0 to 0.10.4) and would add lightgbm and torch-geometric. Nothing was installed.

## Roll back this change

The previous setup was a path dependency on a sibling `../trade-executor` checkout, listed in `pyproject.toml` and `poetry.lock`. The old lock recorded only
`trade-executor` version 0.3.2 and that path, no commit. The pinned commit declares the same version string, so it is a valid checkout for the old setup.
To go back, revert the commit that added `requirements-framework.txt` (find it with the first command). The revert restores the old `pyproject.toml` and
`poetry.lock`, so no `poetry lock` is needed:

```shell
git log --oneline --diff-filter=A -- requirements-framework.txt     # the squash-merge commit of the pull request
git revert <sha from the line above>
git clone --recursive https://github.com/tradingstrategy-ai/trade-executor.git ../trade-executor
git -C ../trade-executor checkout 28a607a061d3b50c14eecd31ccfa37cbf7442805
git -C ../trade-executor submodule update --init --recursive
poetry install
```

A rollback does not touch the committed smoke notebook or its outputs, and a headless smoke run never overwrites them unless you pass `--inplace` (see the smoke notebook section; use `--output-dir`). The rollback commands were not run as part of this change; they follow the old README. Only if you later change the sibling checkout's version and need a new
lock, run `poetry lock` and then `poetry install` (not tried here). Never run `poetry lock` against the pinned git commit: it fails with
`Source ... does not appear to be a Python project` (Poetry 2.4.1, 2026-12-03), which is why the lock was changed in the first place. To stay on the
pin and move it instead, change the commit in `requirements-framework.txt`, delete `.venv` and run the install steps again. If the pinned upstream commit
ever disappears, install any commit that declares `Python >=3.11,<3.15` the same way.
