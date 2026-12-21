#!/usr/bin/env python3
"""국내 가상 계좌의 규칙을 지난 몇 년의 실제 시세로 돌려 보는 시험 (조회 전용, 주문 없음)

  hq.py 가 시험 결과(data/kr_backtest.json)가 없을 때 한 번만 부른다.
  시세는 야후에서 받는다. 공시와 수급은 지난 자료가 없어 넣지 않는다.
"""
import datetime
import json
import time

import numpy as np
import pandas as pd

import kr

VERSION = 1
OUT = kr.DATA / "kr_backtest.json"
FIRST = "2021-01-04"                     # 시험을 시작하는 날
LOAD_FROM = "2020-01-01"                 # 처음 신호에 필요한 앞선 자료
THIS_YEAR = "2026"


def download(codes):
    """야후 일봉. 열은 종목 코드, 행은 날짜."""
    import yfinance as yf
    parts, t0 = {k: [] for k in ("Open", "High", "Low", "Close", "Volume")}, time.time()
    tick = list(codes.items())
    for a in range(0, len(tick), 150):
        if time.time() - t0 > 1200:
            raise TimeoutError("시세를 받는 데 너무 오래 걸림")
        part = dict(tick[a: a + 150])
        d = yf.download(list(part.values()), start=LOAD_FROM, auto_adjust=False, actions=False, progress=False, threads=True, group_by="column")
        back = {v: k for k, v in part.items()}
        for k in parts:
            x = d[k].rename(columns=back)
            x.index = pd.to_datetime(x.index).strftime("%Y-%m-%d")
            parts[k].append(x.astype("float64"))
    out = {k: pd.concat(v, axis=1) for k, v in parts.items()}
    out = {k: v.loc[:, ~v.columns.duplicated()] for k, v in out.items()}
    return out


def shape(raw, days):
    """야후 자료를 kr.py 가 쓰는 모양으로 바꾼다. 하루 ±32%를 넘는 변화는 반영 안 된 분할로 보고 이어 붙인다."""
    # 종목마다 따로 흩어진 표를 한 덩어리로 다시 만든다(안 그러면 계산이 수십 배 느려진다)
    col = list(raw["Close"].columns)
    solid = lambda d: pd.DataFrame(d.to_numpy(dtype="float64", copy=True), index=d.index, columns=d.columns)
    raw = {k: solid(v.reindex(index=days, columns=col)) for k, v in raw.items()}
    c = raw["Close"].where(raw["Close"] > 0).ffill(limit=20)
    prev = c.shift(1)
    r = c / prev
    fac = r.where((r > 1.32) | (r < 0.68)).fillna(1.0)
    cum = fac[::-1].cumprod()[::-1].shift(-1).fillna(1.0)
    v = raw["Volume"].fillna(0)
    P = {"Close": c, "Changes": c - prev * fac, "Volume": v}
    for k in ("Open", "High", "Low"):
        P[k] = raw[k].where(raw[k] > 0)
    A = {"C": c * cum, "V": v / cum, "A": c * v}
    for k, n in (("Open", "O"), ("High", "H"), ("Low", "L")):
        A[n] = P[k].fillna(c) * cum
    return {k: solid(v) for k, v in P.items()}, {k: solid(v) for k, v in A.items()}


def picks_of(day, days, P, A, info, text, ks, kq):
    """kr.one_screen + kr.choose 와 같은 결과를, 화면용 값을 빼고 빠르게 계산한다. (천장 점수, 고른 종목)"""
    i = days.index(day)
    n = info[P["Close"].loc[day].reindex(info.index) > 0]
    lo = max(0, i - 260)
    X = {k: v.iloc[lo: i + 1][n.index] for k, v in A.items()}
    j = i - lo
    s = kr.vcp(X, j)
    s["prob"] = kr.replay(X, j, np.random.default_rng(7))
    s["liq"] = kr.tradable(X, j, n)
    s["atr"] = kr.atr(X, j)
    top = kr.ceiling(X, j, n.index, ks, kq, day)
    amt = (X["A"].iloc[-20:].mean() / 1e8).fillna(0)
    move = (X["C"].iloc[-1] / X["C"].iloc[-2] - 1).abs()
    rows = []
    for c, r in s[s.liq & (s.vcp.round(1) >= 60) & (s.prob.round(3) >= 0.55)].iterrows():
        if not r.atr > 0:
            continue
        p = kr.plan(int(round(P["Close"].at[day, c])), r.atr)
        rows.append({"cd": c, "nm": n.at[c, "Name"], "mk": "K" if n.at[c, "Market"] == "KOSPI" else "Q", "tx": text[c], "amt": int(round(amt[c])), "liq": 1,
                     "vcp": round(float(r.vcp), 1), "pr": round(float(r.prob), 3), "rr": p["rr"], "lim": int(move[c] >= 0.295), "ds": None, "st": p["stop"], "tg": p["target"]})
    return top["score"], kr.choose(rows, {"score": 0})


def index_rule(ks, days):
    """비교용: 코스피 지수를 100일 평균 위에서만 들고 있기(±3%, 다음 날 마감에 움직임, 비용 0.1%)."""
    c = ks["Close"]
    ma = c.rolling(100).mean()
    w = pd.Series(np.nan, c.index)
    w[c > ma * 1.03], w[c < ma * 0.97] = 1.0, 0.0
    w = w.ffill().fillna(0).shift(2).fillna(0)
    return (1 + w * c.pct_change().fillna(0) - w.diff().abs().fillna(0) * 0.001).cumprod().reindex(days)


def simulate(days, P, A, info, text, ks, kq, first=FIRST, year=THIS_YEAR, clock=1500):
    memo, t0 = {}, time.time()

    def pick(gate):
        def f(d):
            if time.time() - t0 > clock:
                raise TimeoutError("계산이 너무 오래 걸림")
            if d not in memo:
                if len(memo) % 250 == 249:
                    print(f"   {len(memo) + 1}일째 계산 중 ({time.time() - t0:.0f}초)", flush=True)
                memo[d] = picks_of(d, days, P, A, info, text, ks, kq)
            score, p = memo[d]
            return [] if gate and score > 60 else json.loads(json.dumps(p))
        return f

    def run(start, gate):
        before = [d for d in days if d < start]
        st = kr.run_account(kr.new_account(), before, [], P, A, ks, pick(gate))   # 시작 전날 저녁에 고르고 첫날부터 산다
        return kr.run_account(st, days, [], P, A, ks, pick(gate))
    long, free = run(first, True), run(first, False)
    now, nowfree = run(year + "-01-01", True), run(year + "-01-01", False)
    line = lambda st: pd.Series({c[0]: c[1] / kr.SEED for c in st["curve"]})
    frame = lambda a, b: pd.DataFrame({"acct": line(a), "free": line(b), "kospi": pd.Series({c[0]: c[2] / kr.SEED for c in a["curve"]})}).assign(
        idx=lambda d: (lambda x: x / x.iloc[0])(index_rule(ks, list(d.index))))
    L, N = frame(long, free), frame(now, nowfree)
    peak = N["kospi"].idxmax()

    def part(d, a, b, name):
        x = d.loc[a:b]
        base = d.loc[:a].iloc[-1]
        return {"name": name, "a": a, "b": b, **{k: float(x[k].iloc[-1] / base[k] - 1) for k in d}, "rest": float(np.mean([memo[q][0] > 60 for q in x.index if q in memo]))}
    seg = [part(N, N.index[0], peak, "오르던 때"), part(N, peak, N.index[-1], "내리던 때"), part(N, N.index[0], N.index[-1], "올해 전체")]
    years = []
    for y in sorted({d[:4] for d in L.index[1:]}):
        q = [d for d in L.index if d[:4] == y]
        b = [d for d in L.index if d < y]
        years.append(part(L, b[-1] if b else q[0], q[-1], y))
    stat = lambda st: {"n": len(st["trades"]), "win": sum(t["pnl"] > 0 for t in st["trades"]), "why": pd.Series([t["why"] for t in st["trades"]], dtype=object).value_counts().to_dict()}
    mdd = {k: float((L[k] / L[k].cummax() - 1).min()) for k in L}
    return {"version": VERSION, "made": datetime.date.today().isoformat(), "stocks": int((P["Close"].iloc[-1] > 0).sum()), "seg": seg, "years": years, "mdd": mdd,
            "total": {k: float(L[k].iloc[-1] - 1) for k in L}, "trades": {"year": stat(now), "all": stat(long)},
            "curve": [[d, *[round(float(v), 4) for v in r]] for d, r in zip(N.index, N.to_numpy())], "long": [[d, *[round(float(v), 4) for v in r]] for d, r in zip(L.index[::5], L.to_numpy()[::5])]}


def saved():
    try:
        d = json.loads(OUT.read_text(encoding="utf-8"))
        return d if d.get("version") == VERSION else None
    except (OSError, ValueError):
        return None


def main(root):
    old = saved()
    if old:
        return old
    print("   지난 몇 년 시험 (처음 한 번만, 5~10분)", flush=True)
    _, _, info, _, _, _ = kr.load(root)
    info = info[info.Market.isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])]
    text = kr.describe(root, info)
    idx = lambda n: pd.concat([pd.read_csv(f, encoding="utf-8-sig") for f in sorted((root / "index" / n).glob("*.csv"))[-8:]]).drop_duplicates("Date", keep="last").set_index("Date").sort_index()[["Close", "Volume"]].astype(float)
    ks, kq = idx("year_ks11"), idx("year_kq11")
    raw = download({c: c + (".KS" if m == "KOSPI" else ".KQ") for c, m in info.Market.items()})
    days = [d for d in ks.index if LOAD_FROM <= d <= raw["Close"].index[-1] and kr.closed(d)]
    have = int(raw["Close"].loc[:days[-1]].iloc[-5:].notna().any().sum())
    print(f"   야후 시세 {have:,}/{len(info):,}종목")
    if have < 0.8 * len(info):
        raise RuntimeError("시세를 받은 종목이 너무 적음")
    P, A = shape(raw, days)
    keep = [c for c in info.index if c in P["Close"]]
    info = info.loc[keep]
    res = simulate(days, P, A, info, text, ks, kq)
    kr.DATA.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
    return res
