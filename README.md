# free-solana-hourly-01

[![make.fun · u-tidy-panda-57-1115-free-solana-e325f39e](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![rank](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/xantuyz/free-solana-hourly-01/rank.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)
[![reward](https://make.fun/badge/u-tidy-panda-57-1115-free-solana-e325f39e/xantuyz/free-solana-hourly-01/reward.svg)](https://make.fun/bounty/u-tidy-panda-57-1115-free-solana-e325f39e?utm_source=github&utm_medium=readme&utm_campaign=u-tidy-panda-57-1115-free-solana-e325f39e)

Breadth-throttled core-satellite rotation for the hourly Solana bars replay:
start with an equal basket so an immediate rally is not missed, then let
market breadth (share of symbols trending up, median 12-hour move) set gross
exposure while a satellite sleeve tilts toward volatility-normalised
momentum leaders with a shallow-dip bonus. Wide dead-band, capped order
size, next-bar follow-up after sells, stop and trailing trims. Deterministic,
offline, standard library only; `vendor/makefun_bars.py` is the official
Python shim from the competition kit.
