# A股分时行情终端

本地运行的A股/ETF分时行情查看器，支持5分钟K线、分时MACD指标、金叉死叉标注，以及MACD金叉买入/死叉卖出策略回测。

## 功能

- 输入任意A股/ETF代码，实时拉取5分钟K线数据（数据源：新浪财经）
- 交互式图表：K线 + 成交量 + MACD(DIF/DEA/红绿柱)
- 自动标注金叉/死叉位置
- MACD回测：统计金叉买入、死叉卖出的胜率、累计收益、盈亏比等
- 键盘左右键快速切换交易日

## 快速开始

```bash
pip install flask requests
python app.py
```

浏览器打开 http://localhost:5210

## 技术栈

- 后端：Flask + 新浪财经API
- 前端：Plotly.js 交互式图表
- 单文件部署，无需数据库
