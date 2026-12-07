# 大六壬股票与永续合约实战占断

Liuren divination skill for intraday trading of stocks, US-stock perpetuals and crypto perpetuals, trading-only.

本仓库仅包含交易专用的大六壬占断工作流，详见 `SKILL.md`。

## 版本

当前版本：**通用精简版 v3.0**（2026-12-07 同步自 Google Drive）。

- 覆盖股票、美股永续合约、加密货币永续合约。
- 占断前必须运行确定性前置脚本，禁止心算历法与编造行情。

## 流程要点

- 自己排盘发给ai，最好是文字文字版
- 占断前先提供标的、持仓与占问意图，缺项时最多补问 3 个问题。
- 先运行 `scripts/liuren_market_prep.py` 拿到美股时段与休市日历、四柱旬空核验、流时天地盘合冲破空、10 分钟干支刻排表、交易所K 线与 15m ATR(14) 风控锚点、资金费率与基差，再做推演。
- 先盲断定性、后对齐持仓，防止迎合偏见。
- 按 `SKILL.md` 中的双层止损进行风控。
- 仅用于交易占断，不作其他用途。

## 文件

- `SKILL.md`：大六壬股票与永续合约实战占断技能（通用精简版 v3.0）。
- `scripts/liuren_market_prep.py`：确定性前置计算脚本（Python 3.9+，零第三方依赖）。
