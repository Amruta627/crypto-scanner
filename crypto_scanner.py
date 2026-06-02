#!/usr/bin/env python3
"""
山寨轧空信号扫描器 v3
逻辑：涨幅榜上在涨 + MEXC/Gate 资金费率为负 = 输出
"""

import json
from datetime import datetime
from urllib.request import Request, urlopen
from concurrent.futures import ThreadPoolExecutor


# ========== 配置 ==========
MIN_VOLUME_USD = 10_000_000
MIN_PRICE_CHANGE = 5          # 涨幅低于 5% 不算强势
MAX_PRICE_CHANGE = 35         # 涨幅超 35% 太晚，不追
MIN_MARKET_CAP = 50_000_000
TOP_N = 100

# 资金费率阈值（百分比）
FUNDING_WEAK = -0.01          # -0.01% 以上太弱，不算信号
FUNDING_STRONG = -0.05        # -0.05% 以下 = 强信号
FUNDING_DANGER = -0.30        # -0.30% 以下 = 异常，需警告

# 涨幅阈值
PUMP_SWEET_LOW = 10           # 10% 才开始进入最佳区间
PUMP_SWEET_HIGH = 20          # 20% 以上开始变晚
PUMP_CAUTION = 25             # 25% 以上需谨慎


def api_get(url, timeout=15):
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        with urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except Exception:
        return None


def get_top_movers():
    """CoinGecko 涨幅榜"""
    data = api_get(
        f"https://api.coingecko.com/api/v3/coins/markets"
        f"?vs_currency=usd&order=price_change_percentage_24h_desc"
        f"&per_page={TOP_N}&page=1&sparkline=false"
        f"&price_change_percentage=24h",
        timeout=30
    )
    return data if data else []


def get_mexc_funding():
    """MEXC 合约资金费率"""
    data = api_get("https://contract.mexc.com/api/v1/contract/funding_rate")
    if not data or "data" not in data:
        return {}
    rates = {}
    for item in data["data"]:
        symbol = item["symbol"].replace("_USDT", "")
        rates[symbol] = {
            "funding_rate": float(item["fundingRate"]),
            "fair_price": float(item.get("fairPrice", 0)),
        }
    return rates


def get_gate_funding():
    """Gate 合约资金费率（MEXC 备选）"""
    data = api_get("https://api.gateio.ws/api/v4/futures/usdt/contracts")
    if not data:
        return {}
    rates = {}
    for item in data:
        name = item["name"].replace("_USDT", "")
        rates[name] = {
            "funding_rate": float(item.get("funding_rate", 0)),
        }
    return rates


def build_exchange_map(movers):
    """
    有些币的 CoinGecko symbol 和 MEXC symbol 不一样。
    比如 CoinGecko 叫 WLD，MEXC 可能也叫 WLD。
    但如果不一样，尝试用 name 匹配。
    """
    mapping = {}
    for coin in movers:
        sym = coin["symbol"].upper()
        name = coin["name"].upper()
        mapping[sym] = sym
        mapping[name] = sym
    return mapping


def scan():
    print(f"\n{'='*60}")
    print(f"  山寨轧空扫描器 v3 | {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print(f"{'='*60}\n")

    # 1. 涨幅榜
    print("[1/3] 拉涨幅榜 (CoinGecko)...")
    movers = get_top_movers()
    if not movers:
        print("[!] 失败，退出。")
        return
    print(f"      {len(movers)} 个币\n")

    # 2. 资金费率
    print("[2/3] 拉资金费率 (MEXC)...")
    funding = get_mexc_funding()
    source = "MEXC"
    if not funding:
        print("      MEXC 失败，试 Gate...")
        funding = get_gate_funding()
        source = "Gate"
    if not funding:
        print("[!] 两家都失败，退出。")
        return
    print(f"      {source}: {len(funding)} 个合约\n")

    # 3. 交叉比对
    print("[3/3] 筛选：涨幅榜 AND 资金费率为负...\n")
    name_to_sym = build_exchange_map(movers)

    hits = []
    for coin in movers:
        sym = coin["symbol"].upper()
        name = coin["name"].upper()
        change_24h = coin.get("price_change_percentage_24h_in_currency") or 0
        volume = coin.get("total_volume") or 0
        mcap = coin.get("market_cap") or 0
        price = coin.get("current_price") or 0

        if change_24h < MIN_PRICE_CHANGE or change_24h > MAX_PRICE_CHANGE:
            continue
        if volume < MIN_VOLUME_USD:
            continue
        if mcap < MIN_MARKET_CAP:
            continue

        # 尝试多种名字匹配
        fdata = (
            funding.get(sym) or
            funding.get(name) or
            funding.get(sym + "USDT") or
            funding.get(name + "USDT")
        )
        if not fdata:
            continue

        rate = fdata["funding_rate"] * 100

        if rate >= FUNDING_WEAK:
            continue

        hits.append({
            "display": sym,
            "name": name,
            "price": price,
            "change_24h": change_24h,
            "volume_m": volume / 1_000_000,
            "mcap_m": mcap / 1_000_000,
            "funding_rate_pct": round(rate, 4),
        })

    hits.sort(key=lambda x: x["funding_rate_pct"])

    if not hits:
        print("  今天没有符合「涨了 + 费率为负」的币。\n")
        print("  空仓也是一种仓位。\n")
        return

    # 按等级分组
    tier1 = []  # 核心狩猎区: 涨幅 10-20% + 费率 -0.05~-0.15
    tier2 = []  # 候选区: 其他符合条件的
    for h in hits:
        chg = h["change_24h"]
        rate = h["funding_rate_pct"]
        if (PUMP_SWEET_LOW <= chg <= PUMP_SWEET_HIGH and
            FUNDING_STRONG >= rate > -0.15):
            tier1.append(h)
        else:
            tier2.append(h)

    if tier1:
        print(f"  *** 核心信号 ({len(tier1)} 个) — 优先级别最高 ***")
        print(f"  {'币种':<10} {'涨幅%':>7} {'费率%':>9} {'量(M)':>9} {'市值(M)':>9}")
        print(f"  {'-'*50}")
        for h in tier1:
            print(f"  {h['display']:<10} {h['change_24h']:>+6.1f}  {h['funding_rate_pct']:>8.4f}  {h['volume_m']:>7.1f}  {h['mcap_m']:>7.1f}")
        print()

    if tier2:
        print(f"  候选信号 ({len(tier2)} 个)")
        print(f"  {'币种':<10} {'涨幅%':>7} {'费率%':>9} {'量(M)':>9} {'市值(M)':>9}  {'提示'}")
        print(f"  {'-'*65}")
        for h in tier2:
            chg = h["change_24h"]
            rate = h["funding_rate_pct"]
            note = ""
            if rate < FUNDING_DANGER:
                note = "! 费率异常，先查基本面"
            elif chg < PUMP_SWEET_LOW:
                note = "涨幅偏弱，观望"
            elif chg > PUMP_CAUTION:
                note = "涨幅偏大，等大回调查看"
            elif rate > FUNDING_STRONG:
                note = "费率不够负，等加深"
            print(f"  {h['display']:<10} {chg:>+6.1f}  {rate:>8.4f}  {h['volume_m']:>7.1f}  {h['mcap_m']:>7.1f}  {note}")
        print()

    print(f"\n  {'='*50}")
    print(f"  下一步:")
    print(f"  1. 打开 Coinglass 验证多空比（散户偏空=加分）")
    print(f"  2. 打开 Token Unlocks 查解锁（近期无解锁=加分）")
    print(f"  3. 等回调企稳再进场，不追高")
    print(f"  4. 止损：支撑位下方 | 止盈：分批 20%/40%/移动")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    scan()
