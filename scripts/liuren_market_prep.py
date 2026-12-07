#!/usr/bin/env python3
"""Deterministic market + Da Liu Ren flow-hour / 10-min ke preparation tool.

Zero third-party dependencies (Python 3.9+ stdlib only).
Performs:
1. US Equity / Perp session & holiday / DST resolution via America/New_York.
2. Four-Pillar validation (Xun-Kong, Wu-Shu-Dun) + Heaven/Earth palace flow-hour
   interactions (Sanhe, Liuhe, Chong, Yuepo, Void) + 10-minute Gan-Zhi ke table.
3. OKX V5 public market fetch (*-USDT-SWAP or spot): chronological candle sorting,
   15m ATR(14), 4h/6h high-low range, Mark-Index basis %, and Funding Rate,
   with graceful offline/unreachable fallback.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone, tzinfo
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo


class _NYTz(tzinfo):
    """Pure-stdlib America/New_York fallback when tzdata is absent (e.g. Windows)."""

    def _is_dst(self, dt: datetime | None) -> bool:
        if dt is None:
            return False
        y = dt.year
        mar1 = datetime(y, 3, 1)
        dst_start = datetime(y, 3, 8 + (6 - mar1.weekday()) % 7, 2)
        nov1 = datetime(y, 11, 1)
        dst_end = datetime(y, 11, 1 + (6 - nov1.weekday()) % 7, 2)
        naive = dt.replace(tzinfo=None)
        return dst_start <= naive < dst_end

    def utcoffset(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=-4 if self._is_dst(dt) else -5)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1 if self._is_dst(dt) else 0)

    def tzname(self, dt: datetime | None) -> str:
        return "EDT" if self._is_dst(dt) else "EST"


def _safe_zoneinfo(key: str) -> tzinfo:
    try:
        return ZoneInfo(key)
    except Exception:
        if key == "Asia/Shanghai":
            return timezone(timedelta(hours=8), "CST")
        if key == "America/New_York":
            return _NYTz()
        raise


BJT = _safe_zoneinfo("Asia/Shanghai")
ET = _safe_zoneinfo("America/New_York")

STEMS = ["甲", "乙", "丙", "丁", "戊", "己", "庚", "辛", "壬", "癸"]
BRANCHES = ["子", "丑", "寅", "卯", "辰", "巳", "午", "未", "申", "酉", "戌", "亥"]

LIUHE_PAIRS = {
    frozenset({"子", "丑"}): "土",
    frozenset({"寅", "亥"}): "木",
    frozenset({"卯", "戌"}): "火",
    frozenset({"辰", "酉"}): "金",
    frozenset({"巳", "申"}): "水",
    frozenset({"午", "未"}): "火/土",
}

SANHE_GROUPS = [
    (frozenset({"申", "子", "辰"}), "申子辰三合水局"),
    (frozenset({"亥", "卯", "未"}), "亥卯未三合木局"),
    (frozenset({"寅", "午", "戌"}), "寅午戌三合火局"),
    (frozenset({"巳", "酉", "丑"}), "巳酉丑三合金局"),
]


def chong_branch(b: str) -> str:
    return BRANCHES[(BRANCHES.index(b) + 6) % 12]


def wu_shu_dun_zi_stem_idx(stem_idx: int) -> int:
    """甲己还加甲, 乙庚丙作初, 丙辛从戊起, 丁壬庚子居, 戊癸壬子途."""
    return ((stem_idx % 5) * 2) % 10


def compute_xun_kong(stem: str, branch: str) -> tuple[str, str]:
    s_idx = STEMS.index(stem)
    b_idx = BRANCHES.index(branch)
    v1 = BRANCHES[(b_idx - s_idx - 2) % 12]
    v2 = BRANCHES[(b_idx - s_idx - 1) % 12]
    return v1, v2


def easter_sunday(year: int) -> date:
    """Anonymous Gregorian algorithm for Easter Sunday."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """weekday: 0=Mon .. 6=Sun."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    last = nxt - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def observed_holiday(d: date) -> date:
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def nyse_calendar_status(et_date: date) -> tuple[bool, str, bool]:
    """Returns (is_open, label, is_early_close_1300_et)."""
    if et_date.weekday() >= 5:
        return False, "美股周末休市", False

    y = et_date.year
    holidays: dict[date, str] = {
        observed_holiday(date(y, 1, 1)): "元旦休市",
        nth_weekday(y, 1, 0, 3): "马丁路德金纪念日休市",
        nth_weekday(y, 2, 0, 3): "总统日休市",
        easter_sunday(y) - timedelta(days=2): "耶稣受难日休市",
        last_weekday(y, 5, 0): "阵亡将士纪念日休市",
        observed_holiday(date(y, 6, 19)): "六月节休市",
        observed_holiday(date(y, 7, 4)): "独立日休市",
        nth_weekday(y, 9, 0, 1): "劳动节休市",
        nth_weekday(y, 11, 3, 4): "感恩节休市",
        observed_holiday(date(y, 12, 25)): "圣诞节休市",
    }
    # Check next year's Jan 1 observed on Dec 31 if Jan 1 is Saturday
    ny_obs = observed_holiday(date(y + 1, 1, 1))
    if ny_obs.year == y:
        holidays[ny_obs] = "元旦补休休市"

    if et_date in holidays:
        return False, holidays[et_date], False

    thanksgiving = nth_weekday(y, 11, 3, 4)
    if et_date == thanksgiving + timedelta(days=1):
        return True, "感恩节次日半日市（美东 13:00 提前收盘）", True
    if et_date == date(y, 12, 24) and et_date.weekday() < 5:
        return True, "平安夜半日市（美东 13:00 提前收盘）", True

    return True, "美股正常交易日", False


def build_us_session_info(cast_bjt: datetime) -> dict:
    et_now = cast_bjt.astimezone(ET)
    is_dst = bool(et_now.dst())
    season_label = "美东夏令时 (EDT, UTC-4)" if is_dst else "美东冬令时 (EST, UTC-5)"

    is_open_day, day_label, early_close = nyse_calendar_status(et_now.date())

    # Find next active trading day if currently closed
    probe_date = et_now.date()
    while not nyse_calendar_status(probe_date)[0]:
        probe_date += timedelta(days=1)

    next_pre_et = datetime.combine(probe_date, time(4, 0), tzinfo=ET)
    next_reg_open_et = datetime.combine(probe_date, time(9, 30), tzinfo=ET)
    reg_close_hour = 13 if early_close and probe_date == et_now.date() else 16
    next_reg_close_et = datetime.combine(probe_date, time(reg_close_hour, 0), tzinfo=ET)
    next_post_close_et = datetime.combine(
        probe_date, time(17 if reg_close_hour == 13 else 20, 0), tzinfo=ET
    )
    macro_slot_et = datetime.combine(probe_date, time(8, 30), tzinfo=ET)

    current_phase = "美股底层休市窗口（周末/节假日/夜盘停盘）"
    if is_open_day:
        t = et_now.time()
        p_end = time(17, 0) if early_close else time(20, 0)
        r_end = time(13, 0) if early_close else time(16, 0)
        if time(4, 0) <= t < time(9, 30):
            current_phase = "美股盘前交易时段 (Pre-Market)"
        elif time(9, 30) <= t < r_end:
            current_phase = "美股正规盘连续竞价时段 (Regular Session)"
        elif r_end <= t < p_end:
            current_phase = "美股盘后交易时段 (After-Hours)"
        else:
            current_phase = "美股工作日夜间休市窗口（底层现货停更）"

    pre_close_warn_bjt = (next_reg_close_et - timedelta(minutes=15)).astimezone(BJT)

    return {
        "cast_time_bjt": cast_bjt.strftime("%Y-%m-%d %H:%M (%a)"),
        "cast_time_et": et_now.strftime("%Y-%m-%d %H:%M (%a)"),
        "dst_season": season_label,
        "et_day_status": day_label,
        "current_phase": current_phase,
        "us_regular_spot_closed": (not is_open_day)
        or ("休市" in current_phase),
        "index_note": "注：美股休市期间正股现货停盘，但 xStock 等 24/7 永续合约的 index_price 仍可能随盘外/代币化报价动态浮动，切勿将当前 index_price 当作绝对静止的均值回归天花板或地板。",
        "reference_windows_bjt": {
            "trading_date_et": probe_date.isoformat(),
            "pre_market_open": next_pre_et.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
            "macro_data_slot": macro_slot_et.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
            "regular_open": next_reg_open_et.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
            "regular_close": next_reg_close_et.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
            "pre_close_thin_liquidity_warn": pre_close_warn_bjt.strftime("%Y-%m-%d %H:%M"),
            "after_hours_close": next_post_close_et.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
        },
    }


def parse_pillars(pillars_str: str) -> list[tuple[str, str]]:
    tokens = pillars_str.replace("，", " ").replace(",", " ").split()
    if len(tokens) != 4:
        raise ValueError(f"四柱需包含年、月、日、时 4 柱（如 '丙午 己亥 甲寅 丁卯'），实际收到: {pillars_str}")
    parsed = []
    for tok in tokens:
        if len(tok) != 2 or tok[0] not in STEMS or tok[1] not in BRANCHES:
            raise ValueError(f"无效干支柱: {tok}")
        parsed.append((tok[0], tok[1]))
    return parsed


def shichen_window_for(dt_bjt: datetime) -> tuple[datetime, int]:
    """Returns (shichen_start_bjt, branch_idx)."""
    h = dt_bjt.hour
    base_day = dt_bjt.replace(minute=0, second=0, microsecond=0)
    if h == 23:
        return base_day.replace(hour=23), 0
    if h == 0:
        prev = (base_day - timedelta(days=1)).replace(hour=23)
        return prev, 0
    b_idx = (h + 1) // 2
    start_h = b_idx * 2 - 1
    return base_day.replace(hour=start_h), b_idx


def analyze_liuren_schedule(
    cast_bjt: datetime,
    pillars: list[tuple[str, str]],
    void_override: str | None,
    yuejiang: str | None,
    num_flow_hours: int = 5,
) -> dict:
    (y_s, y_b), (m_s, m_b), (d_s, d_b), (h_s, h_b) = pillars
    calc_v1, calc_v2 = compute_xun_kong(d_s, d_b)
    expected_zi_h_stem = wu_shu_dun_zi_stem_idx(STEMS.index(d_s))
    expected_h_stem = STEMS[(expected_zi_h_stem + BRANCHES.index(h_b)) % 10]

    checks = []
    if expected_h_stem == h_s:
        checks.append(f"五鼠遁核验通过：{d_s}日起{h_b}时为 {h_s}{h_b}")
    else:
        checks.append(
            f"⚠️ 时干提示：按{d_s}日五鼠遁{h_b}时应为 {expected_h_stem}{h_b}，输入为 {h_s}{h_b}（请确认是否跨子时换日或活时起课）"
        )

    voids = {calc_v1, calc_v2}
    if void_override:
        clean_v = [c for c in void_override if c in BRANCHES]
        if len(clean_v) == 2:
            if set(clean_v) != voids:
                checks.append(
                    f"⚠️ 旬空提示：{d_s}{d_b}日计算旬空为 {calc_v1}{calc_v2}，输入为 {''.join(clean_v)}"
                )
            voids = set(clean_v)
    checks.append(f"日柱旬空：{''.join(b for b in BRANCHES if b in voids)}空")

    start_dt, init_b_idx = shichen_window_for(cast_bjt)
    if BRANCHES[init_b_idx] != h_b:
        checks.append(
            f"注：起课钟表时间落 {BRANCHES[init_b_idx]}时，课盘占时为 {h_b}时（以课盘占时排天地盘，流时按实际钟表推进）"
        )

    yj_idx = BRANCHES.index(yuejiang) if yuejiang in BRANCHES else None
    cast_h_idx = BRANCHES.index(h_b)
    yue_po = chong_branch(m_b)

    flow_hours = []
    base_h_stem_idx = STEMS.index(h_s)
    # Offset from cast_h_idx to init_b_idx if live-hour differed
    delta_init = (init_b_idx - cast_h_idx) % 12

    for step in range(num_flow_hours):
        fh_start = start_dt + timedelta(hours=2 * step)
        fh_end = fh_start + timedelta(hours=2)
        fh_mid = fh_start + timedelta(hours=1)
        fh_pre_trans = fh_end - timedelta(minutes=15)

        earth_idx = (init_b_idx + step) % 12
        earth_b = BRANCHES[earth_idx]
        fh_stem_idx = (base_h_stem_idx + delta_init + step) % 10
        fh_stem = STEMS[fh_stem_idx]

        heaven_b = None
        palace_tags = []
        if earth_b == y_b:
            palace_tags.append(f"地盘临太岁({y_b})")
        if earth_b == m_b:
            palace_tags.append(f"地盘值月建({m_b})")
        if earth_b == yue_po:
            palace_tags.append(f"地盘月破(冲月建{m_b})")
        if earth_b in voids:
            palace_tags.append("地盘落空")

        if yj_idx is not None:
            heaven_idx = (earth_idx + yj_idx - cast_h_idx) % 12
            heaven_b = BRANCHES[heaven_idx]
            if heaven_b in voids:
                palace_tags.append("天盘旬空")
            if heaven_b == y_b:
                palace_tags.append(f"天盘并太岁({y_b})")
            if heaven_b == m_b:
                palace_tags.append(f"天盘并月建({m_b})")
            if heaven_b == yue_po:
                palace_tags.append(f"天盘月破(冲月建{m_b})")
            if frozenset({heaven_b, y_b}) in LIUHE_PAIRS:
                palace_tags.append(f"天盘{heaven_b}与太岁{y_b}六合")
            if frozenset({heaven_b, h_b}) in LIUHE_PAIRS:
                palace_tags.append(f"天盘{heaven_b}与占时{h_b}六合")
            if frozenset({earth_b, heaven_b}) in LIUHE_PAIRS:
                palace_tags.append(f"天地盘{earth_b}{heaven_b}六合")
            if chong_branch(earth_b) == heaven_b:
                palace_tags.append(f"天地盘{earth_b}{heaven_b}六冲")

            # Check true Sanhe across {earth_b, heaven_b} + {太岁, 月建, 日支}
            context_branches = {
                f"太岁{y_b}": y_b,
                f"月建{m_b}": m_b,
                f"日支{d_b}": d_b,
            }
            for grp, grp_name in SANHE_GROUPS:
                if earth_b in grp and heaven_b in grp and earth_b != heaven_b:
                    needed = next(iter(grp - {earth_b, heaven_b}))
                    matched_roles = [k for k, v in context_branches.items() if v == needed]
                    if matched_roles:
                        palace_tags.append(f"与{'/'.join(matched_roles)}成【{grp_name}】")
                elif heaven_b in grp:
                    needed_pair = grp - {heaven_b}
                    if needed_pair.issubset(set(context_branches.values())):
                        matched_roles = [k for k, v in context_branches.items() if v in needed_pair]
                        palace_tags.append(f"天盘{heaven_b}与{'/'.join(matched_roles)}成【{grp_name}】")

        # 12 ten-minute Gan-Zhi ke via Wu-Shu-Dun from current flow-hour stem
        zi_ke_stem_idx = wu_shu_dun_zi_stem_idx(fh_stem_idx)
        ke_list = []
        for k_idx in range(12):
            k_start = fh_start + timedelta(minutes=10 * k_idx)
            k_end = k_start + timedelta(minutes=10)
            k_stem = STEMS[(zi_ke_stem_idx + k_idx) % 10]
            k_branch = BRANCHES[k_idx]
            triggers = []
            if step == 0 and k_start <= cast_bjt < k_end:
                triggers.append("起课当刻")
            if k_branch in voids:
                triggers.append(f"填实旬空({k_branch})")
            if chong_branch(k_branch) in voids:
                triggers.append(f"冲动旬空({chong_branch(k_branch)})")
            if heaven_b and k_branch == heaven_b:
                triggers.append(f"并入本时天盘({heaven_b})")
            if k_branch == y_b and k_stem == y_s:
                triggers.append("重合并太岁柱")
            if k_branch == chong_branch(d_b):
                triggers.append(f"冲日支({d_b})")
            if k_branch == chong_branch(earth_b):
                triggers.append(f"冲流时支({earth_b})")
            if earth_b == "子" and k_idx == 6:
                triggers.append("跨00:00子正交日线(早子时节点)")

            ke_list.append(
                {
                    "k_end_dt": k_end,
                    "window": f"{k_start.strftime('%H:%M')}-{k_end.strftime('%H:%M')}",
                    "short": f"{k_start.strftime('%H:%M')} {k_stem}{k_branch}",
                    "ke_pillar": f"{k_stem}{k_branch}刻",
                    "triggers": triggers,
                }
            )

        # In step 0 (cast hour), exclude 10m ke windows that already ended before cast_bjt
        active_ke = [
            {k: v for k, v in item.items() if k not in ("k_end_dt", "short")}
            for item in ke_list
            if item["triggers"] and (step > 0 or item["k_end_dt"] > cast_bjt)
        ]

        fh_entry: dict = {
            "flow_hour_pillar": f"{fh_stem}{earth_b}时",
            "window_bjt": f"{fh_start.strftime('%m-%d %H:%M')} ~ {fh_end.strftime('%H:%M')}",
        }
        if step == 0 and fh_start < cast_bjt < fh_end:
            fh_entry["remaining_window_from_cast"] = (
                f"{cast_bjt.strftime('%H:%M')} ~ {fh_end.strftime('%H:%M')} (起课前已走完时段不再给操作窗)"
            )
        fh_entry.update(
            {
                "first_half_stem": f"{fh_start.strftime('%H:%M')}-{fh_mid.strftime('%H:%M')} ({fh_stem}干主事)",
                "second_half_branch": f"{fh_mid.strftime('%H:%M')}-{fh_end.strftime('%H:%M')} ({earth_b}支当权)",
                "pre_transition_15m": f"{fh_pre_trans.strftime('%H:%M')}-{fh_end.strftime('%H:%M')} (提前15m交气设防窗)",
                "palace": f"地盘【{earth_b}】坐天盘【{heaven_b}】" if heaven_b else f"地盘【{earth_b}】",
                "palace_notes": palace_tags,
                "key_10m_ke": active_ke,
                "all_10m_ke_line": " | ".join(item["short"] for item in ke_list),
            }
        )
        flow_hours.append(fh_entry)

    return {
        "self_checks": checks,
        "pillars": {
            "year_taisui": f"{y_s}{y_b}",
            "month_jian": f"{m_s}{m_b} (月破:{yue_po})",
            "day": f"{d_s}{d_b}",
            "cast_hour": f"{h_s}{h_b}",
            "xun_kong": "".join(b for b in BRANCHES if b in voids),
        },
        "flow_hours": flow_hours,
    }


def normalize_okx_inst_id(symbol: str, inst_type: str = "SWAP") -> tuple[str, str]:
    s = symbol.strip().upper().replace("/", "-").replace("_", "-")
    if s.endswith("-USDT-SWAP"):
        base = s[: -len("-USDT-SWAP")]
        return s, f"{base}-USDT"
    if s.endswith("-USDT"):
        base = s[: -len("-USDT")]
        return (f"{base}-USDT-SWAP" if inst_type == "SWAP" else s), f"{base}-USDT"
    if s.endswith("USDT") and len(s) > 4:
        base = s[:-4]
        return (f"{base}-USDT-SWAP" if inst_type == "SWAP" else f"{base}-USDT"), f"{base}-USDT"
    return (f"{s}-USDT-SWAP" if inst_type == "SWAP" else f"{s}-USDT"), f"{s}-USDT"


def okx_get_json(path: str, params: dict[str, str], timeout: float = 8.0) -> dict:
    qs = urllib.parse.urlencode(params)
    url = f"https://www.okx.com{path}?{qs}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; LiurenMarketPrep/2.0)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def compute_atr(candles_asc: list[dict], period: int = 14) -> float | None:
    """candles_asc sorted from oldest to newest."""
    if len(candles_asc) < 2:
        return None
    trs: list[float] = []
    for i in range(1, len(candles_asc)):
        h = candles_asc[i]["high"]
        l = candles_asc[i]["low"]
        prev_c = candles_asc[i - 1]["close"]
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        trs.append(tr)
    if not trs:
        return None
    window = trs[-period:] if len(trs) >= period else trs
    return sum(window) / len(window)


def compute_structure_diagnostics(candles_15m: list[dict]) -> dict:
    """Deterministic price/volume microstructure check over the recent 6h window."""
    recent_6h = candles_15m[-24:] if len(candles_15m) >= 24 else candles_15m
    if not recent_6h:
        return {}

    hi_6h = max(c["high"] for c in recent_6h)
    lo_6h = min(c["low"] for c in recent_6h)
    mid_6h = (hi_6h + lo_6h) / 2.0
    last_px = recent_6h[-1]["close"]
    pos_pct = ((last_px - lo_6h) / (hi_6h - lo_6h) * 100.0) if hi_6h > lo_6h else 50.0

    n = len(recent_6h)
    k1, k2 = max(1, n // 3), max(2, (2 * n) // 3)
    segs = [recent_6h[:k1], recent_6h[k1:k2], recent_6h[k2:]]
    seg_lows = [min(c["low"] for c in s) for s in segs if s]
    seg_highs = [max(c["high"] for c in s) for s in segs if s]

    higher_lows = len(seg_lows) == 3 and (seg_lows[0] <= seg_lows[1] < seg_lows[2] or seg_lows[0] < seg_lows[1] <= seg_lows[2])
    lower_highs = len(seg_highs) == 3 and (seg_highs[0] >= seg_highs[1] > seg_highs[2] or seg_highs[0] > seg_highs[1] >= seg_highs[2])

    recent_2h = recent_6h[-8:] if len(recent_6h) >= 8 else recent_6h
    lo_2h = min(c["low"] for c in recent_2h)
    hi_2h = max(c["high"] for c in recent_2h)

    high_tight = pos_pct >= 70.0 and lo_2h >= mid_6h
    low_tight = pos_pct <= 30.0 and hi_2h <= mid_6h

    confirmed = [c for c in recent_6h if c.get("confirmed", True)]
    up_vols = [c["vol"] for c in confirmed if c["close"] >= c["open"]]
    dn_vols = [c["vol"] for c in confirmed if c["close"] < c["open"]]
    avg_up = (sum(up_vols) / len(up_vols)) if up_vols else 0.0
    avg_dn = (sum(dn_vols) / len(dn_vols)) if dn_vols else 0.0
    max_up = max(up_vols) if up_vols else 0.0
    max_dn = max(dn_vols) if dn_vols else 0.0

    if max_up > 1.25 * max_dn and avg_up >= avg_dn:
        vol_bias = "买盘主攻占优（阳线峰值与均量领先）"
    elif max_dn > 1.25 * max_up and avg_dn >= avg_up:
        vol_bias = "卖盘主砸占优（阴线峰值与均量领先）"
    else:
        vol_bias = "多空量能拉锯均衡"

    warnings: list[str] = []
    if higher_lows:
        warnings.append(f"近6h分段低点阶梯抬高 (Higher Lows: {seg_lows[0]} -> {seg_lows[1]} -> {seg_lows[2]})，下方承接重心上移")
    if lower_highs:
        warnings.append(f"近6h分段高点阶梯下移 (Lower Highs: {seg_highs[0]} -> {seg_highs[1]} -> {seg_highs[2]})，上方压制重心下移")
    if high_tight:
        warnings.append("现价处6h区间上沿(>=70%)且近2h回调守稳中轴上方 (High-Tight Consolidation)，属高位吸收抛压蓄势，禁仅凭局部缩量判滞涨见顶")
    if low_tight:
        warnings.append("现价处6h区间下沿(<=30%)且近2h反抽受制中轴下方 (Low-Tight Consolidation)，属低位贴底承压，禁盲目猜底看弹")

    return {
        "pos_in_6h_range_pct": round(pos_pct, 1),
        "swing_2h_lows": seg_lows,
        "swing_2h_highs": seg_highs,
        "higher_lows": higher_lows,
        "lower_highs": lower_highs,
        "high_tight_consolidation": high_tight,
        "low_tight_consolidation": low_tight,
        "volume_regime_6h": {
            "bias": vol_bias,
            "avg_up_vol": round(avg_up, 1),
            "avg_down_vol": round(avg_dn, 1),
            "max_up_vol": round(max_up, 1),
            "max_down_vol": round(max_dn, 1),
        },
        "structure_warnings": warnings,
    }


def fetch_okx_snapshot(symbol: str, inst_type: str = "SWAP") -> dict:
    inst_id, index_id = normalize_okx_inst_id(symbol, inst_type=inst_type)
    try:
        c15_raw = okx_get_json("/api/v5/market/candles", {"instId": inst_id, "bar": "15m", "limit": "32"})
        if c15_raw.get("code") != "0" or not c15_raw.get("data"):
            return {
                "ok": False,
                "inst_id": inst_id,
                "error": f"OKX 未返回 {inst_id} K线数据: {c15_raw.get('msg', 'empty data')}",
                "fallback_instruction": "严禁估算或编造价位！请立即向用户索取当前现价与近 4~6 小时高低点（或 K 线截图）。",
            }

        # CRITICAL: OKX returns newest candle at index 0 -> reverse to chronological order!
        candles_15m = []
        for row in reversed(c15_raw["data"]):
            ts_ms = int(row[0])
            candles_15m.append(
                {
                    "time_bjt": datetime.fromtimestamp(ts_ms / 1000.0, tz=BJT).strftime("%m-%d %H:%M"),
                    "open": float(row[1]),
                    "high": float(row[2]),
                    "low": float(row[3]),
                    "close": float(row[4]),
                    "vol": float(row[5]),
                    "confirmed": row[8] == "1" if len(row) > 8 else True,
                }
            )

        last_price = candles_15m[-1]["close"]
        atr_15m = compute_atr(candles_15m, period=14)
        recent_6h = candles_15m[-24:] if len(candles_15m) >= 24 else candles_15m
        recent_4h = candles_15m[-16:] if len(candles_15m) >= 16 else candles_15m

        high_6h = max(c["high"] for c in recent_6h)
        low_6h = min(c["low"] for c in recent_6h)
        high_4h = max(c["high"] for c in recent_4h)
        low_4h = min(c["low"] for c in recent_4h)
        amp_6h_pct = ((high_6h - low_6h) / low_6h * 100.0) if low_6h > 0 else 0.0

        # Optional daily context (prev_day & today for 1Dutc and 1D)
        daily_context: dict = {}
        for bar_key in ("1Dutc", "1D"):
            try:
                d_raw = okx_get_json("/api/v5/market/candles", {"instId": inst_id, "bar": bar_key, "limit": "2"})
                rows = d_raw.get("data") or []
                if rows:
                    asc = list(reversed(rows))
                    parsed_days = []
                    for r in asc:
                        o, h, l, c = float(r[1]), float(r[2]), float(r[3]), float(r[4])
                        chg_pct = ((c - o) / o * 100.0) if o > 0 else 0.0
                        parsed_days.append(
                            {
                                "time_bjt": datetime.fromtimestamp(int(r[0]) / 1000.0, tz=BJT).strftime("%m-%d %H:%M"),
                                "open": o,
                                "high": h,
                                "low": l,
                                "close": c,
                                "change_pct": f"{chg_pct:+.2f}%",
                                "confirmed": r[8] == "1" if len(r) > 8 else True,
                            }
                        )
                    bar_info: dict = {}
                    if len(parsed_days) >= 2:
                        bar_info["prev_day"] = parsed_days[-2]
                        bar_info["today"] = parsed_days[-1]
                    else:
                        bar_info["today"] = parsed_days[-1]
                    daily_context[bar_key] = bar_info
            except Exception:
                pass

        # Optional derivative metrics (Mark Price, Index Price, Funding Rate)
        mark_price = None
        index_price = None
        funding_rate = None
        next_funding_bjt = None

        if inst_id.endswith("-SWAP"):
            try:
                mp = okx_get_json("/api/v5/public/mark-price", {"instType": "SWAP", "instId": inst_id})
                if mp.get("data"):
                    mark_price = float(mp["data"][0]["markPx"])
            except Exception:
                pass
            try:
                idx = okx_get_json("/api/v5/market/index-tickers", {"instId": index_id})
                if idx.get("data"):
                    index_price = float(idx["data"][0]["idxPx"])
            except Exception:
                pass
            try:
                fr = okx_get_json("/api/v5/public/funding-rate", {"instId": inst_id})
                if fr.get("data"):
                    funding_rate = float(fr["data"][0]["fundingRate"])
                    ft_ms = int(fr["data"][0].get("fundingTime", "0") or "0")
                    if ft_ms:
                        next_funding_bjt = datetime.fromtimestamp(ft_ms / 1000.0, tz=BJT).strftime("%m-%d %H:%M")
            except Exception:
                pass

        basis_pct = None
        if mark_price and index_price and index_price > 0:
            basis_pct = (mark_price - index_price) / index_price * 100.0

        risk_anchors = {}
        if atr_15m is not None:
            buf = 0.5 * atr_15m
            be_move = 1.3 * atr_15m
            chop_thresh = 1.8 * atr_15m
            risk_anchors = {
                "atr_14_15m": round(atr_15m, 6),
                "atr_pct_of_price": f"{(atr_15m / last_price * 100.0):.2f}%",
                "stop_buffer_0.5_atr": round(buf, 6),
                "long_structural_stop_4h_low": round(low_4h - buf, 6),
                "short_structural_stop_4h_high": round(high_4h + buf, 6),
                "breakeven_trigger_distance_1.3_atr": round(be_move, 6),
                "consolidation_6h_range_vs_1.8_atr": {
                    "actual_6h_range": round(high_6h - low_6h, 6),
                    "threshold_1.8_atr": round(chop_thresh, 6),
                    "is_choppy_dull": (high_6h - low_6h) < chop_thresh,
                },
            }

        structure_diag = compute_structure_diagnostics(candles_15m)

        return {
            "ok": True,
            "inst_id": inst_id,
            "last_price": last_price,
            "mark_price": mark_price,
            "index_price": index_price,
            "mark_index_basis_pct": round(basis_pct, 4) if basis_pct is not None else None,
            "funding_rate_pct": f"{funding_rate * 100.0:.4f}%" if funding_rate is not None else None,
            "next_funding_bjt": next_funding_bjt,
            "range_4h": {"low": low_4h, "high": high_4h},
            "range_6h": {"low": low_6h, "high": high_6h, "amplitude_pct": f"{amp_6h_pct:.2f}%"},
            "structure_diagnostics": structure_diag,
            "daily_context": daily_context,
            "dynamic_atr_anchors": risk_anchors,
            "recent_8_candles_15m_asc": candles_15m[-8:],
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {
            "ok": False,
            "inst_id": inst_id,
            "error": f"网络或接口不可达 ({type(exc).__name__}: {exc})",
            "fallback_instruction": "当前环境无法直连 OKX 公共接口。严禁编造或猜测价格！请向用户询问当前现价、近 4 小时高低点（或让用户贴一张 15m K 线截图），拿到实盘数字后再给出精确止损位。",
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="大六壬股票/永续合约实盘与流时干支刻前置准备工具")
    parser.add_argument(
        "--cast-time",
        help="起课北京时间，格式 'YYYY-MM-DD HH:MM'（省略则取当前北京时间）",
        default=None,
    )
    parser.add_argument(
        "--pillars",
        help="四柱干支，空格分隔，如 '丙午 己亥 甲寅 丁卯'",
        default=None,
    )
    parser.add_argument("--void", help="日柱旬空（可选，如 '子丑'，用于交叉校验）", default=None)
    parser.add_argument("--yuejiang", help="月将地支（可选，如 '寅'，用于自动排流时天地盘合冲）", default=None)
    parser.add_argument("--flow-hours", type=int, default=5, help="向后推演流时个数（默认 5 个 = 10 小时）")
    parser.add_argument("--symbol", help="OKX 标的（可选，如 SNDKUSDT / BTC-USDT-SWAP）", default=None)
    parser.add_argument("--inst-type", choices=["SWAP", "SPOT"], default="SWAP", help="OKX 交易类型")
    args = parser.parse_args()

    if args.cast_time:
        cast_bjt = datetime.strptime(args.cast_time.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=BJT)
    else:
        cast_bjt = datetime.now(tz=BJT)

    output: dict = {
        "market_calendar": build_us_session_info(cast_bjt),
    }

    if args.pillars:
        pillars = parse_pillars(args.pillars)
        output["liuren_schedule"] = analyze_liuren_schedule(
            cast_bjt=cast_bjt,
            pillars=pillars,
            void_override=args.void,
            yuejiang=args.yuejiang,
            num_flow_hours=args.flow_hours,
        )

    if args.symbol:
        output["okx_market"] = fetch_okx_snapshot(args.symbol, inst_type=args.inst_type)

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
