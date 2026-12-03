# Documentation Directory

This directory contains comprehensive documentation for the Trading Strategy AI Getting Started repository.

## Documentation Files

### Project Setup and Context

- **[PROJECT_CONTEXT.md](./PROJECT_CONTEXT.md)** - Project overview, environment setup instructions, and getting started guide
  - What this repository is for
  - How to set up your development environment
  - How to run the Supply & Demand V1 strategy notebook
  - Where key implementations live
  - Troubleshooting common issues

### Environment and data

- **[environment.md](./environment.md)** - Reproducible install with the pinned framework, API key rules, Binance host note
- **[data-coverage.md](./data-coverage.md)** - Date range, candle count and gaps for the DEX and Binance series the supply/demand plan needs (2026-12-03)
- **[mtf-indicators.md](./mtf-indicators.md)** - Weekly curve, daily trend and 4h zones for supply/demand variant V1, closed bars only, and how to run the indicator load proof
- **[dex-cost-model.md](./dex-cost-model.md)** - DEX cost model (pool fee, price impact from TVL, gas, stop penalty), the 0x/1x/2x sweep, break-even win rate and pool capacity
- **[v1-trades.md](./v1-trades.md)** - Variant V1 trade rules (`decide_trades`), the trade log, the trial ledger and how to run the backtest; one in-sample run (2026-12-03)
- **[v1-baselines.md](./v1-baselines.md)** - Buy-and-hold and random-entry baselines (1,000 seeds) for V1, the exit replay check, how each number is computed, its limits and one in-sample run (2026-12-03)
- **[v1-walk-forward.md](./v1-walk-forward.md)** - The pre-registered walk-forward design for V1 (folds, holdout lock, selection rule, statistics), the runner, how B08 runs it once, its limits and a mechanics demonstration (2026-12-03); no out-of-sample result
- **[v1-go-no-go.md](./v1-go-no-go.md)** - The V1 go/no-go report (task B08): verdict no-go, the section 6 gate item by item, metrics by fold and year, costs, baselines, limits and both runs (2026-12-03); holdout and V2 not run
- **[dex-venue-survey.md](./dex-venue-survey.md)** - Venue and liquidity survey for V1: which Uniswap v3 pools on Arbitrum, Base and Ethereum mainnet can carry it, the selection criteria and the recommendation (2026-12-03)

### Repository Structure

- **[REPO_MAP.md](./REPO_MAP.md)** - Complete map of repository structure
  - Directory layout and organization
  - Key files and their purposes
  - Import patterns for notebooks and tests
  - Developer notes on module resolution

### Performance and Optimization

- **[PERFORMANCE_GUIDE.md](./PERFORMANCE_GUIDE.md)** - Backtesting performance optimization guide ⚡
  - Performance benchmarks and scaling guidelines
  - System requirements and recommendations
  - Code-level optimizations (25x speedup achieved)
  - Troubleshooting slow performance
  - Profiling tools and techniques
  - Memory and CPU optimization tips

### Development Workflow

- **[COPILOT_WORKFLOW.md](./COPILOT_WORKFLOW.md)** - Development guidelines and PR best practices
  - Pre-PR checklist
  - Code style guidelines (Python, Black, line length 999)
  - Testing conventions
  - PR size and scope recommendations
  - Common development tasks with step-by-step guides
  - Git workflow and commit standards

### Trading Strategies

For detailed strategy documentation, see the individual strategy folders:

- **[Supply & Demand V1 Strategy](../strategies/supply_demand_v1/README.md)** - Complete specification and implementation guide
  - Strategy overview and core concepts
  - Candle classification rules
  - Zone detection patterns (DBR/RBD)
  - Multi-timeframe analysis (HTF/ITF/LTF)
  - Scoring system and odds enhancers
  - Entry/stop/target rules
  - Trade management and position sizing
  - Complete workflow with pseudocode
  - How to run backtests
  - Parameter reference

### Legacy Documentation

- **[TradingStrategySpec.md](./TradingStrategySpec.md)** - Original trading strategy specification

## Quick Start

**New to this repository?**

1. Start with [PROJECT_CONTEXT.md](./PROJECT_CONTEXT.md) to understand what this repository is and how to set up your environment
2. Review [REPO_MAP.md](./REPO_MAP.md) to understand the repository structure
3. Read the [Supply & Demand V1 Strategy documentation](../strategies/supply_demand_v1/README.md) to understand the example strategy
4. Check [COPILOT_WORKFLOW.md](./COPILOT_WORKFLOW.md) before contributing

**Want to run a backtest?**

- See [PROJECT_CONTEXT.md](./PROJECT_CONTEXT.md) for quick start instructions
- See [Supply & Demand V1 README](../strategies/supply_demand_v1/README.md) for strategy-specific details

**Contributing?**

- Review [COPILOT_WORKFLOW.md](./COPILOT_WORKFLOW.md) for development guidelines
- Follow the PR checklist and code style guidelines
- Keep PRs small and focused
- Update documentation when behavior changes

## Documentation Maintenance

When updating documentation:

- **PROJECT_CONTEXT.md**: Update when setup instructions or project structure changes
- **REPO_MAP.md**: Update when new files/folders are added or paths change
- **COPILOT_WORKFLOW.md**: Update when development practices or guidelines change
- **Strategy READMEs**: Update in the strategy folder (e.g., `strategies/supply_demand_v1/README.md`) when strategy behavior changes

## Additional Resources

- [Trading Strategy SDK Documentation](https://tradingstrategy.ai/docs/)
- [Trading Strategy Community Discord](https://tradingstrategy.ai/community#discord)
- [Main Repository README](../README.md)
