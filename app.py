#!/usr/bin/env python3
"""
A股分时行情 + MACD + 金叉死叉回测 本地服务
启动方式: python3 app.py
访问地址: http://localhost:5210
"""

import json
import re
import requests
from flask import Flask, jsonify, request, render_template_string

app = Flask(__name__)

# ── 配置 ──
SINA_KLINE_URL = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
SINA_REALTIME_URL = "https://hq.sinajs.cn/list="
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    "Referer": "https://finance.sina.com.cn"
}


def code_to_symbol(code: str) -> str:
    code = code.strip()
    if code.startswith(("sh", "sz", "SH", "SZ")):
        return code.lower()
    if re.match(r"^\d{6}$", code):
        if code.startswith(("5", "6", "9")):
            return f"sh{code}"
        else:
            return f"sz{code}"
    return code.lower()


def get_stock_name(symbol: str) -> str:
    try:
        r = requests.get(SINA_REALTIME_URL + symbol,
                         headers={**HEADERS, "Referer": "https://finance.sina.com.cn"}, timeout=8)
        r.encoding = "gbk"
        match = re.search(r'"([^"]*)"', r.text)
        if match:
            fields = match.group(1).split(",")
            if fields and fields[0]:
                return fields[0]
    except Exception:
        pass
    return symbol.upper()


def fetch_kline(symbol: str, scale: int = 5, datalen: int = 5000) -> list:
    params = {"symbol": symbol, "scale": str(scale), "ma": "no", "datalen": str(datalen)}
    r = requests.get(SINA_KLINE_URL, params=params, headers=HEADERS, timeout=20)
    r.raise_for_status()
    data = json.loads(r.text)
    return data if data else []


def calc_macd(closes, fast=12, slow=26, signal=9):
    def ema(data, span):
        result = [data[0]]
        k = 2 / (span + 1)
        for i in range(1, len(data)):
            result.append(data[i] * k + result[-1] * (1 - k))
        return result
    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    dif = [f - s for f, s in zip(ema_fast, ema_slow)]
    dea = ema(dif, signal)
    hist = [2 * (d - e) for d, e in zip(dif, dea)]
    return dif, dea, hist


def process_data(raw: list, year: int = 2026) -> dict:
    filtered = [d for d in raw if d["day"].startswith(str(year))]
    if not filtered:
        filtered = raw

    from collections import OrderedDict
    days_data = OrderedDict()
    for item in filtered:
        date = item["day"][:10]
        if date not in days_data:
            days_data[date] = []
        days_data[date].append(item)

    result = {"days": {}, "meta": {}, "dates": []}
    prev_close = None

    for date, items in days_data.items():
        if len(items) < 3:
            continue
        times = [it["day"][11:16] for it in items]
        opens = [float(it["open"]) for it in items]
        highs = [float(it["high"]) for it in items]
        lows = [float(it["low"]) for it in items]
        closes = [float(it["close"]) for it in items]
        volumes = [float(it["volume"]) for it in items]

        dif_list, dea_list, hist_list = calc_macd(closes)

        result["days"][date] = {
            "time": times,
            "open": [round(x, 4) for x in opens],
            "high": [round(x, 4) for x in highs],
            "low": [round(x, 4) for x in lows],
            "close": [round(x, 4) for x in closes],
            "volume": volumes,
            "DIF": [round(x, 6) for x in dif_list],
            "DEA": [round(x, 6) for x in dea_list],
            "MACD_hist": [round(x, 6) for x in hist_list],
        }

        day_open = opens[0]
        day_close = closes[-1]
        day_high = max(highs)
        day_low = min(lows)
        day_vol = sum(volumes)
        chg = round((day_close - prev_close) / prev_close * 100, 2) if prev_close else 0.0

        result["meta"][date] = {
            "open": round(day_open, 4), "close": round(day_close, 4),
            "high": round(day_high, 4), "low": round(day_low, 4),
            "volume": day_vol, "change": chg,
            "prev_close": round(prev_close, 4) if prev_close else None,
        }
        result["dates"].append(date)
        prev_close = day_close

    return result


# ── 回测引擎 ──
def run_backtest(raw: list, year: int = 2026, fast=12, slow=26, signal=9, start_date=None, end_date=None, force_close=True):
    """
    逐日分时MACD回测.
    force_close=True: 尾盘无死叉则强制平仓(不隔夜)
    force_close=False: 持仓过夜, 次日继续等死叉卖出
    """
    from collections import OrderedDict

    filtered = [d for d in raw if d["day"].startswith(str(year))]
    if not filtered:
        filtered = raw

    if start_date:
        filtered = [d for d in filtered if d["day"][:10] >= start_date]
    if end_date:
        filtered = [d for d in filtered if d["day"][:10] <= end_date]

    # 按日分组
    days_data = OrderedDict()
    for item in filtered:
        date = item["day"][:10]
        if date not in days_data:
            days_data[date] = []
        days_data[date].append(item)

    trades = []
    trade_id = 0
    holding = False
    buy_info = None

    for date, items in days_data.items():
        if len(items) < 5:
            continue

        datetimes = [it["day"] for it in items]
        opens = [float(it["open"]) for it in items]
        closes = [float(it["close"]) for it in items]

        # 每日独立计算MACD
        dif, dea, hist = calc_macd(closes, fast, slow, signal)

        for i in range(1, len(dif)):
            prev_diff = dif[i - 1] - dea[i - 1]
            curr_diff = dif[i] - dea[i]

            if not holding and prev_diff <= 0 and curr_diff > 0:
                buy_info = {
                    "signal_time": datetimes[i],
                    "buy_time": datetimes[i],
                    "buy_price": round(opens[i], 4),
                }
                holding = True

            elif holding and prev_diff >= 0 and curr_diff < 0:
                sell_price = round(opens[i], 4)
                sell_time = datetimes[i]
                pnl = round((sell_price - buy_info["buy_price"]) / buy_info["buy_price"] * 100, 2)
                trade_id += 1
                trades.append({
                    "id": trade_id,
                    "buy_time": buy_info["buy_time"],
                    "buy_price": buy_info["buy_price"],
                    "sell_time": sell_time,
                    "sell_price": sell_price,
                    "pnl": pnl,
                    "win": pnl > 0,
                })
                holding = False
                buy_info = None

        # 当日收盘仍持仓
        if holding and buy_info and force_close:
            sell_price = round(closes[-1], 4)
            pnl = round((sell_price - buy_info["buy_price"]) / buy_info["buy_price"] * 100, 2)
            trade_id += 1
            trades.append({
                "id": trade_id,
                "buy_time": buy_info["buy_time"],
                "buy_price": buy_info["buy_price"],
                "sell_time": datetimes[-1] + " (尾盘平仓)",
                "sell_price": sell_price,
                "pnl": pnl,
                "win": pnl > 0,
                "forced": True,
            })
            holding = False
            buy_info = None
        # force_close=False 时 holding 和 buy_info 保留到下一个交易日

    # 最后一天结束仍持仓 (仅 force_close=False 时可能出现)
    if holding and buy_info:
        # 取最后一个交易日的收盘价
        last_items = list(days_data.values())[-1]
        sell_price = round(float(last_items[-1]["close"]), 4)
        sell_time = last_items[-1]["day"]
        pnl = round((sell_price - buy_info["buy_price"]) / buy_info["buy_price"] * 100, 2)
        trade_id += 1
        trades.append({
            "id": trade_id,
            "buy_time": buy_info["buy_time"],
            "buy_price": buy_info["buy_price"],
            "sell_time": sell_time + " (持仓中)",
            "sell_price": sell_price,
            "pnl": pnl,
            "win": pnl > 0,
            "open": True,
        })

    # 统计
    total = len(trades)
    if total == 0:
        return {"trades": [], "stats": {"total": 0, "message": "该区间内无交叉信号"}}

    wins = sum(1 for t in trades if t["win"])
    losses = total - wins
    win_rate = round(wins / total * 100, 1)
    pnls = [t["pnl"] for t in trades]
    avg_pnl = round(sum(pnls) / total, 2)
    max_win = round(max(pnls), 2)
    max_loss = round(min(pnls), 2)

    # 累计收益 (复利)
    cum = 1.0
    for p in pnls:
        cum *= (1 + p / 100)
    total_return = round((cum - 1) * 100, 2)

    # 最大连胜 / 连败
    max_consec_win = max_consec_loss = 0
    cw = cl = 0
    for t in trades:
        if t["win"]:
            cw += 1; cl = 0
            max_consec_win = max(max_consec_win, cw)
        else:
            cl += 1; cw = 0
            max_consec_loss = max(max_consec_loss, cl)

    # 盈亏比
    avg_win = round(sum(p for p in pnls if p > 0) / wins, 2) if wins else 0
    avg_loss = round(sum(p for p in pnls if p <= 0) / losses, 2) if losses else 0
    profit_loss_ratio = round(abs(avg_win / avg_loss), 2) if avg_loss != 0 else float('inf')

    stats = {
        "total": total,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
        "avg_pnl": avg_pnl,
        "total_return": total_return,
        "max_win": max_win,
        "max_loss": max_loss,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_loss_ratio": profit_loss_ratio,
        "max_consec_win": max_consec_win,
        "max_consec_loss": max_consec_loss,
    }

    return {"trades": trades, "stats": stats}


# ── API 路由 ──

@app.route("/api/query")
def api_query():
    code = request.args.get("code", "").strip()
    if not code:
        return jsonify({"error": "请输入股票代码"}), 400
    symbol = code_to_symbol(code)
    name = get_stock_name(symbol)
    try:
        raw = fetch_kline(symbol, scale=5, datalen=5000)
    except Exception as e:
        return jsonify({"error": f"数据获取失败: {str(e)}"}), 500
    if not raw:
        return jsonify({"error": f"未获取到 {symbol} 的数据，请检查代码是否正确"}), 404
    data = process_data(raw)
    if not data["dates"]:
        return jsonify({"error": "无有效交易数据"}), 404
    data["symbol"] = symbol
    data["name"] = name
    return jsonify(data)


@app.route("/api/backtest")
def api_backtest():
    code = request.args.get("code", "").strip()
    if not code:
        return jsonify({"error": "请输入股票代码"}), 400
    symbol = code_to_symbol(code)
    name = get_stock_name(symbol)
    start_date = request.args.get("start", "").strip() or None
    end_date = request.args.get("end", "").strip() or None
    force_close = request.args.get("force_close", "1").strip() != "0"
    try:
        raw = fetch_kline(symbol, scale=5, datalen=5000)
    except Exception as e:
        return jsonify({"error": f"数据获取失败: {str(e)}"}), 500
    if not raw:
        return jsonify({"error": f"未获取到 {symbol} 的数据"}), 404

    result = run_backtest(raw, start_date=start_date, end_date=end_date, force_close=force_close)
    result["symbol"] = symbol
    result["name"] = name
    # 返回可用日期范围供前端使用
    all_dates = sorted(set(d["day"][:10] for d in raw if d["day"].startswith("2026")))
    result["date_range"] = {"min": all_dates[0], "max": all_dates[-1]} if all_dates else {}
    return jsonify(result)


@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE)


# ── HTML 模板 ──
HTML_TEMPLATE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>A股分时行情终端</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=DM+Mono:wght@400;500&family=Outfit:wght@300;400;500;600;700&display=swap" rel="stylesheet">
<script src="https://cdnjs.cloudflare.com/ajax/libs/plotly.js/2.35.0/plotly.min.js"></script>
<style>
  *, *::before, *::after { margin: 0; padding: 0; box-sizing: border-box; }

  :root {
    --bg-primary: #080b12;
    --bg-secondary: #0d1117;
    --bg-card: #131920;
    --bg-hover: #1a2230;
    --bg-active: #1c2a3a;
    --border: #1e2a3a;
    --border-light: #263040;
    --text-primary: #e2e8f0;
    --text-secondary: #8899aa;
    --text-muted: #4a5a6a;
    --red: #f6465d;
    --red-dim: rgba(246,70,93,0.15);
    --green: #0ecb81;
    --green-dim: rgba(14,203,129,0.15);
    --cyan: #22d3ee;
    --amber: #f59e0b;
    --accent: #3b82f6;
    --accent-dim: rgba(59,130,246,0.12);
  }

  html, body { height: 100%; overflow: hidden; }
  body {
    font-family: 'Outfit', -apple-system, sans-serif;
    background: var(--bg-primary);
    color: var(--text-primary);
    display: flex; flex-direction: column;
  }

  /* ── Header ── */
  .header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 12px 24px; background: var(--bg-secondary);
    border-bottom: 1px solid var(--border); flex-shrink: 0; gap: 16px;
  }
  .header-left { display: flex; align-items: center; gap: 16px; }
  .logo-badge {
    background: linear-gradient(135deg, var(--accent), #6366f1);
    color: white; font-weight: 700; font-size: 13px;
    padding: 6px 12px; border-radius: 6px; letter-spacing: 0.5px;
    font-family: 'DM Mono', monospace;
  }
  .etf-name { font-size: 17px; font-weight: 600; }
  .etf-code { color: var(--text-secondary); font-size: 13px; font-family: 'DM Mono', monospace; }

  /* Search + Backtest */
  .search-box { display: flex; align-items: center; gap: 8px; }
  .search-input {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 14px; color: var(--text-primary); font-family: 'DM Mono', monospace;
    font-size: 14px; width: 160px; outline: none; transition: border-color 0.2s, box-shadow 0.2s;
  }
  .search-input::placeholder { color: var(--text-muted); }
  .search-input:focus { border-color: var(--accent); box-shadow: 0 0 0 3px var(--accent-dim); }

  .btn-primary {
    background: var(--accent); border: none; color: white;
    padding: 8px 16px; border-radius: 8px; font-size: 13px; font-weight: 600;
    cursor: pointer; transition: opacity 0.15s; font-family: 'Outfit', sans-serif;
  }
  .btn-primary:hover { opacity: 0.85; }
  .btn-primary:disabled { opacity: 0.4; cursor: not-allowed; }

  .btn-backtest {
    background: transparent; border: 1px solid var(--amber); color: var(--amber);
    padding: 8px 14px; border-radius: 8px; font-size: 13px; font-weight: 600;
    cursor: pointer; transition: all 0.15s; font-family: 'Outfit', sans-serif;
  }
  .btn-backtest:hover { background: rgba(245,158,11,0.1); }
  .btn-backtest:disabled { opacity: 0.4; cursor: not-allowed; }

  .stats-bar { display: flex; align-items: center; gap: 6px; }
  .stat-item {
    display: flex; flex-direction: column; align-items: flex-end;
    padding: 4px 14px; border-right: 1px solid var(--border);
  }
  .stat-item:last-child { border-right: none; }
  .stat-label { font-size: 10px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 1px; font-weight: 500; }
  .stat-value { font-family: 'DM Mono', monospace; font-size: 15px; font-weight: 500; margin-top: 1px; }

  /* ── Date Nav ── */
  .date-nav {
    display: flex; align-items: center; padding: 0 24px;
    background: var(--bg-secondary); border-bottom: 1px solid var(--border);
    flex-shrink: 0; gap: 8px; height: 52px;
  }
  .nav-btn {
    background: none; border: 1px solid var(--border); color: var(--text-secondary);
    cursor: pointer; padding: 6px 10px; border-radius: 6px; font-size: 14px;
    transition: all 0.15s; display: flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .nav-btn:hover { background: var(--bg-hover); color: var(--text-primary); border-color: var(--border-light); }
  .date-strip-wrap {
    flex: 1; overflow: hidden; position: relative;
    mask-image: linear-gradient(to right, transparent, black 40px, black calc(100% - 40px), transparent);
    -webkit-mask-image: linear-gradient(to right, transparent, black 40px, black calc(100% - 40px), transparent);
  }
  .date-strip { display: flex; gap: 4px; overflow-x: auto; scroll-behavior: smooth; scrollbar-width: none; padding: 0 36px; }
  .date-strip::-webkit-scrollbar { display: none; }
  .date-chip {
    flex-shrink: 0; padding: 6px 12px; border-radius: 6px;
    font-family: 'DM Mono', monospace; font-size: 12px; color: var(--text-secondary);
    cursor: pointer; transition: all 0.15s; border: 1px solid transparent; white-space: nowrap; position: relative;
  }
  .date-chip:hover { background: var(--bg-hover); color: var(--text-primary); }
  .date-chip.active { background: var(--accent-dim); color: var(--accent); border-color: var(--accent); font-weight: 500; }
  .date-chip.is-up::after, .date-chip.is-down::after {
    content: ''; position: absolute; bottom: 2px; left: 50%; transform: translateX(-50%); width: 14px; height: 2px; border-radius: 1px;
  }
  .date-chip.is-up::after { background: var(--red); }
  .date-chip.is-down::after { background: var(--green); }
  .month-label { flex-shrink: 0; font-size: 10px; font-weight: 600; color: var(--text-muted); letter-spacing: 1.5px; padding: 6px 8px; }
  .current-date-display { font-family: 'DM Mono', monospace; font-size: 15px; font-weight: 500; padding: 0 8px; flex-shrink: 0; min-width: 110px; text-align: center; }
  .weekday { font-size: 11px; color: var(--text-muted); margin-left: 6px; font-family: 'Outfit', sans-serif; }

  /* ── Main Content ── */
  .main-content { flex: 1; display: flex; overflow: hidden; position: relative; }

  .chart-area { flex: 1; padding: 16px 20px 10px; overflow: hidden; display: flex; flex-direction: column; position: relative; }
  #chart { flex: 1; width: 100%; border-radius: 8px; overflow: hidden; }

  /* ── Welcome ── */
  .welcome {
    position: absolute; inset: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 16px; z-index: 5;
  }
  .welcome.hidden { display: none; }
  .welcome-icon {
    width: 64px; height: 64px; border-radius: 16px;
    background: linear-gradient(135deg, var(--accent), #6366f1);
    display: flex; align-items: center; justify-content: center; font-size: 28px; margin-bottom: 8px;
  }
  .welcome h2 { font-size: 22px; font-weight: 600; }
  .welcome p { color: var(--text-secondary); font-size: 14px; max-width: 400px; text-align: center; line-height: 1.6; }
  .quick-codes { display: flex; gap: 8px; margin-top: 12px; flex-wrap: wrap; justify-content: center; }
  .quick-code {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px;
    padding: 8px 16px; color: var(--text-secondary); font-family: 'DM Mono', monospace;
    font-size: 13px; cursor: pointer; transition: all 0.15s;
  }
  .quick-code:hover { background: var(--bg-hover); color: var(--text-primary); border-color: var(--border-light); }
  .quick-code span { color: var(--text-muted); font-size: 11px; font-family: 'Outfit', sans-serif; margin-left: 6px; }

  /* Loading */
  .loading-overlay {
    position: absolute; inset: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; background: rgba(8,11,18,0.85);
    z-index: 20; opacity: 0; pointer-events: none; transition: opacity 0.2s; gap: 12px;
  }
  .loading-overlay.show { opacity: 1; pointer-events: auto; }
  .spinner { width: 32px; height: 32px; border: 2.5px solid var(--border); border-top-color: var(--accent); border-radius: 50%; animation: spin 0.8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .loading-text { font-size: 13px; color: var(--text-secondary); }

  .toast {
    position: fixed; top: 80px; left: 50%; transform: translateX(-50%) translateY(-20px);
    background: #2d1215; border: 1px solid var(--red); color: var(--red);
    padding: 10px 20px; border-radius: 8px; font-size: 13px; z-index: 100;
    opacity: 0; pointer-events: none; transition: all 0.3s;
  }
  .toast.show { opacity: 1; transform: translateX(-50%) translateY(0); pointer-events: auto; }

  .kbd-hint {
    position: fixed; bottom: 14px; right: 24px; display: flex; gap: 8px;
    align-items: center; font-size: 11px; color: var(--text-muted); z-index: 100;
  }
  kbd {
    display: inline-flex; align-items: center; justify-content: center; min-width: 24px;
    padding: 2px 6px; background: var(--bg-card); border: 1px solid var(--border);
    border-radius: 4px; font-family: 'DM Mono', monospace; font-size: 11px; color: var(--text-secondary);
  }

  /* ── Backtest Panel ── */
  .bt-panel {
    width: 420px; flex-shrink: 0; background: var(--bg-secondary);
    border-left: 1px solid var(--border); display: flex; flex-direction: column;
    transform: translateX(100%); transition: transform 0.3s cubic-bezier(0.4, 0, 0.2, 1);
    position: absolute; right: 0; top: 0; bottom: 0; z-index: 15;
  }
  .bt-panel.open { transform: translateX(0); }

  .bt-panel-head {
    display: flex; align-items: center; justify-content: space-between;
    padding: 16px 20px; border-bottom: 1px solid var(--border); flex-shrink: 0;
  }
  .bt-panel-head h3 { font-size: 15px; font-weight: 600; }
  .bt-close {
    background: none; border: none; color: var(--text-muted); font-size: 20px;
    cursor: pointer; padding: 4px 8px; border-radius: 4px; line-height: 1;
  }
  .bt-close:hover { color: var(--text-primary); background: var(--bg-hover); }

  /* Date filter */
  .bt-date-filter {
    padding: 12px 20px; border-bottom: 1px solid var(--border);
    display: flex; flex-direction: column; gap: 8px; flex-shrink: 0;
  }
  .bt-date-row {
    display: flex; align-items: center; gap: 8px;
  }
  .bt-date-row label {
    font-size: 11px; color: var(--text-muted); display: flex; flex-direction: column; gap: 3px; flex: 1;
  }
  .bt-date-input {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 6px;
    padding: 6px 8px; color: var(--text-primary); font-family: 'DM Mono', monospace;
    font-size: 12px; outline: none; width: 100%; color-scheme: dark;
  }
  .bt-date-input:focus { border-color: var(--accent); }
  .bt-date-sep { color: var(--text-muted); font-size: 14px; padding-top: 14px; }
  .bt-run-btn { padding: 6px 14px; font-size: 12px; margin-top: 14px; flex-shrink: 0; }

  .bt-date-shortcuts { display: flex; gap: 6px; }
  .bt-shortcut {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 5px;
    padding: 4px 10px; color: var(--text-secondary); font-size: 11px;
    cursor: pointer; transition: all 0.15s; font-family: 'Outfit', sans-serif;
  }
  .bt-shortcut:hover { background: var(--bg-hover); color: var(--text-primary); }
  .bt-shortcut.active { background: var(--accent-dim); color: var(--accent); border-color: var(--accent); }

  .bt-options-row {
    display: flex; align-items: center; justify-content: space-between;
    padding: 0 20px 10px; border-bottom: 1px solid var(--border); flex-shrink: 0;
  }
  .bt-toggle-wrap {
    display: flex; align-items: center; gap: 8px; font-size: 12px; color: var(--text-secondary);
  }
  .bt-toggle {
    position: relative; width: 36px; height: 20px; cursor: pointer;
  }
  .bt-toggle input { opacity: 0; width: 0; height: 0; }
  .bt-toggle .slider {
    position: absolute; inset: 0; background: var(--border); border-radius: 10px; transition: 0.2s;
  }
  .bt-toggle .slider::before {
    content: ''; position: absolute; width: 14px; height: 14px; left: 3px; bottom: 3px;
    background: var(--text-secondary); border-radius: 50%; transition: 0.2s;
  }
  .bt-toggle input:checked + .slider { background: var(--accent); }
  .bt-toggle input:checked + .slider::before { transform: translateX(16px); background: white; }

  .bt-body { flex: 1; overflow-y: auto; padding: 16px 20px; scrollbar-width: thin; scrollbar-color: var(--border) transparent; }

  /* Stats Grid */
  .bt-stats {
    display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 10px; margin-bottom: 20px;
  }
  .bt-stat-card {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px 12px; display: flex; flex-direction: column; gap: 2px;
  }
  .bt-stat-card.highlight { border-color: var(--amber); background: rgba(245,158,11,0.05); }
  .bt-stat-card .label { font-size: 10px; color: var(--text-muted); text-transform: uppercase; letter-spacing: 0.8px; }
  .bt-stat-card .value { font-family: 'DM Mono', monospace; font-size: 16px; font-weight: 600; }

  .bt-section-title {
    font-size: 12px; font-weight: 600; color: var(--text-muted); text-transform: uppercase;
    letter-spacing: 1px; margin-bottom: 10px; padding-bottom: 6px; border-bottom: 1px solid var(--border);
  }

  /* Trade List */
  .bt-trade-list { display: flex; flex-direction: column; gap: 6px; }

  .bt-trade {
    background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px 12px; display: flex; flex-direction: column; gap: 6px;
    cursor: default; transition: border-color 0.15s;
  }
  .bt-trade:hover { border-color: var(--border-light); }
  .bt-trade.win { border-left: 3px solid var(--red); }
  .bt-trade.loss { border-left: 3px solid var(--green); }
  .bt-trade.open-pos { border-left: 3px solid var(--amber); }

  .bt-trade-header { display: flex; justify-content: space-between; align-items: center; }
  .bt-trade-id { font-size: 11px; color: var(--text-muted); font-family: 'DM Mono', monospace; }
  .bt-trade-pnl { font-family: 'DM Mono', monospace; font-size: 14px; font-weight: 600; }

  .bt-trade-row { display: flex; justify-content: space-between; font-size: 12px; }
  .bt-trade-label { color: var(--text-muted); }
  .bt-trade-val { font-family: 'DM Mono', monospace; color: var(--text-secondary); }

  /* Win rate ring */
  .bt-ring-wrap { display: flex; align-items: center; justify-content: center; gap: 20px; margin-bottom: 20px; }
  .bt-ring { position: relative; width: 90px; height: 90px; }
  .bt-ring svg { transform: rotate(-90deg); }
  .bt-ring-label {
    position: absolute; inset: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center;
  }
  .bt-ring-pct { font-family: 'DM Mono', monospace; font-size: 20px; font-weight: 700; }
  .bt-ring-sub { font-size: 10px; color: var(--text-muted); }

  .bt-ring-legend { display: flex; flex-direction: column; gap: 8px; }
  .bt-legend-row { display: flex; align-items: center; gap: 8px; font-size: 13px; }
  .bt-legend-dot { width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }

  /* Plotly */
  .js-plotly-plot .plotly .modebar { top: 4px !important; right: 4px !important; }
  .js-plotly-plot .plotly .modebar-btn { color: var(--text-muted) !important; }
  .js-plotly-plot .plotly .modebar-btn:hover { color: var(--text-primary) !important; }
</style>
</head>
<body>

<!-- Header -->
<div class="header">
  <div class="header-left">
    <div class="logo-badge">A股</div>
    <div>
      <div class="etf-name" id="stockName">分时行情终端</div>
      <div class="etf-code" id="stockCode">输入代码开始</div>
    </div>
  </div>
  <div class="search-box">
    <input type="text" class="search-input" id="codeInput" placeholder="输入代码..." maxlength="8" autocomplete="off">
    <button class="btn-primary" id="searchBtn">查询</button>
    <button class="btn-backtest" id="backtestBtn" disabled>MACD 回测</button>
  </div>
  <div class="stats-bar" id="statsBar">
    <div class="stat-item"><span class="stat-label">收盘</span><span class="stat-value" id="st-close">—</span></div>
    <div class="stat-item"><span class="stat-label">涨跌</span><span class="stat-value" id="st-change">—</span></div>
    <div class="stat-item"><span class="stat-label">开盘</span><span class="stat-value" id="st-open">—</span></div>
    <div class="stat-item"><span class="stat-label">最高</span><span class="stat-value" id="st-high">—</span></div>
    <div class="stat-item"><span class="stat-label">最低</span><span class="stat-value" id="st-low">—</span></div>
    <div class="stat-item"><span class="stat-label">成交额</span><span class="stat-value" id="st-vol">—</span></div>
  </div>
</div>

<!-- Date Nav -->
<div class="date-nav" id="dateNav" style="display:none;">
  <button class="nav-btn" id="prevBtn">&#9664;</button>
  <div class="current-date-display" id="currentDate">—</div>
  <button class="nav-btn" id="nextBtn">&#9654;</button>
  <div class="date-strip-wrap"><div class="date-strip" id="dateStrip"></div></div>
</div>

<!-- Main -->
<div class="main-content">
  <div class="chart-area">
    <div class="welcome" id="welcome">
      <div class="welcome-icon">&#128200;</div>
      <h2>A股分时行情终端</h2>
      <p>输入任意A股/ETF代码，查看今年5分钟分时行情与MACD指标。点击「MACD 回测」可统计金叉买入/死叉卖出策略的历史胜率。</p>
      <div class="quick-codes">
        <div class="quick-code" data-code="513310">513310<span>中韩半导体ETF</span></div>
        <div class="quick-code" data-code="600519">600519<span>贵州茅台</span></div>
        <div class="quick-code" data-code="000001">000001<span>平安银行</span></div>
        <div class="quick-code" data-code="159915">159915<span>创业板ETF</span></div>
        <div class="quick-code" data-code="300750">300750<span>宁德时代</span></div>
      </div>
    </div>
    <div class="loading-overlay" id="loading"><div class="spinner"></div><div class="loading-text">正在获取行情数据...</div></div>
    <div id="chart"></div>
  </div>

  <!-- Backtest Panel -->
  <div class="bt-panel" id="btPanel">
    <div class="bt-panel-head">
      <h3 id="btTitle">MACD 金叉/死叉回测</h3>
      <button class="bt-close" id="btClose">&times;</button>
    </div>
    <div class="bt-date-filter" id="btDateFilter" style="display:none;">
      <div class="bt-date-row">
        <label>起始<input type="date" id="btStartDate" class="bt-date-input"></label>
        <span class="bt-date-sep">—</span>
        <label>截止<input type="date" id="btEndDate" class="bt-date-input"></label>
        <button class="btn-primary bt-run-btn" id="btRunBtn">回测</button>
      </div>
      <div class="bt-date-shortcuts" id="btDateShortcuts">
        <button class="bt-shortcut" data-range="5">近5日</button>
        <button class="bt-shortcut" data-range="20">近20日</button>
        <button class="bt-shortcut" data-range="60">近60日</button>
        <button class="bt-shortcut active" data-range="all">全部</button>
      </div>
    </div>
    <div class="bt-options-row" id="btOptionsRow" style="display:none;">
      <div class="bt-toggle-wrap">
        <span>尾盘平仓</span>
        <label class="bt-toggle">
          <input type="checkbox" id="btForceClose" checked>
          <span class="slider"></span>
        </label>
        <span id="btForceCloseLabel" style="color:var(--amber);font-size:11px;">不隔夜</span>
      </div>
    </div>
    <div class="bt-body" id="btBody">
      <div style="color:var(--text-muted);text-align:center;padding:40px 0;">点击「MACD 回测」开始</div>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>
<div class="kbd-hint" id="kbdHint" style="display:none;"><kbd>&#8592;</kbd><kbd>&#8594;</kbd> 切换日期</div>

<script>
let DATA = null, BACKTEST = null, currentIdx = 0, currentCode = '';
const WEEKDAYS = ['日','一','二','三','四','五','六'];

function fmtVol(v) { return v >= 1e8 ? (v/1e8).toFixed(2)+'亿' : v >= 1e4 ? (v/1e4).toFixed(0)+'万' : v.toFixed(0); }
function getWeekday(s) { return '周' + WEEKDAYS[new Date(s+'T00:00:00').getDay()]; }
function getPriceDecimals(p) { return p >= 100 ? 2 : 3; }
function showToast(msg) { const t=document.getElementById('toast'); t.textContent=msg; t.classList.add('show'); setTimeout(()=>t.classList.remove('show'),3000); }

// ── API ──
async function fetchData(code) {
  document.getElementById('loading').classList.add('show');
  try {
    const r = await fetch(`/api/query?code=${encodeURIComponent(code)}`);
    const j = await r.json();
    if (!r.ok) { showToast(j.error||'查询失败'); return null; }
    return j;
  } catch(e) { showToast('请求失败: '+e.message); return null; }
  finally { document.getElementById('loading').classList.remove('show'); }
}

async function fetchBacktest(code, startDate, endDate, forceClose) {
  document.getElementById('loading').classList.add('show');
  try {
    let url = `/api/backtest?code=${encodeURIComponent(code)}`;
    if (startDate) url += `&start=${startDate}`;
    if (endDate) url += `&end=${endDate}`;
    if (forceClose === false) url += `&force_close=0`;
    const r = await fetch(url);
    const j = await r.json();
    if (!r.ok) { showToast(j.error||'回测失败'); return null; }
    return j;
  } catch(e) { showToast('请求失败: '+e.message); return null; }
  finally { document.getElementById('loading').classList.remove('show'); }
}

// ── Chart View ──
function initView(data) {
  DATA = data; BACKTEST = null;
  currentIdx = DATA.dates.length - 1;
  document.getElementById('welcome').classList.add('hidden');
  document.getElementById('dateNav').style.display = '';
  document.getElementById('kbdHint').style.display = '';
  document.getElementById('stockName').textContent = data.name;
  document.getElementById('stockCode').textContent = data.symbol.toUpperCase() + ' · 5min';
  document.getElementById('backtestBtn').disabled = false;
  document.getElementById('btPanel').classList.remove('open');
  buildDateStrip();
  switchTo(currentIdx);
}

function buildDateStrip() {
  const strip = document.getElementById('dateStrip'); strip.innerHTML = ''; let lm = '';
  DATA.dates.forEach((d,i) => {
    const m = d.slice(0,7);
    if (m !== lm) { const ml=document.createElement('span'); ml.className='month-label'; ml.textContent=parseInt(d.slice(5,7))+'月'; strip.appendChild(ml); lm=m; }
    const chip = document.createElement('div'); chip.className='date-chip'; chip.dataset.idx=i; chip.textContent=d.slice(5);
    const meta = DATA.meta[d];
    if (meta && meta.change > 0) chip.classList.add('is-up');
    else if (meta && meta.change < 0) chip.classList.add('is-down');
    chip.addEventListener('click', () => switchTo(i));
    strip.appendChild(chip);
  });
}

function updateStats(dateStr) {
  const meta = DATA.meta[dateStr]; if (!meta) return;
  const dec = getPriceDecimals(meta.close);
  document.getElementById('st-close').textContent = meta.close.toFixed(dec);
  document.getElementById('st-open').textContent = meta.open.toFixed(dec);
  document.getElementById('st-high').textContent = meta.high.toFixed(dec);
  document.getElementById('st-low').textContent = meta.low.toFixed(dec);
  document.getElementById('st-vol').textContent = fmtVol(meta.volume);
  const chgEl = document.getElementById('st-change'), chg = meta.change;
  chgEl.textContent = (chg>0?'+':'')+chg.toFixed(2)+'%';
  chgEl.style.color = chg>0?'var(--red)':chg<0?'var(--green)':'var(--text-primary)';
  document.getElementById('st-close').style.color = chg>=0?'var(--red)':'var(--green)';
}

function renderChart(dateStr) {
  const d = DATA.days[dateStr], meta = DATA.meta[dateStr]; if (!d) return;
  const dec = getPriceDecimals(meta.close);
  const candleColors = d.close.map((c,i) => c>=d.open[i]?'#f6465d':'#0ecb81');
  const macdColors = d.MACD_hist.map(v => v>=0?'#f6465d':'#0ecb81');

  const annotations = [], shapes = [];
  for (let i=1;i<d.DIF.length;i++) {
    const prev=d.DIF[i-1]-d.DEA[i-1], curr=d.DIF[i]-d.DEA[i];
    if (prev<=0&&curr>0) annotations.push({x:d.time[i],y:d.DIF[i],text:'金叉',showarrow:true,arrowhead:2,arrowcolor:'#f6465d',arrowsize:0.8,font:{color:'#f6465d',size:10},xref:'x3',yref:'y3',ay:-28});
    else if (prev>=0&&curr<0) annotations.push({x:d.time[i],y:d.DIF[i],text:'死叉',showarrow:true,arrowhead:2,arrowcolor:'#0ecb81',arrowsize:0.8,font:{color:'#0ecb81',size:10},xref:'x3',yref:'y3',ay:28});
  }

  if (meta.prev_close) {
    shapes.push({type:'line',xref:'paper',x0:0,x1:1,yref:'y',y0:meta.prev_close,y1:meta.prev_close,line:{color:'rgba(245,158,11,0.4)',width:1,dash:'dot'}});
    annotations.push({x:0.005,y:meta.prev_close,xref:'paper',yref:'y',text:'昨收 '+meta.prev_close.toFixed(dec),showarrow:false,font:{size:10,color:'#f59e0b',family:'DM Mono'},bgcolor:'rgba(245,158,11,0.1)',borderpad:3});
  }

  // ── 回测买卖点标注 ──
  if (BACKTEST && BACKTEST.trades) {
    BACKTEST.trades.forEach(t => {
      const buyDate = t.buy_time.slice(0,10), buyTime = t.buy_time.slice(11,16);
      const sellDate = (t.sell_time||'').slice(0,10), sellTime = (t.sell_time||'').slice(11,16);
      if (buyDate === dateStr && d.time.includes(buyTime)) {
        // 买入标记: 标在该K线的开盘价 (实际成交价)
        const bi = d.time.indexOf(buyTime);
        const buyY = bi >= 0 ? d.open[bi] : t.buy_price;
        annotations.push({x:buyTime,y:buyY,text:'B '+t.buy_price,showarrow:true,arrowhead:6,arrowcolor:'#f6465d',arrowsize:1,ax:0,ay:30,font:{color:'#f6465d',size:10,family:'DM Mono'},bgcolor:'rgba(246,70,93,0.12)',borderpad:2,xref:'x',yref:'y'});
      }
      if (sellDate === dateStr && d.time.includes(sellTime)) {
        // 卖出标记: 标在该K线的开盘价 (实际成交价)
        const si = d.time.indexOf(sellTime);
        const sellY = si >= 0 ? d.open[si] : t.sell_price;
        annotations.push({x:sellTime,y:sellY,text:'S '+t.sell_price,showarrow:true,arrowhead:6,arrowcolor:'#0ecb81',arrowsize:1,ax:0,ay:-30,font:{color:'#0ecb81',size:10,family:'DM Mono'},bgcolor:'rgba(14,203,129,0.12)',borderpad:2,xref:'x',yref:'y'});
      }
    });
  }

  const traces = [
    {type:'candlestick',x:d.time,open:d.open,high:d.high,low:d.low,close:d.close,increasing:{line:{color:'#f6465d'},fillcolor:'#f6465d'},decreasing:{line:{color:'#0ecb81'},fillcolor:'#0ecb81'},xaxis:'x',yaxis:'y',showlegend:false},
    {type:'bar',x:d.time,y:d.volume,marker:{color:candleColors,opacity:0.5},xaxis:'x2',yaxis:'y2',showlegend:false,hovertemplate:'成交量: %{y:,.0f}<extra></extra>'},
    {type:'bar',x:d.time,y:d.MACD_hist,marker:{color:macdColors,opacity:0.7},xaxis:'x3',yaxis:'y3',name:'MACD柱',showlegend:false},
    {type:'scatter',mode:'lines',x:d.time,y:d.DIF,line:{color:'#22d3ee',width:1.5},xaxis:'x3',yaxis:'y3',name:'DIF'},
    {type:'scatter',mode:'lines',x:d.time,y:d.DEA,line:{color:'#f59e0b',width:1.5},xaxis:'x3',yaxis:'y3',name:'DEA'}
  ];

  const layout = {
    paper_bgcolor:'#080b12',plot_bgcolor:'#0d1117',
    font:{family:'DM Mono, monospace',color:'#8899aa',size:11},
    margin:{l:60,r:16,t:10,b:30},showlegend:true,
    legend:{x:0.5,y:0.36,xanchor:'center',orientation:'h',font:{size:11,color:'#8899aa'},bgcolor:'transparent'},
    hovermode:'x unified',hoverlabel:{bgcolor:'#1a2230',bordercolor:'#263040',font:{family:'DM Mono',size:12,color:'#e2e8f0'}},
    shapes,annotations,
    grid:{rows:3,columns:1,pattern:'independent',roworder:'top to bottom'},
    xaxis:{domain:[0,1],anchor:'y',showticklabels:false,gridcolor:'#161e2a',zeroline:false,rangeslider:{visible:false}},
    xaxis2:{domain:[0,1],anchor:'y2',showticklabels:false,gridcolor:'#161e2a',zeroline:false},
    xaxis3:{domain:[0,1],anchor:'y3',gridcolor:'#161e2a',zeroline:false,tickfont:{size:10}},
    yaxis:{domain:[0.42,1],anchor:'x',gridcolor:'#161e2a',zeroline:false,side:'right',tickformat:'.'+dec+'f'},
    yaxis2:{domain:[0.28,0.40],anchor:'x2',gridcolor:'#161e2a',zeroline:false,side:'right',showticklabels:false},
    yaxis3:{domain:[0,0.26],anchor:'x3',gridcolor:'#161e2a',zeroline:false,side:'right',tickformat:'.4f'},
  };
  Plotly.react('chart',traces,layout,{displayModeBar:true,displaylogo:false,modeBarButtonsToRemove:['select2d','lasso2d','autoScale2d'],responsive:true});
}

function switchTo(idx) {
  if (!DATA||idx<0||idx>=DATA.dates.length) return;
  currentIdx = idx; const dateStr = DATA.dates[idx];
  document.querySelectorAll('.date-chip').forEach(c=>c.classList.remove('active'));
  const ac = document.querySelector(`.date-chip[data-idx="${idx}"]`);
  if (ac) { ac.classList.add('active'); ac.scrollIntoView({behavior:'smooth',inline:'center',block:'nearest'}); }
  document.getElementById('currentDate').innerHTML = dateStr+'<span class="weekday">'+getWeekday(dateStr)+'</span>';
  updateStats(dateStr); renderChart(dateStr);
}

// ── Backtest Panel ──
function renderBacktest(bt) {
  BACKTEST = bt;
  const s = bt.stats;
  const body = document.getElementById('btBody');

  if (!s || s.total === 0) {
    body.innerHTML = '<div style="color:var(--text-muted);text-align:center;padding:40px 0;">'+
      (s && s.message ? s.message : '无交易信号')+'</div>';
    return;
  }

  const retColor = s.total_return >= 0 ? 'var(--red)' : 'var(--green)';
  const wrColor = s.win_rate >= 50 ? 'var(--red)' : 'var(--green)';

  // SVG ring
  const r = 38, circ = 2*Math.PI*r, winArc = circ*s.win_rate/100;

  let html = `
    <div class="bt-ring-wrap">
      <div class="bt-ring">
        <svg width="90" height="90" viewBox="0 0 90 90">
          <circle cx="45" cy="45" r="${r}" fill="none" stroke="var(--border)" stroke-width="7"/>
          <circle cx="45" cy="45" r="${r}" fill="none" stroke="${wrColor}" stroke-width="7"
            stroke-dasharray="${winArc} ${circ}" stroke-linecap="round"/>
        </svg>
        <div class="bt-ring-label">
          <span class="bt-ring-pct" style="color:${wrColor}">${s.win_rate}%</span>
          <span class="bt-ring-sub">胜率</span>
        </div>
      </div>
      <div class="bt-ring-legend">
        <div class="bt-legend-row"><div class="bt-legend-dot" style="background:var(--red)"></div><span>${s.wins} 盈</span></div>
        <div class="bt-legend-row"><div class="bt-legend-dot" style="background:var(--green)"></div><span>${s.losses} 亏</span></div>
        <div class="bt-legend-row" style="color:var(--text-muted);font-size:12px;">${s.total} 笔交易</div>
      </div>
    </div>

    <div class="bt-stats">
      <div class="bt-stat-card highlight"><span class="label">累计收益</span><span class="value" style="color:${retColor}">${s.total_return>0?'+':''}${s.total_return}%</span></div>
      <div class="bt-stat-card"><span class="label">平均盈亏</span><span class="value" style="color:${s.avg_pnl>=0?'var(--red)':'var(--green)'}">${s.avg_pnl>0?'+':''}${s.avg_pnl}%</span></div>
      <div class="bt-stat-card"><span class="label">盈亏比</span><span class="value">${s.profit_loss_ratio === Infinity ? '∞' : s.profit_loss_ratio}</span></div>
      <div class="bt-stat-card"><span class="label">最大盈利</span><span class="value" style="color:var(--red)">+${s.max_win}%</span></div>
      <div class="bt-stat-card"><span class="label">最大亏损</span><span class="value" style="color:var(--green)">${s.max_loss}%</span></div>
      <div class="bt-stat-card"><span class="label">均盈/均亏</span><span class="value" style="font-size:12px;"><span style="color:var(--red)">${s.avg_win}%</span> / <span style="color:var(--green)">${s.avg_loss}%</span></span></div>
      <div class="bt-stat-card"><span class="label">连胜</span><span class="value">${s.max_consec_win}</span></div>
      <div class="bt-stat-card"><span class="label">连败</span><span class="value">${s.max_consec_loss}</span></div>
      <div class="bt-stat-card"><span class="label">交易次数</span><span class="value">${s.total}</span></div>
    </div>

    <div class="bt-section-title">交易明细</div>
    <div class="bt-trade-list">`;

  bt.trades.forEach(t => {
    const cls = t.forced ? 'open-pos' : t.open ? 'open-pos' : (t.win ? 'win' : 'loss');
    const pnlColor = t.pnl >= 0 ? 'var(--red)' : 'var(--green)';
    const tag = t.forced ? ' <span style="color:var(--amber);font-size:10px;">尾盘平仓</span>' : t.open ? ' <span style="color:var(--amber);font-size:10px;">持仓中</span>' : '';
    html += `
      <div class="bt-trade ${cls}">
        <div class="bt-trade-header">
          <span class="bt-trade-id">#${t.id}${tag}</span>
          <span class="bt-trade-pnl" style="color:${pnlColor}">${t.pnl>0?'+':''}${t.pnl}%</span>
        </div>
        <div class="bt-trade-row"><span class="bt-trade-label">买入</span><span class="bt-trade-val">${t.buy_time.slice(0,16)}  @${t.buy_price}</span></div>
        <div class="bt-trade-row"><span class="bt-trade-label">卖出</span><span class="bt-trade-val">${(t.sell_time||'').slice(0,16)}  @${t.sell_price}</span></div>
      </div>`;
  });

  html += '</div>';
  body.innerHTML = html;

  // 重新渲染当前图表 (加上买卖标注)
  if (DATA) renderChart(DATA.dates[currentIdx]);
}

// ── Events ──
async function doSearch(code) {
  if (!code) return;
  currentCode = code;
  const data = await fetchData(code);
  if (data) initView(data);
}

document.getElementById('searchBtn').addEventListener('click', () => doSearch(document.getElementById('codeInput').value.trim()));
document.getElementById('codeInput').addEventListener('keydown', e => { if (e.key==='Enter') doSearch(e.target.value.trim()); });
document.getElementById('prevBtn').addEventListener('click', () => switchTo(currentIdx-1));
document.getElementById('nextBtn').addEventListener('click', () => switchTo(currentIdx+1));

document.addEventListener('keydown', e => {
  if (document.activeElement===document.getElementById('codeInput')) return;
  if (e.key==='ArrowLeft') { e.preventDefault(); switchTo(currentIdx-1); }
  if (e.key==='ArrowRight') { e.preventDefault(); switchTo(currentIdx+1); }
  if (e.key==='Escape') document.getElementById('btPanel').classList.remove('open');
});

document.querySelectorAll('.quick-code').forEach(el => {
  el.addEventListener('click', () => {
    const code = el.dataset.code;
    document.getElementById('codeInput').value = code;
    doSearch(code);
  });
});

// Backtest
let btDateRange = {}; // {min, max} from API

async function runBacktest(startDate, endDate) {
  document.getElementById('btBody').innerHTML = '<div style="color:var(--text-muted);text-align:center;padding:40px 0;"><div class="spinner" style="margin:0 auto 12px;"></div>正在回测...</div>';
  const forceClose = document.getElementById('btForceClose').checked;
  const bt = await fetchBacktest(currentCode, startDate, endDate, forceClose);
  if (bt) {
    if (bt.date_range) {
      btDateRange = bt.date_range;
      document.getElementById('btStartDate').min = btDateRange.min;
      document.getElementById('btStartDate').max = btDateRange.max;
      document.getElementById('btEndDate').min = btDateRange.min;
      document.getElementById('btEndDate').max = btDateRange.max;
    }
    renderBacktest(bt);
  }
}

document.getElementById('backtestBtn').addEventListener('click', async () => {
  if (!currentCode) return;
  const panel = document.getElementById('btPanel');
  panel.classList.add('open');
  document.getElementById('btDateFilter').style.display = '';
  document.getElementById('btOptionsRow').style.display = '';
  document.getElementById('btTitle').textContent = (DATA?DATA.name:'') + ' MACD回测';

  // 默认"全部"
  document.getElementById('btStartDate').value = '';
  document.getElementById('btEndDate').value = '';
  document.querySelectorAll('.bt-shortcut').forEach(b => b.classList.remove('active'));
  document.querySelector('.bt-shortcut[data-range="all"]').classList.add('active');

  await runBacktest(null, null);
});

// 日期快捷按钮
document.querySelectorAll('.bt-shortcut').forEach(btn => {
  btn.addEventListener('click', async () => {
    document.querySelectorAll('.bt-shortcut').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    const range = btn.dataset.range;
    if (range === 'all' || !DATA || !DATA.dates.length) {
      document.getElementById('btStartDate').value = '';
      document.getElementById('btEndDate').value = '';
      await runBacktest(null, null);
    } else {
      const n = parseInt(range);
      const dates = DATA.dates;
      const endDate = dates[dates.length - 1];
      const startIdx = Math.max(0, dates.length - n);
      const startDate = dates[startIdx];
      document.getElementById('btStartDate').value = startDate;
      document.getElementById('btEndDate').value = endDate;
      await runBacktest(startDate, endDate);
    }
  });
});

// 手动选日期后点回测
document.getElementById('btRunBtn').addEventListener('click', async () => {
  const s = document.getElementById('btStartDate').value || null;
  const e = document.getElementById('btEndDate').value || null;
  document.querySelectorAll('.bt-shortcut').forEach(b => b.classList.remove('active'));
  await runBacktest(s, e);
});

// 尾盘平仓开关
document.getElementById('btForceClose').addEventListener('change', async (ev) => {
  const label = document.getElementById('btForceCloseLabel');
  label.textContent = ev.target.checked ? '不隔夜' : '可隔夜';
  label.style.color = ev.target.checked ? 'var(--amber)' : 'var(--cyan)';
  const s = document.getElementById('btStartDate').value || null;
  const e = document.getElementById('btEndDate').value || null;
  await runBacktest(s, e);
});

document.getElementById('btClose').addEventListener('click', () => {
  document.getElementById('btPanel').classList.remove('open');
  BACKTEST = null;
  if (DATA) renderChart(DATA.dates[currentIdx]);
});

window.addEventListener('resize', () => { if (DATA) Plotly.Plots.resize('chart'); });
</script>
</body>
</html>'''


if __name__ == "__main__":
    print("\n  A股分时行情终端")
    print("  ─────────────────────────────")
    print("  访问地址: http://localhost:5210")
    print("  按 Ctrl+C 停止服务\n")
    app.run(host="0.0.0.0", port=5210, debug=False)
