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

Needs Python 3.14, `git` and network access. The first install clones the framework and its submodules and builds about 300 packages.
It took about 10 minutes on the machine used for the proof below.

```shell
git clone https://github.com/gitchrisqueen/trading-strategy-ai-getting-started.git
cd trading-strategy-ai-getting-started
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements-framework.txt
```

With `pip` instead of `uv`: `python3.14 -m venv .venv && .venv/bin/pip install -r requirements-framework.txt`.

The framework brings Jupyter, pandas and the data client. Run a notebook from the repository root so that `data_tools` imports:

```shell
.venv/bin/python -m jupyter lab
```

The `poetry install` route installs only the repository's other dependencies (lightgbm, torch-geometric and so on). It was not part of the proof run.

## Trading Strategy API key

Notebooks that download data read the key from the `TRADING_STRATEGY_API_KEY` environment variable. Get a free key at
https://tradingstrategy.ai/trading-view/api. Rules:

- Pass the key in the environment only. Never write it into a notebook cell, a `.env` file inside the repo or a settings file.
- The client can cache the key in `~/.tradingstrategy/settings.json`. The notebooks create the client with `settings_path=None`, which turns that off.
- `TS_CACHE_PATH` (optional) moves the downloaded-data cache.

## Binance data

The framework's Binance loader calls `https://api.binance.com`, which answers HTTP 451 from some regions. The framework reads `BASE_BINANCE_API_URL`
once, when it is imported. Where the default host refuses you, start Jupyter with
`BASE_BINANCE_API_URL=https://data-api.binance.vision`, Binance's public market-data host.

## Tests that need no framework or key

```shell
pip install -r .github/unit-test-requirements.txt
python -m pytest tests -q --ignore=tests/test_notebooks.py --ignore=tests/test_jupyter_execute_agent.py --ignore=tests/test_notebook_static_server.py
```

This is what the `unit-tests` CI check runs.
