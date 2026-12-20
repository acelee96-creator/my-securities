#!/usr/bin/env python3
"""규칙 대회 1.0  (주문 기능 없음)

여러 매매 규칙을 같은 종목·같은 비용·같은 방식으로 시험해 '그냥 보유' 와 비교합니다.
hq.py 가 한 달에 한 번 자동으로 부릅니다. 직접 돌리려면: python3 research.py

방식
- 시작 금액을 그때 시험할 수 있는 종목 수로 똑같이 나누고, 규칙이 '보유' 라고 한 종목만 삽니다. 나머지는 현금.
- 매달 첫 거래일에 비중을 다시 맞춥니다. 비교 기준인 '그냥 보유' 도 똑같이 합니다.
- 종가로 판단하고 다음 거래일 시가에 거래합니다. 사고팔 때마다 비용을 뺍니다.

합격 기준(결과를 보기 전에 정함)
  손실 대비 수익 = 1년 평균 수익률 / 최대 손실폭
  ① 앞 기간 ② 뒤 기간 ③ 부진했던 비교 종목 모두에서 보유보다 높고, ④ 숫자를 바꾼 2가지에서도 전체 기간에 높을 것
  → 넷 다 만족하고 전체 수익률도 보유의 80% 이상이면 '합격', 수익률만 모자라면 '방어용', 나머지는 '탈락'
"""
import datetime as dt
import html
import json
import pathlib
import sys

import numpy as np
import pandas as pd

import signal_board as sb

VERSION = 4
GOAL = 5                    # 목표 배수(1억 → 5억)
TEAM = ("그냥 보유", "200일 평균", "100일 평균", "변동성 조절")      # 대시보드에서 나란히 돌리는 가상 계좌
CONTROL = {"CSCO": "시스코", "IBM": "IBM", "NOK": "노키아", "ERIC": "에릭슨", "XRX": "제록스", "UMC": "UMC", "STM": "ST마이크로", "WOLF": "울프스피드", "HPQ": "HP", "T": "AT&T"}
SPLIT = "2013-01-01"       # 앞 기간 / 뒤 기간 경계
MIN_BARS = 253             # 모든 규칙을 계산할 수 있을 때부터 참가
MIN_NAMES = 4              # 이만큼 모여야 시작
COST = sb.COST
EVERY_DAYS = 30
HERE = pathlib.Path(__file__).resolve().parent


# ------------------------------ 규칙: 종가표 → 보유 정도(0~1) ------------------------------
# 한 종목의 종가(Series)를 받아, 날짜마다 '그날 종가까지 보고' 정한 보유 정도를 돌려준다.
def _state(buy, sell):
    """buy 인 날 켜지고 sell 인 날 꺼지는 상태. 같은 날 둘 다면 sell 우선."""
    s = pd.Series(np.where(sell, 0.0, np.where(buy, 1.0, np.nan)), index=buy.index)
    return s.ffill().fillna(0.0)


def _monthly(s):
    """매달 첫 거래일 값만 남기고 다음 달까지 유지."""
    m = s.index.str[:7]
    first = np.r_[True, m[1:] != m[:-1]]
    return s.where(first).ffill().fillna(0.0)


def hold(c):
    return pd.Series(1.0, index=c.index)


def band(c, n=200, b=0.03):
    gap = c / c.rolling(n).mean() - 1
    return _state(gap > b, gap < -b)


def cross(c, a=50, n=200):
    return (c.rolling(a).mean() > c.rolling(n).mean()).astype(float)


def momentum(c, n=252):
    return _monthly((c > c.shift(n)).astype(float))


def breakout(c, hi=100, lo=50):
    return _state(c >= c.rolling(hi).max(), c <= c.rolling(lo).min())


def pullback(c, low=10, n=200):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean()
    rsi = 100 * up / (up + dn).replace(0, np.nan)
    return _state((rsi < low) & (c > c.rolling(n).mean()), c > c.rolling(5).mean())


def dip(c, drop=0.30):
    top = c.rolling(252, min_periods=1).max()
    return _state(c <= top * (1 - drop), c >= top)


def trail(c, stop=0.25, n=200):
    v, ma = c.to_numpy(), c.rolling(n).mean().to_numpy()
    out, on, peak = np.zeros(len(v)), True, 0.0
    for i, x in enumerate(v):
        if on:
            peak = max(peak, x)
            if x < peak * (1 - stop):
                on = False
        elif x > ma[i]:
            on, peak = True, x
        out[i] = on
    return pd.Series(out, index=c.index)


def voltarget(c, target=0.30, n=60):
    vol = c.pct_change().rolling(n).std() * np.sqrt(252)
    return _monthly((target / vol).clip(upper=1.0))


def diagonal(c, turn=0.15, near=0.03, tilt=None):
    """빗각: 최근 두 변곡 고점을 이은 사선을 종가가 뚫고 올라간 뒤, 선 근처(near)까지 눌리면 사고 선 아래로 near 넘게 내려가면 판다.
    고점은 그 뒤로 turn 만큼 빠진 날에야 확정한다(나중에 알게 된 고점을 미리 쓰지 않는다). 사선은 로그 가격 기준.
    tilt 는 비교 시험용: 고점을 잇는 대신 마지막 고점에서 이 기울기(하루 로그 변화)로 선을 긋는다."""
    v = np.log(c.to_numpy())
    down, up = np.log(1 - turn), -np.log(1 - turn)
    lo_near, hi_near = np.log(1 - near), np.log(1 + near)
    out, highs = np.zeros(len(v)), []
    rising, ext = True, 0            # 지금 오르는 구간인지, 그 구간의 최고(최저) 위치
    line = trade = None              # (기준 위치, 기준 값, 기울기)
    broke = False
    at = lambda ln, i: ln[1] + ln[2] * (i - ln[0])
    for i, x in enumerate(v):
        if rising:
            if x > v[ext]:
                ext = i
            elif x - v[ext] <= down:                       # 고점 확정
                highs.append(ext)
                rising, ext = False, i
                if len(highs) >= 2:
                    a, b = highs[-2], highs[-1]
                    line, broke = (b, v[b], (v[b] - v[a]) / (b - a) if tilt is None else tilt), False
        elif x < v[ext]:
            ext = i
        elif x - v[ext] >= up:                             # 저점 확정, 다시 상승 구간
            rising, ext = True, i
        if trade:
            if x < at(trade, i) + lo_near:
                trade, broke = None, False
        elif line:
            gap = x - at(line, i)
            if gap > hi_near:
                broke = True
            elif broke and gap >= lo_near:
                trade = line
            elif gap < lo_near:
                broke = False
        out[i] = trade is not None
    return pd.Series(out, index=c.index)


def pivots(v, turn):
    """변곡점 목록 [(확정된 날, 실제 위치, 'H' 고점 | 'L' 저점)]. turn 만큼 되돌린 날에야 확정한다. v 는 로그 가격."""
    down, up, out, rising, ext = np.log(1 - turn), -np.log(1 - turn), [], True, 0
    for i, x in enumerate(v):
        if rising:
            if x > v[ext]:
                ext = i
            elif x - v[ext] <= down:
                out.append((i, ext, "H"))
                rising, ext = False, i
        elif x < v[ext]:
            ext = i
        elif x - v[ext] >= up:
            out.append((i, ext, "L"))
            rising, ext = True, i
    return out


def threept(c, kind="HHL", turn=0.15, near=0.03, look=4, tilt=None):
    """세 점 빗각. HHL(고고저) = 두 고점을 이은 선에 저점이 닿음, LLH(저저고) = 두 저점을 이은 선에 고점이 닿음.
    세 번째 점이 선에서 near 안에 있을 때만 완성으로 보고(가장 최근 두 점부터 look 개까지 찾음), 그 뒤
    종가가 선보다 near 넘게 위에 있다가 선 근처로 눌리면 매수, 선보다 near 넘게 아래로 가면 매도.
    tilt 는 비교 시험용: 완성된 빗각과 같은 날, 세 번째 점을 지나는 다른 기울기의 선을 쓴다."""
    v = np.log(c.to_numpy())
    lo, hi = np.log(1 - near), np.log(1 + near)
    base, third = kind[0], kind[2]
    ready, past, seen = {}, [], pivots(v, turn)
    for day, pos, typ in seen:
        if typ == third:
            pts = past[-look:]
            pairs = sorted(((a, b) for k, b in enumerate(pts) for a in pts[:k] if b < pos), key=lambda q: (-q[1], -q[0]))
            for a, b in pairs:
                slope = (v[b] - v[a]) / (b - a)
                if lo <= v[pos] - (v[b] + slope * (pos - b)) <= hi:
                    ready[day] = (pos, v[pos] if tilt is not None else v[b] + slope * (pos - b), slope if tilt is None else tilt)
                    break
        if typ == base:
            past.append(pos)
    out, line, trade, above = np.zeros(len(v)), None, None, False
    at = lambda ln, i: ln[1] + ln[2] * (i - ln[0])
    for i, x in enumerate(v):
        if i in ready:
            line, above = ready[i], False
        if trade:
            if x < at(trade, i) + lo:
                trade, above = None, False
        elif line:
            gap = x - at(line, i)
            if gap > hi:
                above = True
            elif gap < lo:
                above = False
            elif above:
                trade = line
        out[i] = trade is not None
    return pd.Series(out, index=c.index)


def hhl(c, turn=0.15, **kw):
    return threept(c, "HHL", turn, **kw)


def llh(c, turn=0.15, **kw):
    return threept(c, "LLH", turn, **kw)


def rotate(closes, ready, n=126, part=3):
    """매달 최근 n일 수익률 상위 1/part 종목만 똑같이 나눠 보유."""
    ret = closes / closes.shift(n) - 1
    rank = ret.where(ready).rank(axis=1, ascending=False, method="first")
    k = np.maximum(1, np.round(ready.sum(axis=1) / part))
    w = rank.le(k, axis=0).astype(float).div(k, axis=0)
    m = w.index.str[:7]
    first = np.r_[True, m[1:] != m[:-1]]
    return w.where(pd.Series(first, index=w.index), np.nan).ffill().fillna(0.0)


RULES = [  # 이름, 설명, 함수, 기본값, 바꿔 볼 값 2가지
    ("그냥 보유", "모든 종목을 똑같이 나눠 계속 보유. 이겨야 하는 기준.", hold, {}, []),
    ("200일 평균", "200일 평균보다 3% 위면 사고 3% 아래면 판다.", band, {"n": 200}, [{"n": 150}, {"n": 250}]),
    ("100일 평균", "100일 평균보다 3% 위면 사고 3% 아래면 판다.", band, {"n": 100}, [{"n": 75}, {"n": 125}]),
    ("골든크로스", "50일 평균이 200일 평균보다 위에 있는 동안만 보유.", cross, {"a": 50}, [{"a": 20}, {"a": 100}]),
    ("1년 모멘텀", "매달 확인해 1년 전보다 올라 있으면 보유.", momentum, {"n": 252}, [{"n": 189}, {"n": 126}]),
    ("신고가 돌파", "100일 최고가를 찍으면 사고 50일 최저가를 찍으면 판다.", breakout, {"hi": 100, "lo": 50}, [{"hi": 50, "lo": 25}, {"hi": 200, "lo": 100}]),
    ("상승 중 눌림목", "200일 평균 위에서 며칠 급락하면 사고 5일 평균을 회복하면 판다.", pullback, {"low": 10}, [{"low": 5}, {"low": 20}]),
    ("폭락 매수", "1년 최고가보다 30% 빠지면 사고 최고가를 회복하면 판다.", dip, {"drop": 0.30}, [{"drop": 0.20}, {"drop": 0.40}]),
    ("25% 손절", "최고점보다 25% 빠지면 팔고 200일 평균 위로 오면 다시 산다.", trail, {"stop": 0.25}, [{"stop": 0.15}, {"stop": 0.35}]),
    ("변동성 조절", "많이 출렁일수록 적게 보유. 매달 비중을 맞춘다.", voltarget, {"target": 0.30}, [{"target": 0.25}, {"target": 0.40}]),
    ("빗각 고고저", "두 고점을 이은 선에 저점이 닿으면 완성. 그 뒤 선까지 눌리면 사고 선 아래로 3% 내려가면 판다.", hhl, {"turn": 0.15}, [{"turn": 0.10}, {"turn": 0.20}]),
    ("빗각 저저고", "두 저점을 이은 선에 고점이 닿으면 완성. 선을 뚫은 뒤 선까지 눌리면 사고 선 아래로 3% 내려가면 판다.", llh, {"turn": 0.15}, [{"turn": 0.10}, {"turn": 0.20}]),
    ("빗각 고고 돌파", "두 고점을 이은 사선을 뚫은 뒤 선까지 눌리면 사고, 선 아래로 3% 내려가면 판다.", diagonal, {"turn": 0.15}, [{"turn": 0.10}, {"turn": 0.20}]),
    ("강한 종목 갈아타기", "매달 최근 6개월 많이 오른 상위 1/3 종목만 보유.", rotate, {"n": 126}, [{"n": 63}, {"n": 252}]),
]


# ------------------------------ 시험 ------------------------------
def table(data):
    """{티커: [(날짜, 시가, 종가)]} → 시가표, 종가표(빈 날은 직전 종가), 참가 가능표."""
    good = {t: b for t, b in data.items() if len(b) >= MIN_BARS}
    close = pd.DataFrame({t: pd.Series([x[2] for x in b], index=[x[0] for x in b]) for t, b in good.items()}).sort_index()
    op = pd.DataFrame({t: pd.Series([x[1] if x[1] > 0 else np.nan for x in b], index=[x[0] for x in b]) for t, b in good.items()}).reindex(close.index)
    count = close.notna().cumsum()
    filled = close.ffill()
    op = op.fillna(filled.shift(1)).fillna(filled)
    return op, filled, close, count >= MIN_BARS


def weights(fn, kw, raw, filled, ready):
    """날짜 × 종목의 목표 비중. 각 종목의 신호는 그 종목 자신의 거래일만으로 계산한다."""
    if fn is rotate:
        return rotate(filled, ready, **kw)
    s = pd.DataFrame({t: fn(raw[t].dropna(), **kw) for t in raw}).reindex(raw.index).ffill().fillna(0.0)
    n = ready.sum(axis=1).replace(0, np.nan)
    return s.where(ready, 0.0).div(n, axis=0).fillna(0.0)


def simulate(w, op, filled, ready, cost=COST, after=None):
    """어제 종가 기준 목표 비중으로 오늘 시가에 거래. 신호가 바뀐 종목은 바로, 전체 비중은 매달 첫 거래일에 맞춘다.
    after 를 주면 그 날짜 다음 거래일부터 시작한다(가상 계좌용)."""
    W, O, C = w.to_numpy(), op.to_numpy(), filled.to_numpy()
    R = ready.to_numpy()
    names = R.sum(axis=1)
    start = int(np.argmax(names >= MIN_NAMES)) + 1
    days = w.index
    if after:
        start = int(np.searchsorted(np.array(days, dtype=str), after, side="right"))
    month = np.array([d[:7] for d in days])
    O, C = np.nan_to_num(O), np.nan_to_num(C)
    units, cash, eq, traded = np.zeros(W.shape[1]), 1.0, [], 0.0
    prev = np.zeros(W.shape[1])
    for i in range(start, len(days)):
        want, o = W[i - 1], O[i]
        full = i == start or month[i] != month[i - 1] or names[i - 1] != names[i - 2]
        move = np.ones(len(want), bool) if full else ((want > 0) != (prev > 0))
        if move.any():
            have = units * o
            total = cash + have.sum()
            diff = np.where(move, want * total - have, 0.0)
            diff = np.where(move, want * (total - cost * np.abs(diff).sum()) - have, 0.0)
            buy, sell = diff.clip(min=0), (-diff).clip(min=0)
            money = cash + sell.sum() * (1 - cost)
            if buy.sum() * (1 + cost) > money > 0:
                buy *= money / (buy.sum() * (1 + cost))
            units = units + np.divide(buy - sell, o, out=np.zeros_like(o), where=o > 0)
            cash = money - buy.sum() * (1 + cost)
            traded += (buy.sum() + sell.sum()) / total
            prev = want.copy()
        eq.append(cash + (units * C[i]).sum())
    s = pd.Series(eq, index=days[start:])
    s.attrs["turn"] = traded / 2 / (len(eq) / 252) if eq else 0.0
    s.attrs["stock"] = 1 - cash / eq[-1] if eq else 0.0
    return s


def goal(curve, years):
    """매달 첫 거래일에 시작했다고 보고, years 년 안에 목표 배수에 닿은 비율과 끝난 뒤 금액 배수."""
    v, m = curve.to_numpy(), curve.index.str[:7]
    n = int(years * 252)
    starts = [i for i in range(1, len(v) - n) if m[i] != m[i - 1]]
    if len(starts) < 24:
        return None
    runs = [v[i:i + n + 1] / v[i] for i in starts]
    end = np.array([r[-1] for r in runs])
    return {"hit": float(np.mean([r.max() >= GOAL for r in runs])), "mid": float(np.median(end)), "low": float(end.min()), "loss": float((end < 1).mean())}


def accounts(data, after):
    """대시보드용 가상 계좌 네 개를 after 다음 거래일부터 같은 조건으로 굴린다."""
    op, filled, raw, ready = table(data)
    out = []
    for name, desc, fn, kw, _ in RULES:
        if name in TEAM:
            w = weights(fn, kw, raw, filled, ready)
            s = simulate(w, op, filled, ready, after=after)
            out.append({"name": name, "desc": desc, "days": list(s.index), "v": [float(x) for x in s], "stock": float(s.attrs["stock"]), "next": float(w.iloc[-1].sum())})
    return out


def measure(s, a=None, b=None):
    base = 1.0
    if a:
        before = s[s.index < a]
        base = before.iloc[-1] if len(before) else 1.0
        s = s[s.index >= a]
    if b:
        s = s[s.index < b]
    if len(s) < 252:
        return None
    years = (dt.date.fromisoformat(s.index[-1]) - dt.date.fromisoformat(s.index[0])).days / 365.25
    cagr = (s.iloc[-1] / base) ** (1 / years) - 1
    mdd = float((s / s.cummax().clip(lower=base) - 1).min())
    return {"cagr": float(cagr), "mdd": mdd, "score": float(cagr / max(-mdd, 1e-9))}


def contest(data, split=SPLIT):
    op, filled, raw, ready = table(data)
    out = []
    for name, desc, fn, kw, alts in RULES:
        s = simulate(weights(fn, kw, raw, filled, ready), op, filled, ready)
        out.append({"name": name, "desc": desc, "all": measure(s), "early": measure(s, None, split), "late": measure(s, split),
                    "turn": s.attrs["turn"], "alts": [measure(simulate(weights(fn, dict(kw, **a), raw, filled, ready), op, filled, ready)) for a in alts],
                    "curve": s})
    return out, list(raw.columns)


def judge(main, control):
    base, cbase = main[0], control[0]
    for r, c in zip(main[1:], control[1:]):
        win = lambda a, b: bool(a and b and a["score"] > b["score"])
        checks = [win(r["early"], base["early"]), win(r["late"], base["late"]), win(c["all"], cbase["all"]),
                  all(win(a, base["all"]) for a in r["alts"])]
        r["checks"] = checks
        r["verdict"] = "탈락" if not all(checks) else "합격" if r["all"]["cagr"] >= 0.8 * base["all"]["cagr"] else "방어용"
    main[0].update(checks=[], verdict="기준")


def run(data, control):
    main, names = contest(data)
    ctrl, cnames = contest(control)
    judge(main, ctrl)
    days = list(main[0]["curve"].index)
    rows = [{k: r[k] for k in ("name", "desc", "all", "early", "late", "turn", "alts", "checks", "verdict")} | {"control": c["all"]}
            | ({"goal": {y: [goal(r["curve"], int(y)), goal(c["curve"], int(y))] for y in ("5", "10", "15", "20")}} if r["name"] in TEAM else {}) for r, c in zip(main, ctrl)]
    return {"version": VERSION, "made": dt.date.today().isoformat(), "from": days[0], "to": days[-1], "cfrom": ctrl[0]["curve"].index[0],
            "names": names, "cnames": cnames, "rows": rows}


# ------------------------------ 화면 ------------------------------
def build_page(res, path):
    e = html.escape
    p = lambda v: f"{v * 100:.1f}%"
    cell = lambda m: f"<td>{p(m['cagr'])}<small>손실 {p(m['mdd'])}</small></td>" if m else "<td>-</td>"
    order = {"기준": 0, "합격": 1, "방어용": 2, "탈락": 3}
    rows = ""
    for r in sorted(res["rows"], key=lambda r: (order[r["verdict"]], -r["all"]["score"])):
        marks = "".join(f"<li>{'통과' if ok else '실패'}: {t}</li>" for ok, t in zip(r["checks"], ("2012년까지", "2013년부터", "부진했던 종목", "숫자 바꿔도")))
        rows += (f"<tr class='{'ok' if r['verdict'] in ('합격', '방어용') else ''}'><th scope='row'>{e(r['name'])}<small>{e(r['desc'])}</small></th><td><b>{r['verdict']}</b></td>"
                 f"{cell(r['all'])}{cell(r['early'])}{cell(r['late'])}{cell(r['control'])}<td>{r['turn']:.1f}배</td><td><ul>{marks}</ul></td></tr>")
    ok = [r["name"] for r in res["rows"] if r["verdict"] == "합격"]
    dfn = [r["name"] for r in res["rows"] if r["verdict"] == "방어용"]
    head = f"합격한 규칙: {', '.join(ok)}" if ok else "합격한 규칙은 없습니다"
    sub = f"수익은 줄지만 손실을 꾸준히 줄인 방어용 규칙: {', '.join(dfn)}." if dfn else "손실 대비 수익이 꾸준히 더 좋았던 방어용 규칙도 없습니다." if not ok else ""
    names = ", ".join(sb.STOCKS.get(n, n) for n in res["names"])
    cn = ", ".join(CONTROL.get(n, n) for n in res["cnames"])
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>규칙 대회 결과</title><style>
:root{{color-scheme:light dark;--bg:#fcfcfb;--ink:#0b0b0b;--mut:#52514e;--line:#e1e0d9;--ok:#eef4fc}}@media(prefers-color-scheme:dark){{:root{{--bg:#1a1a19;--ink:#fff;--mut:#c3c2b7;--line:#383835;--ok:#1d2a3a}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,"Malgun Gothic","Apple SD Gothic Neo",sans-serif;word-break:keep-all}}main{{max-width:1120px;margin:auto;padding:20px 16px 64px}}a{{color:inherit}}h1{{font-size:26px;line-height:1.35;margin:24px 0 8px}}h2{{font-size:19px;margin:40px 0 8px}}small{{display:block;color:var(--mut);font-size:13px;font-weight:400}}.mut{{color:var(--mut)}}
.s{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}}th,td{{padding:12px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}td{{white-space:nowrap}}th{{min-width:150px}}thead th{{font-size:14px;font-weight:500;color:var(--mut);min-width:0}}tr.ok{{background:var(--ok)}}td ul{{margin:0;padding:0;list-style:none;font-size:13px}}main>ul{{padding-left:20px}}main>ul li{{margin-bottom:8px}}
</style></head><body><main><a href="index.html">← 나만의 증권사</a><h1>{e(head)}</h1><p>{e(sub)}</p><p class="mut">{res['from']} ~ {res['to']} · {res['made']} 계산</p>
<div class="s"><table><thead><tr><th scope="col">규칙</th><th scope="col">판정</th><th scope="col">전체 1년 평균</th><th scope="col">2012년까지</th><th scope="col">2013년부터</th><th scope="col">부진했던 종목</th><th scope="col">1년 매매량</th><th scope="col">시험</th></tr></thead><tbody>{rows}</tbody></table></div>
<h2>합격 기준</h2><ul><li>네 가지 시험에서 모두 <b>손실 대비 수익</b>(1년 평균 수익률 ÷ 최대 손실폭)이 그냥 보유보다 높아야 합니다. 하나라도 지면 탈락입니다.</li><li>모두 통과하고 수익률도 보유의 80% 이상이면 합격, 수익률이 그보다 낮으면 방어용입니다.</li><li>기준은 결과를 보기 전에 정했습니다.</li></ul>
<h2>읽을 때 주의</h2><ul><li>시험 종목: {e(names)}. 상장 1년이 지난 때부터 참가했습니다.</li><li>이 종목들은 지금 유명해진 뒤에 고른 것이라 <b>모든 수익률이 부풀려져 있습니다.</b> 크기보다 보유와의 차이를 보세요.</li><li>부진했던 종목: {e(cn)} ({res['cfrom']}부터). 주가가 오래 부진했던 큰 회사를 골랐습니다. 망해서 사라진 회사는 들어 있지 않습니다.</li><li>규칙을 많이 시험할수록 우연히 좋아 보이는 것이 나옵니다. 합격해도 가상 계좌로 더 확인해야 합니다.</li><li>거래마다 비용 {COST * 100:g}%를 뺐습니다. 매매가 잦은 규칙은 세금 때문에 실제 성적이 더 나빠집니다. 배당·환율은 넣지 않았습니다.</li></ul></main></body></html>"""
    path.parent.mkdir(exist_ok=True)
    path.write_text(page, encoding="utf-8")


def monthly(data, folder, page):
    """결과가 없거나 한 달이 지났으면 다시 시험하고, 화면은 매번 만든다."""
    path = folder / "research.json"
    res = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    old = not res or res["version"] != VERSION or (dt.date.today() - dt.date.fromisoformat(res["made"])).days >= EVERY_DAYS
    if old:
        print("   비교 종목 시세 받기")
        control = sb.fetch(CONTROL)
        if sum(bool(b) for b in control.values()) < 7:
            raise RuntimeError("비교 종목 시세를 충분히 받지 못함")
        res = run(data, control)
        path.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        for r in res["rows"]:
            print(f"   {r['name']}: {r['verdict']} / 1년 평균 {r['all']['cagr'] * 100:.1f}%, 최대 손실 {r['all']['mdd'] * 100:.0f}%")
    build_page(res, page)
    return res


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    (HERE / "data").mkdir(exist_ok=True)
    monthly(sb.fetch(sb.STOCKS), HERE / "data", HERE / "site" / "research.html")
