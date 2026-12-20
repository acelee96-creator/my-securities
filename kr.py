#!/usr/bin/env python3
"""노드 연구실 — 국내 전 종목을 노드로 걸러 보는 화면 (가상·조회 전용, 주문 기능 없음)

  python3 kr.py      KRX 시세 받기 → 노드 값 계산 → site/node.html 만들기

참고한 공개 저장소의 생각을 한국 시장 규칙으로 새로 짠 것입니다(코드는 가져오지 않음).
  TradingAgents(토론·승인) / Kronos(확률 예측 자리) / Vibe-Trading(미래 정보 막기)
  claude-trading-skills(시장 폭·바닥 확인·천장 위험·VCP) / day-trader-skill(되풀이 재생·계획표)

열쇠가 있을 때만 켜지는 노드(GitHub Secrets 에 넣습니다. 이 파일에 절대 적지 마세요)
  DART_KEY                     공시      (opendart.fss.or.kr, 무료)
  KIS_KEY, KIS_SECRET          수급      (한국투자증권 Open API 의 "모의투자" 열쇠만)
"""
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

HERE = pathlib.Path(__file__).resolve().parent
DATA, SITE = HERE / "data", HERE / "site"
REPO = "https://github.com/FinanceData/fdr_krx_data_cache.git"
COST = 0.0024          # 사고팔 때 드는 비용 합계(거래세 0.20% + 수수료 어림값)
NEED = 120             # 종목 신호에 필요한 최소 거래일 수
PATHS = 1000           # 5일 재생 횟수
HOLD = 5               # 성적을 재는 기간(거래일)


# ---------------------------------------------------------------- 자료
def get_cache():
    """KRX 일별 시세 저장소를 필요한 폴더만 내려받는다."""
    local = os.environ.get("KRX_DIR")
    if local:
        return pathlib.Path(local) / "data"
    d = HERE / ".krx"
    if not d.exists():
        subprocess.run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout", REPO, str(d)], check=True)
        subprocess.run(["git", "-C", str(d), "sparse-checkout", "set", "--no-cone", "/data/listing/krx/", "/data/listing/desc/",
                        "/data/index/year_ks11/", "/data/index/year_kq11/"], check=True)
        subprocess.run(["git", "-C", str(d), "checkout", "-q"], check=True)
    return d / "data"


def read_index(root, name):
    fs = sorted((root / "index" / name).glob("*.csv"))[-2:]
    d = pd.concat([pd.read_csv(f, encoding="utf-8-sig") for f in fs]).drop_duplicates("Date", keep="last").set_index("Date").sort_index()
    return d[["Close", "Volume"]].astype(float)


def closed(day, now=None):
    """오늘 장이 아직 안 끝났으면(저녁 6시 10분 전) 오늘의 미완성 시세를 쓰지 않는다."""
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
    return day < now.date().isoformat() or (day == now.date().isoformat() and (now.hour, now.minute) >= (18, 10))


def load(root):
    ks, kq = read_index(root, "year_ks11"), read_index(root, "year_kq11")
    files = [f for f in sorted((root / "listing" / "krx").glob("*.csv")) if closed(f.stem)]
    first, last = files[0].stem, files[-1].stem
    days = [x for x in ks.index if first <= x <= last]
    cols = {k: {} for k in ("Close", "Changes", "Open", "High", "Low", "Volume", "Amount")}
    info, bad = None, []
    for day in days:
        f = root / "listing" / "krx" / f"{day}.csv"
        d = pd.read_csv(f, encoding="utf-8-sig", dtype={"Code": str}, thousands=",") if f.exists() else None
        if d is not None:
            for c in cols:
                d[c] = pd.to_numeric(d[c], errors="coerce") if c in d else np.nan
        if d is None or d["Close"].notna().sum() < 0.8 * len(d):
            bad.append(day)
            continue
        d = d.drop_duplicates("Code").set_index("Code")
        for c in cols:
            cols[c][day] = d[c]
        info = d[["Name", "Market", "Marcap", "Dept"]]
        shown = day
    days = [x for x in days if x <= shown]
    P = {k: pd.DataFrame(v).reindex(columns=days).T for k, v in cols.items()}
    return days, P, info, ks, kq, bad


def adjust(days, P):
    """거래소가 매일 발표하는 '전일 대비'로 액면분할 등을 반영한 수정주가를 만든다.

    전일 대비 = 종가 − 기준가. 기준가가 어제 종가와 다르면 그만큼이 분할·증자 조정이다.
    """
    c = P["Close"].where(P["Close"] > 0)
    ref = (c - P["Changes"]).where(lambda x: x > 0)
    close = c.copy()
    for i in range(len(days) - 1):                     # 파일이 빠진 날은 다음 날 기준가로 채운다
        if c.iloc[i].notna().sum() == 0:
            close.iloc[i] = ref.iloc[i + 1]
            if i:                                      # 빠진 날에 ±30%를 넘게 달라졌다면 분할로 본다
                j = close.iloc[i] / close.iloc[i - 1]
                ref.iloc[i] = close.iloc[i].where((j > 1.31) | (j < 0.69))
    fac = (ref / close.shift(1)).where(lambda x: (x - 1).abs() > 0.004).fillna(1.0)
    cum = fac[::-1].cumprod()[::-1].shift(-1).fillna(1.0)    # 뒤에 일어난 조정을 앞 가격에 곱한다
    out = {"C": close * cum}
    for k, n in (("Open", "O"), ("High", "H"), ("Low", "L")):
        out[n] = (P[k].where(P[k] > 0)).fillna(close) * cum
    out["V"] = P["Volume"] / cum
    out["A"] = P["Amount"]
    return {k: v.astype(float) for k, v in out.items()}


# ---------------------------------------------------------------- 한국 시장 규칙
def tick(p):
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if p < lim:
            return t
    return 1000


def down(p):
    t = tick(p)
    return int(p // t * t)


def up(p):
    t = tick(p)
    return int(-(-p // t) * t)


def limits(close):
    """다음 거래일 상한가·하한가. 폭(30%)을 먼저 종가의 호가 단위로 자른 뒤 더하고 뺀다."""
    band = int(close * 3 // 10) // tick(close) * tick(close)
    return down(close + band), up(close - band)


def plan(close, atr):
    hi, lo = limits(close)
    stop = max(down(close - 1.5 * atr), lo)
    target = up(close + 2 * (close - stop))
    gain, loss = target - close - COST * close, close - stop + COST * close
    return {"hi": hi, "lo": lo, "stop": stop, "target": target, "even": up(close * (1 + COST)), "rr": round(gain / loss, 2) if loss > 0 else 0}


# ---------------------------------------------------------------- 종목 점수
def clip01(x):
    return np.clip(x, 0, 1)


def vcp(X, i):
    """고점 근접·꾸준한 상승·흔들림 감소·거래량 감소, 각각 25점. i 번째 날까지만 본다."""
    C, H, L, V = (X[k].iloc[: i + 1] for k in "CHLV")
    c = C.iloc[-1]
    hi, lo = H.iloc[-NEED:].max(), L.iloc[-NEED:].min()
    near = 25 * clip01((c / hi - 0.70) / 0.27)
    m50, m100 = C.iloc[-50:].mean(), C.iloc[-100:].mean()
    trend = 5 * ((c > m50).astype(int) + (m50 > m100) + (c > m100) + (m50 > C.iloc[-70:-20].mean()) + (c >= 1.25 * lo))
    rng = (H - L) / C
    calm = 25 * clip01((1 - rng.iloc[-10:].mean() / rng.iloc[-50:-10].mean()) / 0.6)
    dry = 25 * clip01((1 - V.iloc[-10:].mean() / V.iloc[-50:-10].mean()) / 0.6)
    s = pd.DataFrame({"near": near, "trend": trend, "calm": calm, "dry": dry})
    s["vcp"] = s.sum(axis=1, skipna=False)
    s.loc[C.iloc[-NEED:].notna().sum() < NEED - 5, "vcp"] = np.nan
    return s


def replay(X, i, rng):
    """최근 60일의 하루 움직임을 무작위로 다섯 번 뽑아 잇기를 되풀이 → 비용을 넘길 확률."""
    r = X["C"].iloc[i - 60: i + 1].pct_change(fill_method=None).iloc[1:].clip(-0.3, 0.3)
    ok = r.notna().sum() >= 55
    R = np.log1p(r.fillna(0).to_numpy()).astype(np.float32)
    end = np.zeros((PATHS, R.shape[1]), np.float32)
    for _ in range(5):
        end += R[rng.integers(0, 60, PATHS)]          # 같은 날을 함께 뽑아 종목끼리 같이 움직이는 성질을 남긴다
    p = pd.Series((np.expm1(end) > COST).mean(axis=0), index=X["C"].columns)
    return p.where(ok)


def atr(X, i, n=14):
    C, H, L = (X[k].iloc[i - n: i + 1] for k in "CHL")
    pc = C.shift(1)
    return np.maximum(H - L, np.maximum((H - pc).abs(), (L - pc).abs())).iloc[1:].mean()


def tradable(X, i, info):
    """거래정지·스팩·우선주·하루 거래대금 10억 미만을 뺀다."""
    a = X["A"].iloc[max(0, i - 19): i + 1].mean()
    v = X["V"].iloc[i].fillna(0)
    n = info["Name"].astype(str)
    return (a >= 1e9) & (v > 0) & ~n.str.contains("스팩") & (info.index.str[-1] == "0")


# ---------------------------------------------------------------- 시장 환경
def breadth(X, i, uni):
    C, H, L = (X[k][uni].iloc[: i + 1] for k in "CHL")
    c = C.iloc[-1]
    n = min(200, i + 1)

    def above(m):
        ma = C.iloc[-m:].mean().where(C.iloc[-m:].notna().sum() >= 0.9 * m)
        return float((c > ma)[ma.notna()].mean() * 100)
    back = C.iloc[-21].dropna()
    w = min(250, i + 1)
    nh = int((H.iloc[-1] >= H.iloc[-w:].max()).sum())
    nl = int((L.iloc[-1] <= L.iloc[-w:].min()).sum())
    a, b, u = above(50), above(n), float((c[back.index] > back).mean() * 100)
    s = (a + b + u + 100 * nh / max(1, nh + nl)) / 4
    name = "매우 강함" if s >= 80 else "강함" if s >= 60 else "보통" if s >= 40 else "약함" if s >= 20 else "매우 약함"
    return {"score": round(s, 1), "name": name, "ma50": round(a, 1), "ma200": round(b, 1), "n": n, "up20": round(u, 1), "nh": nh, "nl": nl, "w": w}


def bottom(ix, day):
    """고점보다 10% 넘게 빠진 뒤, 반등 4~12일째에 거래량이 늘며 1.5% 넘게 오르면 '바닥 확인'."""
    d = ix.loc[:day].iloc[-250:]
    c, v = d["Close"].to_numpy(), d["Volume"].to_numpy()
    peak = c[0]
    st = {"state": "조정 없음", "n": 0}
    low = None
    for k in range(1, len(c)):
        if low is None:
            peak = max(peak, c[k])
            if c[k] <= 0.9 * peak:
                low, start, ftd = c[k], None, None
            continue
        if c[k] < low:
            low, start, ftd = c[k], None, None
        elif start is None:
            start = k                                       # 저점 다음 날이 반등 1일째
        n = k - start + 1 if start is not None else 0
        if ftd is None and 4 <= n <= 12 and c[k] / c[k - 1] - 1 >= 0.015 and v[k] > v[k - 1]:
            ftd = d.index[k]
        if c[k] >= peak:
            low, peak = None, c[k]
    top = max(c)
    if low is not None:
        n = len(c) - start if start is not None else 0
        st = {"state": f"바닥 확인 ({ftd[5:]})" if ftd else (f"반등 시도 {n}일째" if 0 < n <= 12 else "바닥 확인 실패" if n else "저점 경신 중"), "n": n}
        st["bounce"] = round((c[-1] / low - 1) * 100, 1)
    st["drop"] = round((c[-1] / top - 1) * 100, 1)
    st["worst"] = round((min(c[int(np.argmax(c)):]) / top - 1) * 100, 1)
    st["ok"] = low is None or bool(ftd)
    return st


def distribution(ix, day):
    """최근 25거래일 중 거래량이 늘면서 0.2% 넘게 빠진 날(그 뒤 5% 오르면 지운다)."""
    d = ix.loc[:day].iloc[-26:]
    c, v = d["Close"].to_numpy(), d["Volume"].to_numpy()
    return sum(1 for k in range(1, len(c)) if c[k] / c[k - 1] - 1 <= -0.002 and v[k] > v[k - 1] and c[k:].max() < 1.05 * c[k])


def ceiling(X, i, uni, ks, kq, day):
    C = X["C"][uni].iloc[: i + 1]
    j = i - 20                                              # 20일 전에 잘나가던 상위 10%가 지금 버티는지 본다
    r = (C.iloc[j] / C.iloc[max(0, j - 60)] - 1).dropna()
    lead = r.nlargest(max(1, len(r) // 10)).index
    m50 = C.iloc[-50:].mean()
    broke = int((C.iloc[-1][lead] < m50[lead]).sum())
    dk, dq = distribution(ks, day), distribution(kq, day)
    below = [bool(x.loc[:day, "Close"].iloc[-1] < x.loc[:day, "Close"].iloc[-50:].mean()) for x in (ks, kq)]
    s = 40 * min(1, max(dk, dq) / 6) + 35 * min(1, broke / len(lead) / 0.6) + 12.5 * sum(below)
    name = "위기" if s > 80 else "위험" if s > 60 else "주의" if s > 40 else "관찰" if s > 20 else "정상"
    return {"score": round(s, 1), "name": name, "dk": dk, "dq": dq, "broke": broke, "lead": len(lead), "below": below}


# ---------------------------------------------------------------- 열쇠가 필요한 자료
def http(url, data=None, headers=None):
    req = urllib.request.Request(url, data=json.dumps(data).encode() if data else None, headers={"User-Agent": "my-securities", **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


BAD = ("유상증자결정", "전환사채권발행결정", "신주인수권부사채권발행결정", "감자결정", "횡령", "배임", "불성실공시", "상장폐지", "관리종목", "거래정지",
       "소송등의제기", "회생절차", "영업정지", "감사의견", "최대주주변경을수반하는주식담보")
GOOD = ("단일판매ㆍ공급계약체결", "단일판매·공급계약체결", "자기주식취득결정", "자기주식소각", "주식소각결정", "무상증자결정", "현금ㆍ현물배당결정", "현금·현물배당결정")


def disclosure_kind(title):
    t = title.replace(" ", "")
    if "해지" in t and "공급계약" in t:
        return -1
    if any(k in t for k in BAD):
        return -1
    return 1 if any(k in t for k in GOOD) else 0


def disclosures(day, key):
    end = datetime.date.fromisoformat(day)
    out = {}
    for cls in "YK":
        page, total = 1, 1
        while page <= total:
            q = urllib.parse.urlencode({"crtfc_key": key, "bgn_de": (end - datetime.timedelta(days=10)).strftime("%Y%m%d"),
                                        "end_de": end.strftime("%Y%m%d"), "corp_cls": cls, "page_no": page, "page_count": 100})
            d = http("https://opendart.fss.or.kr/api/list.json?" + q)
            if d.get("status") == "013":
                break
            if d.get("status") != "000":
                raise RuntimeError(f"DART 응답 {d.get('status')}")
            total = int(d["total_page"])
            for x in d["list"]:
                k = disclosure_kind(x["report_nm"])
                if k and x.get("stock_code"):
                    out.setdefault(x["stock_code"], []).append([k, x["report_nm"].strip()[:40]])
            page += 1
    return out


def streak(rows, field, day):
    n = 0
    for x in sorted(rows, key=lambda x: x["stck_bsop_date"], reverse=True):
        if x["stck_bsop_date"] > day.replace("-", "") or not str(x.get(field, "")).strip():
            continue
        if int(x[field]) <= 0:
            break
        n += 1
    return n


def flows(codes, day, key, secret):
    """외국인·기관이 며칠 연속 순매수했는지. 조회만 한다(주문 주소는 이 파일에 없다)."""
    base = "https://openapivts.koreainvestment.com:29443"      # 모의투자 주소. 실제 계좌 열쇠는 쓰지 않는다
    tok = http(base + "/oauth2/tokenP", {"grant_type": "client_credentials", "appkey": key, "appsecret": secret},
               {"content-type": "application/json"})["access_token"]
    head = {"authorization": f"Bearer {tok}", "appkey": key, "appsecret": secret, "tr_id": "FHKST01010900", "custtype": "P"}
    out, fail, t0 = {}, 0, time.time()
    for c in codes:
        if time.time() - t0 > 1200:                             # 20분 넘게 걸리면 이번에는 쓰지 않는다
            raise TimeoutError("수급 조회가 너무 오래 걸림")
        q = urllib.parse.urlencode({"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": c})
        try:
            rows = http(f"{base}/uapi/domestic-stock/v1/quotations/inquire-investor?{q}", headers=head).get("output") or []
            out[c] = [streak(rows, "frgn_ntby_qty", day), streak(rows, "orgn_ntby_qty", day)]
        except Exception:
            fail += 1
            if fail > 50 and not out:
                raise
        time.sleep(0.55)                                        # 모의투자는 1초에 두 번쯤만 물어볼 수 있다
    return out


# ---------------------------------------------------------------- 하루치 계산과 성적
def one_day(X, i, days, info, ks, kq, rng, full=True):
    uni = info.index
    s = vcp(X, i)
    s["prob"] = replay(X, i, rng)
    s["liq"] = tradable(X, i, info)
    if full:
        s["atr"] = atr(X, i)
    return s, breadth(X, i, uni), ceiling(X, i, uni, ks, kq, days[i])


RECIPES = {
    "차트(VCP) 상위 5": lambda s: s[s.liq & (s.vcp >= 60)].nlargest(5, "vcp"),
    "5일 확률 상위 5": lambda s: s[s.liq & (s.prob >= 0.55)].nlargest(5, "prob"),
    "전부 합친 조합 상위 5": lambda s: s[s.liq & (s.vcp >= 60) & (s.prob >= 0.55)].nlargest(5, "vcp"),
}


def scoreboard(X, days, info, ks, kq):
    """지난 날마다 그날까지 자료로 고르고, 다음 날 시가에 사서 5거래일째 종가에 판 결과."""
    rows = []
    for i in range(NEED, len(days) - HOLD):
        s, b, t = one_day(X, i, days, info, ks, kq, np.random.default_rng(7), full=False)
        buy = X["O"].iloc[i + 1].where(X["V"].iloc[i + 1] > 0)
        ret = X["C"].iloc[i + HOLD] / buy - 1 - COST
        row = {"day": days[i], "시장 평균": float(ret[s.liq].mean()), "top": t["score"], "br": b["score"]}
        for n, f in RECIPES.items():
            g = ret[f(s).index].dropna()
            row[n] = float(g.mean()) if len(g) else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


# ---------------------------------------------------------------- 국내 가상 계좌
SEED = 100_000_000
SLOTS = 5
BUY_FEE, SELL_FEE = 0.0002, 0.0022           # 합치면 COST 와 같다(수수료 + 팔 때 거래세)
BOOK = DATA / "kr_account.json"


def new_account():
    return {"cash": float(SEED), "pos": [], "orders": [], "trades": [], "curve": [], "last": None}


def choose(rows, top):
    """화면의 '전부 합치기'와 같은 순서로 고른다. rows 는 화면에 싣는 값 그대로."""
    if top["score"] > 60:
        return []
    r = [x for x in rows if x["liq"] and x["amt"] >= 10 and not any(d[0] < 0 for d in x["ds"] or []) and (x["vcp"] or 0) >= 60
         and (x["pr"] or 0) >= 0.55 and x["rr"] >= 1.5 and not x["lim"]]
    r = sorted(r, key=lambda x: -x["vcp"])[:SLOTS]
    tot = sum(x["vcp"] for x in r)
    return [{"cd": x["cd"], "nm": x["nm"], "mk": x["mk"], "ind": x["tx"].split(" / ")[0] or "업종 모름", "w": min(0.2, 0.8 * x["vcp"] / tot), "st": x["st"], "tg": x["tg"]} for x in r]


def worth(st):
    return st["cash"] + sum(p["qty"] * p["px"] for p in st["pos"])


def sell(st, p, price, day, why):
    got = p["qty"] * price * (1 - SELL_FEE)
    st["cash"] += got
    st["trades"].append({"nm": p["nm"], "in": p["day"], "out": day, "buy": round(p["buy"]), "sell": round(price), "pnl": round(got - p["cost"]), "why": why})


def settle(st, day, q):
    """하루 장을 치른다. q(종목) → 그날의 시가·고가·저가·종가·거래량과 조정 비율(분할 등)."""
    for p in st["pos"]:                                       # 액면분할·권리락이 있으면 수량과 기준 가격을 맞춘다
        f = q(p["cd"])["f"]
        if abs(f - 1) > 0.004:
            p["qty"] /= f
            for k in ("buy", "st", "tg", "px"):
                p[k] *= f
    equity = worth(st)
    for o in st["orders"]:                                    # 어제 정한 주문을 오늘 시가에 산다
        b = q(o["cd"])
        f = b["f"]
        stop, target = o["st"] * f, o["tg"] * f
        if not b["v"] or not b["o"] or b["o"] <= stop or b["o"] >= target or b["o"] >= 1.29 * b["ref"]:
            continue                                          # 거래정지, 손절가 아래나 목표가 위에서 시작, 상한가 출발이면 사지 않는다
        money = min(o["w"] * equity, st["cash"] - 0.2 * equity)
        qty = int(money / (b["o"] * (1 + BUY_FEE)))
        if qty < 1:
            continue
        cost = qty * b["o"] * (1 + BUY_FEE)
        st["cash"] -= cost
        st["pos"].append({"cd": o["cd"], "nm": o["nm"], "mk": o["mk"], "ind": o["ind"], "qty": qty, "buy": b["o"], "cost": cost, "px": b["o"], "st": stop, "tg": target, "day": day, "n": 0})
    st["orders"] = []
    keep = []
    for p in st["pos"]:
        b = q(p["cd"])
        p["n"] += 1
        if not b["v"] or not b["o"]:                          # 거래정지면 팔 수 없다
            keep.append(p)
            continue
        old = p["n"] > 1                                      # 산 날의 시가는 이미 지나간 값이다
        locked = b["h"] == b["l"] and b["c"] <= 0.71 * b["ref"]
        p["px"] = b["c"]
        if locked:                                            # 하한가에 묶이면 팔리지 않는다
            keep.append(p)
        elif old and b["o"] <= p["st"]:
            sell(st, p, b["o"], day, "손절")
        elif old and b["o"] >= p["tg"]:
            sell(st, p, b["o"], day, "목표")
        elif b["l"] <= p["st"]:                               # 같은 날 둘 다 닿았으면 나쁜 쪽(손절)으로 본다
            sell(st, p, p["st"], day, "손절")
        elif b["h"] >= p["tg"]:
            sell(st, p, p["tg"], day, "목표")
        elif p["n"] >= HOLD:
            sell(st, p, b["c"], day, "기간 만료")
        else:
            keep.append(p)
    st["pos"] = keep


def order(st, picks):
    """빈자리만큼 새 주문을 정한다. 코스닥 40%, 한 업종 40% 한도를 넘는 종목은 건너뛴다."""
    eq = worth(st)
    held = {p["cd"] for p in st["pos"]}
    kq = sum(p["qty"] * p["px"] for p in st["pos"] if p["mk"] == "Q") / eq
    ind = {}
    for p in st["pos"]:
        ind[p["ind"]] = ind.get(p["ind"], 0) + p["qty"] * p["px"] / eq
    out = []
    for x in picks:
        if x["cd"] in held or len(held) >= SLOTS:
            continue
        if (x["mk"] == "Q" and kq + x["w"] > 0.4) or ind.get(x["ind"], 0) + x["w"] > 0.4:
            continue
        out.append(x)
        held.add(x["cd"])
        kq += x["w"] if x["mk"] == "Q" else 0
        ind[x["ind"]] = ind.get(x["ind"], 0) + x["w"]
    st["orders"] = out


def run_account(st, days, bad, P, A, ks, picks_on):
    """마지막으로 기록한 날 다음부터 오늘까지 하루씩 이어서 장부를 쓴다. 지난 기록은 고치지 않는다."""
    ok = [d for d in days if d not in bad]
    cum = A["C"] / P["Close"].where(P["Close"] > 0)
    if st["last"] is None:                                    # 첫날은 고르기만 하고 다음 장부터 산다
        todo = ok[-1:]
    else:
        todo = [d for d in ok if d > st["last"]]
    for day in todo:
        if st["last"] is not None:
            prev = st["last"]

            def q(c):
                def at(k):
                    v = P[k].at[day, c] if c in P[k] else np.nan
                    return float(v) if v == v else 0.0
                a, b = (cum.at[x, c] if c in cum else np.nan for x in (prev, day))
                cl = at("Close")
                return {"o": at("Open"), "h": at("High"), "l": at("Low"), "c": cl, "v": at("Volume"), "ref": cl - at("Changes"), "f": float(a / b) if a == a and b == b else 1.0}
            settle(st, day, q)
        else:
            st["base"] = float(ks.loc[:day, "Close"].iloc[-1])
        st["last"] = day
        st["curve"].append([day, round(worth(st)), round(SEED * float(ks.loc[:day, "Close"].iloc[-1]) / st["base"])])
        order(st, picks_on(day))
    return st


def score_table(df):
    rows, base = [], df["시장 평균"]
    for n in ["시장 평균", *RECIPES]:
        g = df[n].dropna()
        g = g[base[g.index].notna()]
        if len(g):
            rows.append({"n": n + (" (거래 가능 종목 전체)" if n == "시장 평균" else ""), "k": len(g), "m": round(float(g.mean()), 5), "w": round(float((g > 0).mean()), 3),
                         "b": None if n == "시장 평균" else round(float((g > base[g.index]).mean()), 3), "gap": float((g - base[g.index]).mean()),
                         "se": float((g - base[g.index]).std() * (HOLD / len(g)) ** 0.5) if len(g) > 5 else 9.0})
    # 겹치는 5일 기간을 감안한 오차의 두 배를 넘겨야 '이겼다'고 부른다
    win = [r["n"] for r in rows[1:] if r["gap"] > 2 * r["se"]]
    text = f"시장 평균을 뚜렷하게 이긴 방법: {', '.join(win)}." if win else "아직 시장 평균을 뚜렷하게 이긴 방법이 없습니다. 이 화면만 보고 실제 돈을 넣으면 안 됩니다."
    note = (f"{df.day.iloc[0]}부터 {df.day.iloc[-1]}까지 날마다 그날까지의 자료로만 고르고, 다음 날 시작 가격에 사서 5거래일째 마감에 판 평균입니다. 비용 {COST * 100:.2f}%를 뺐습니다. "
            "기간이 몇 달뿐이라 우연의 영향이 큽니다. 수급·공시·시장 차단은 넣지 않은 성적입니다. 매일 하루씩 늘어납니다.")
    return {"rows": [{k: v for k, v in r.items() if k not in ("gap", "se")} for r in rows], "verdict": text, "note": note, "ok": bool(win)}


def describe(root, info):
    """업종과 주요 제품(거래소 신고 내용). 최근 파일이 부실하면 그 전 파일을 쓴다."""
    for f in sorted((root / "listing" / "desc").glob("*.csv"), reverse=True)[:15]:
        d = pd.read_csv(f, encoding="utf-8-sig", dtype=str).drop_duplicates("Code").set_index("Code")
        if d["Industry"].notna().sum() > 2000:
            d = d.reindex(info.index).fillna("")
            return (d["Industry"] + " / " + d["Products"]).str.slice(0, 70).str.strip(" /")
    return pd.Series("", index=info.index)


FIELDS = ["cd", "nm", "mk", "tx", "cl", "amt", "liq", "vcp", "p", "pr", "hi", "lo", "st", "tg", "ev", "rr", "lim", "fl", "ds", "sp"]


def one_screen(day, days, P, A, info, text, ks, kq, online, with_flow):
    """day 까지의 자료만으로 화면에 실을 종목 값을 만든다."""
    i = days.index(day)
    days = days[: i + 1]
    info = info[P["Close"].loc[day].reindex(info.index) > 0]
    X = {k: v[info.index].iloc[: i + 1] for k, v in A.items()}
    s, br, tp = one_day(X, i, days, info, ks, kq, np.random.default_rng(7))
    keys, fl, ds = {"flow": False, "disc": False}, {}, {}
    if online:
        if os.environ.get("DART_KEY"):
            try:
                ds = disclosures(day, os.environ["DART_KEY"])
                keys["disc"] = True
            except Exception as err:                    # 열쇠 값이 기록에 남지 않도록 종류만 적는다
                print("   공시를 받지 못함:", type(err).__name__)
        if with_flow and os.environ.get("KIS_KEY") and os.environ.get("KIS_SECRET"):
            try:
                fl = flows(list(s.index[s.liq]), day, os.environ["KIS_KEY"], os.environ["KIS_SECRET"])
                keys["flow"] = bool(len(fl) > 0.8 * s.liq.sum())
            except Exception as err:
                print("   수급을 받지 못함:", type(err).__name__)
    amt = (X["A"].iloc[-20:].mean() / 1e8).fillna(0)
    sp = X["C"].iloc[-120:].ffill().bfill().iloc[::-2].iloc[::-1]
    num = lambda v, d=1: None if pd.isna(v) else round(float(v), d)
    rows = []
    for c, r in s.iterrows():
        cl = int(P["Close"].at[day, c])
        a = sp[c].to_numpy()
        lo, hi = a.min(), a.max()
        p = plan(cl, r.atr) if r.atr == r.atr and r.atr > 0 else None
        rows.append([c, info.at[c, "Name"], "K" if info.at[c, "Market"] == "KOSPI" else "Q", text[c], cl, int(round(amt[c])), int(r.liq), num(r.vcp),
                     [num(r[k]) or 0 for k in ("near", "trend", "calm", "dry")], num(r.prob, 3), p and p["hi"], p and p["lo"], p and p["stop"], p and p["target"],
                     p and p["even"], p["rr"] if p else 0, int(abs(X["C"][c].iloc[-1] / X["C"][c].iloc[-2] - 1) >= 0.295), fl.get(c), ds.get(c),
                     [int(v) for v in ((a - lo) / (hi - lo or 1) * 99).round()]])
    return {"rows": rows, "br": br, "tp": tp, "keys": keys, "X": X, "info": info}


def make(root, upto=None, sample=""):
    days, P, info, ks, kq, bad = load(root)
    if upto:                                            # 지난 날짜로 돌려 볼 때 쓴다(그 뒤 자료는 버린다)
        n = days.index(upto) + 1
        days, P = days[:n], {k: v.iloc[:n] for k, v in P.items()}
    info = info[info.Market.isin(["KOSPI", "KOSDAQ", "KOSDAQ GLOBAL"])]
    A = adjust(days, P)
    text = describe(root, info)
    day = [d for d in days if d not in bad][-1]
    f = one_screen(day, days, P, A, info, text, ks, kq, upto is None, True)
    rows, br, tp, keys, X, info_live = (f[k] for k in ("rows", "br", "tp", "keys", "X", "info"))
    acct = None
    if not upto:
        try:
            st = json.loads(BOOK.read_text(encoding="utf-8")) if BOOK.exists() else new_account()

            def picks_on(d):
                g = f if d == day else one_screen(d, days, P, A, info, text, ks, kq, True, False)
                return choose([dict(zip(FIELDS, r)) for r in g["rows"]], g["tp"])
            acct = run_account(st, days, bad, P, A, ks, picks_on)
            DATA.mkdir(exist_ok=True)
            BOOK.write_text(json.dumps(acct, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
            print(f"   국내 가상 계좌: {worth(acct):,.0f}원, 보유 {len(acct['pos'])}종목, 다음 장 주문 {len(acct['orders'])}건")
        except Exception as err:                        # 계좌에 문제가 생겨도 화면은 나와야 한다. 장부 파일은 그대로 둔다
            acct = None
            print(f"   국내 가상 계좌 건너뜀: {type(err).__name__}: {str(err)[:200]}")
    print(f"   {day}: {len(rows)}종목, 시장 폭 {br['score']}, 천장 위험 {tp['score']}")
    return {"day": day, "sample": sample, "paths": PATHS, "keys": keys, "market": {"breadth": br, "top": tp, "ks": bottom(ks, day), "kq": bottom(kq, day)},
            "fields": FIELDS, "rows": rows, "acct": acct and {**acct, "now": round(worth(acct)), "seed": SEED}, "score": score_table(scoreboard(X, days, info_live, ks, kq))}


def write(d):
    SITE.mkdir(exist_ok=True)
    text = json.dumps(d, ensure_ascii=False, separators=(",", ":"), default=float).replace("<", "\\u003c")
    (SITE / "node.html").write_text(PAGE.replace("/*DATA*/null", text), encoding="utf-8")


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    write(make(get_cache()))
    print("   site/node.html 완료")


PAGE = r"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><meta name="theme-color" content="#13213a"><title>노드 연구실</title>
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Do+Hyeon&family=IBM+Plex+Sans+KR:wght@400;500;600;700&display=swap"><style>
:root{color-scheme:light;--night:#13213a;--wall:#1d3154;--edge:#3d557f;--glow:#ffd166;--paper:#f3f5f8;--card:#fff;--ink:#14202f;--mut:#56637a;--line:#d8dee8;--up:#c9302c;--down:#1f5fc4;--pale:#b9c5da}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.6 "IBM Plex Sans KR","Malgun Gothic",system-ui,sans-serif;word-break:keep-all}button,input,select{font:inherit;color:inherit}button{cursor:pointer}small{font-size:13px;color:var(--mut)}p{margin:0 0 10px}.up{color:var(--up)}.down{color:var(--down)}:focus-visible{outline:3px solid #e39a00;outline-offset:2px}
header{background:var(--night);color:#fff;padding:18px 20px}.hd{display:flex;flex-wrap:wrap;gap:6px 20px;align-items:baseline}h1{font:400 34px/1.1 "Do Hyeon","Malgun Gothic",sans-serif;color:var(--glow);margin:0}.hd a{color:#fff}.hd span{color:var(--pale);font-size:14px}.hd a{margin-left:auto}
.pre{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}.pre button{background:var(--wall);color:#fff;border:1px solid var(--edge);padding:7px 13px;min-height:40px}.pre button[aria-pressed=true]{background:var(--glow);color:var(--ink);border-color:var(--glow);font-weight:600}
.work{display:grid;grid-template-columns:200px minmax(0,1fr) 380px;background:var(--wall)}
.lib{padding:14px;color:#fff;border-right:1px solid var(--edge)}.lib h2{font-size:15px;margin:0 0 8px}.lib div{display:grid;gap:6px}.lib button{text-align:left;background:#274069;color:#fff;border:1px solid var(--edge);padding:6px 10px;font-size:14px}.lib button:hover{border-color:var(--glow)}.lib small{color:var(--pale)}
.stage{position:relative;overflow:hidden;min-height:560px;background:radial-gradient(#31486f 1px,transparent 1.5px) 0 0/22px 22px}.stage svg{position:absolute;inset:0;width:100%;height:100%}.stage svg .e{fill:none;stroke:#8fa4c9;stroke-width:2.5}.stage svg .hit{fill:none;stroke:transparent;stroke-width:18;cursor:pointer;pointer-events:stroke}.stage svg .hit:hover+.e{stroke:#ff8b80}.stage svg .draft{fill:none;stroke:var(--glow);stroke-width:2.5;stroke-dasharray:6 5}
.bar{position:absolute;right:12px;top:12px;display:flex;gap:8px;z-index:5}.bar button{border:1px solid var(--edge);background:var(--night);color:#fff;padding:8px 14px;min-height:42px}.bar .run{background:var(--glow);color:var(--ink);border-color:var(--glow);font-weight:700;padding:8px 22px}
.n{position:absolute;width:168px;background:var(--card);border:2px solid transparent;padding:8px 12px 9px;touch-action:none;cursor:grab;user-select:none;-webkit-user-select:none}.n.sel{border-color:var(--glow)}.n b{display:block;font-size:15px;line-height:1.35}.n strong{font-size:22px;line-height:1.25;font-variant-numeric:tabular-nums;display:block}.n small{display:block;line-height:1.35}.n.off{background:#dde3ec}.n.stop{background:#ffe3e0}.n.go{background:#fff3cf}.n .k{position:absolute;right:-13px;bottom:-13px;width:28px;height:28px;border-radius:50%;border:3px solid var(--wall);background:var(--glow);cursor:crosshair;padding:0;touch-action:none}
.side{background:var(--card);padding:18px;max-height:820px;overflow:auto}.side h2{font-size:20px;margin:0 0 4px}.set{background:var(--paper);padding:12px;margin:12px 0;display:grid;gap:10px}.set label{display:flex;justify-content:space-between;gap:12px;align-items:center;font-size:14px}.set input,.set select{border:1px solid #aab4c4;background:#fff;padding:5px 8px;min-height:36px;max-width:170px}.set input[type=number]{width:86px;text-align:right}.acts{display:flex;gap:8px;margin-top:12px}.acts button{background:#fff;border:1px solid #aab4c4;padding:6px 12px}
table{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}td,th{padding:7px 4px;border-bottom:1px solid var(--line);text-align:right;vertical-align:top}td:first-child,th:first-child{text-align:left}th{font-weight:500;color:var(--mut)}td button{border:0;background:none;padding:0;text-align:left;font-weight:600;text-decoration:underline;text-decoration-color:#aab4c4;text-underline-offset:3px}.ck{padding:0;margin:8px 0;list-style:none}.ck li{padding:7px 0 7px 30px;position:relative;border-bottom:1px solid var(--line);font-size:14px}.ck li::before{position:absolute;left:4px;font-weight:700}.ck .y::before{content:"O";color:var(--down)}.ck .x::before{content:"X";color:var(--up)}.say{border-top:1px solid var(--line);padding:10px 0;font-size:14px}.say p{margin:2px 0}.say i{font-style:normal;font-weight:600}
.ch{width:100%;height:auto;display:block;margin:8px 0}.ch path{fill:none;stroke:#2a78d6;stroke-width:2;stroke-linejoin:round}
main{max-width:1120px;margin:auto;padding:36px 20px 56px}main h2{font-size:23px;margin:0 0 8px}main section+section{margin-top:40px}.s{overflow-x:auto;background:#fff;border:1px solid var(--line);margin:12px 0}.s table{min-width:560px;font-size:15px}.s td,.s th{padding:10px 14px}.cards{display:flex;flex-wrap:wrap;gap:10px 40px;margin:0 0 14px}.cards b{display:block;font-size:26px;line-height:1.3;font-variant-numeric:tabular-nums}.legend{display:flex;gap:18px;font-size:14px}.legend i{display:inline-block;width:18px;height:3px;vertical-align:middle;margin-right:6px}#acct h3{font-size:17px;margin:20px 0 0}.lead{font-size:18px;font-weight:600}
@media(max-width:1080px){.work{grid-template-columns:minmax(0,1fr)}.lib{border:0;border-bottom:1px solid var(--edge)}.lib div{display:flex;flex-wrap:wrap}.lib small{display:none}.side{max-height:none}}
@media(max-width:480px){.n{width:146px;padding:7px 9px}.n strong{font-size:19px}header{padding:16px 14px}.hd a{margin-left:0}.side,main{padding-left:14px;padding-right:14px}}
</style></head><body>
<header><div class="hd"><h1>노드 연구실</h1><span id="when"></span><a href="index.html">사옥으로 돌아가기</a></div><div class="pre" id="pre" role="group" aria-label="추천 조합"></div></header>
<div class="work"><aside class="lib"><h2>노드 꺼내기</h2><div id="lib"></div></aside>
<div class="stage" id="stage"><svg id="wires" aria-hidden="true"></svg><div class="bar"><button id="clear">비우기</button><button class="run" id="run">실행</button></div></div>
<aside class="side" id="side" aria-live="polite"></aside></div>
<main><section id="acct"></section><section id="past"></section><section><h2>이렇게 골랐다면 벌었을까</h2><p class="lead" id="verdict"></p><div class="s"><table id="score"></table></div><p><small id="scnote"></small></p></section>
<section><h2>쓰는 법</h2><p>위쪽 추천 조합을 누르면 노드가 이어지고, 실행을 누르면 왼쪽부터 종목이 줄어듭니다. 노드를 누르면 설정과 남은 종목이 나옵니다. 노드는 끌어서 옮기고, 노란 동그라미를 다른 노드까지 끌면 선이 이어집니다. 선을 누르면 끊어집니다.</p><p>혼자 쓰는 연습용 화면입니다. 주문은 나가지 않으며, 정해진 규칙의 계산 결과일 뿐 투자 추천이 아닙니다.</p></section></main>
<script>
const D=/*DATA*/null;
const $=q=>document.querySelector(q),H=(t,a={},...c)=>{const e=document.createElement(t);for(const k in a)k.startsWith("on")?e[k]=a[k]:k==="class"?e.className=a[k]:e.setAttribute(k,a[k]);e.append(...c.filter(x=>x!=null));return e};
const F=D.fields,S=D.rows.map(r=>Object.fromEntries(r.map((v,i)=>[F[i],v]))),M=D.market,won=v=>v.toLocaleString("ko-KR"),pc=v=>(v*100).toFixed(0)+"%";
const MODE={표시만:"표시만",차단:"나쁘면 차단"},gate=(bad,note)=>(r,o)=>o.mode==="차단"&&bad()?{rows:[],note:note()+" → 차단",stop:1}:{rows:r,note:note()};
const best=(r,k,n)=>[...r].sort((a,b)=>b[k]-a[k]).slice(0,n);
// 노드: 이름, 원본, 설명, 설정, 계산
const N={
load:{t:"종목 가져오기",src:"출발점",d:()=>`코스피 ${S.filter(x=>x.mk==="K").length}개와 코스닥 ${S.filter(x=>x.mk==="Q").length}개. 거래소가 발표한 ${D.day} 종가입니다.`,f:()=>({rows:S})},
liq:{t:"거래 가능 종목",src:"안전장치(추가)",d:()=>"거래정지, 스팩, 우선주와 하루 거래대금이 적은 종목을 뺍니다. 사고 싶을 때 못 사거나 팔고 싶을 때 못 파는 일을 막습니다.",o:{amt:{l:"하루 거래대금(억원) 이상",v:10}},f:(r,o)=>({rows:r.filter(x=>x.liq&&x.amt>=o.amt)})},
flow:{t:"수급 연속",src:"TradingAgents · day-trader-skill",key:"flow",need:"한국투자증권 모의투자 열쇠",d:()=>"외국인이나 기관이 며칠째 계속 사고 있는 종목만 남깁니다.",o:{who:{l:"누가",v:"한쪽이라도",c:["한쪽이라도","둘 다"]},n:{l:"연속 며칠 이상",v:4}},f:(r,o)=>({rows:r.filter(x=>x.fl&&(o.who==="둘 다"?Math.min(...x.fl):Math.max(...x.fl))>=o.n)})},
disc:{t:"공시 분류",src:"TradingAgents",key:"disc",need:"DART 열쇠(무료)",d:()=>"최근 열흘 공시 제목에서 유상증자, 횡령 같은 나쁜 소식이 있는 종목을 뺍니다.",f:r=>({rows:r.filter(x=>!(x.ds||[]).some(d=>d[0]<0))})},
theme:{t:"업종 찾기",src:"Vibe-Trading",d:()=>"회사가 거래소에 신고한 업종과 주요 제품에서 낱말을 찾습니다.",o:{q:{l:"찾을 낱말",v:"반도체",s:1}},f:(r,o)=>({rows:o.q.trim()?r.filter(x=>(x.nm+x.tx).includes(o.q.trim())):r,note:o.q.trim()||"낱말 없음"})},
vcp:{t:"차트로 거르기 VCP",src:"claude-trading-skills",d:()=>"고점에 가까운지, 꾸준히 올랐는지, 흔들림이 줄었는지, 거래량이 말랐는지를 25점씩 매깁니다.",o:{min:{l:"몇 점 이상",v:60}},f:(r,o)=>({rows:best(r.filter(x=>x.vcp>=o.min),"vcp",9999)})},
breadth:{t:"시장 폭",src:"claude-trading-skills",d:()=>`50일 평균 위 종목 ${M.breadth.ma50}%, ${M.breadth.n}일 평균 위 ${M.breadth.ma200}%, 20일 동안 오른 종목 ${M.breadth.up20}%, ${M.breadth.w}일 신고가 ${M.breadth.nh}개와 신저가 ${M.breadth.nl}개. 네 가지를 평균 낸 점수이고 100이 가장 좋습니다.`,o:{mode:{l:"동작",v:"표시만",c:["표시만","차단"]}},f:gate(()=>M.breadth.score<20,()=>`${M.breadth.score}점 ${M.breadth.name}`)},
ftd:{t:"바닥 확인 FTD",src:"claude-trading-skills",d:()=>`10% 넘게 빠진 시장이 반등 4~12일째에 거래량을 늘리며 1.5% 넘게 오르면 바닥 확인으로 봅니다. 코스피는 ${M.ks.state}(고점 대비 ${M.ks.drop}%), 코스닥은 ${M.kq.state}(고점 대비 ${M.kq.drop}%)입니다.`,o:{mode:{l:"동작",v:"표시만",c:["표시만","차단"]}},f:gate(()=>!M.ks.ok,()=>"코스피 "+M.ks.state)},
top:{t:"천장 위험",src:"claude-trading-skills",d:()=>`큰손이 판 날로 보는 분배일이 최근 25일 중 코스피 ${M.top.dk}일, 코스닥 ${M.top.dq}일. 앞서가던 ${M.top.lead}종목 중 ${M.top.broke}개가 50일 평균 아래입니다. 100이 가장 위험합니다.`,o:{mode:{l:"동작",v:"차단",c:["표시만","차단"]}},f:gate(()=>M.top.score>60,()=>`${M.top.score}점 ${M.top.name}`)},
prob:{t:"5일 확률 재생",src:"Kronos 자리 · day-trader-skill",d:()=>`종목마다 최근 60일의 움직임을 무작위로 이어 ${won(D.paths)}번 재생하고, 5일 뒤 비용을 빼고도 오른 비율을 셉니다. Kronos 모델이 아니라 과거 움직임의 재생입니다.`,o:{min:{l:"확률(%) 이상",v:55}},f:(r,o)=>({rows:r.filter(x=>x.pr*100>=o.min)})},
plan:{t:"KRX 계획표",src:"day-trader-skill",d:()=>"호가 단위와 상·하한가, 거래세까지 넣어 손절가와 목표가를 계산합니다. 손절은 하루 평균 변동폭의 1.5배 아래, 목표는 그 두 배 위입니다.",o:{rr:{l:"순손익비 이상",v:1.5}},f:(r,o)=>({rows:r.filter(x=>x.rr>=o.rr&&!x.lim)})},
weight:{t:"리스크 비중",src:"TradingAgents",d:()=>"점수가 높은 몇 종목에 80%만 나눠 담고 20%는 현금으로 둡니다. 한 종목은 20%를 넘지 못합니다.",o:{n:{l:"몇 종목",v:5},by:{l:"고르는 기준",v:"차트 점수",c:["차트 점수","5일 확률"]},how:{l:"나누는 법",v:"점수 비례",c:["점수 비례","똑같이"]}},f:(r,o)=>{const K=o.by==="5일 확률"?"pr":"vcp",p=best(r.filter(x=>x[K]>0),K,Math.max(1,o.n)),s=p.reduce((a,x)=>a+x[K],0);return{rows:p.map(x=>({...x,w:Math.min(.2,.8*(o.how==="똑같이"?1/p.length:x[K]/s))}))}}},
debate:{t:"강세·약세 토론",src:"TradingAgents",d:()=>"같은 숫자를 놓고 사야 할 이유와 조심할 이유를 나란히 씁니다. AI가 쓴 글이 아니라 숫자로 만든 문장이라 비용이 없습니다.",f:r=>({rows:r})},
trader:{t:"트레이더 결정",src:"TradingAgents",d:()=>"확신도는 비중 절반, 차트 점수 절반입니다. 0.66을 넘으면 '상'입니다.",f:r=>({rows:r.map(x=>{const c=.5*Math.min(1,(x.w||0)/.2)+.5*(x.vcp||0)/100;return{...x,cf:c,gr:c>=.66?"상":c>=.5?"중":"하"}})})},
approve:{t:"리스크 승인",src:"TradingAgents · day-trader-skill",d:()=>"하나라도 걸리면 승인하지 않습니다. 걸린 항목이 무엇인지 보여 줍니다.",f:r=>{const k=checks(r),b=k.filter(x=>!x[0]).length;return{rows:b?[]:r,seen:r,ck:k,note:b?`승인 안 됨 (${b}개 걸림)`:"승인",stop:b}}},
order:{t:"주문",src:"잠가 둠",lock:1,d:()=>"아직 연결하지 않았습니다. 모의 투자로 충분히 확인한 뒤, 사람이 '예'를 눌러야만 나가게 만들 자리입니다.",f:r=>({rows:r,note:"잠겨 있음"})},
chart:{t:"차트 보기",src:"Vibe-Trading",d:()=>"남은 종목을 그림으로 봅니다. 최근 120거래일입니다.",f:r=>({rows:r})}};
function checks(r){const w=r.reduce((a,x)=>a+(x.w||0),0),q=r.filter(x=>x.mk==="Q").reduce((a,x)=>a+(x.w||0),0),g={};r.forEach(x=>{const k=x.tx.split(" / ")[0]||"업종 모름";g[k]=(g[k]||0)+(x.w||0)});const m=Math.max(0,...Object.values(g));return[[r.length>0&&r.every(x=>x.w>0),r.length?"담을 종목과 비중이 정해짐":"담을 종목이 없음"],[q<=.4,`코스닥 비중 ${pc(q)} (한도 40%)`],[m<=.4,`가장 많이 담은 한 업종 ${pc(m)} (한도 40%)`],[1-w>=.199,`현금 ${pc(1-w)} (최소 20%)`],[M.top.score<=60,`시장 천장 위험 ${M.top.score}점 (한도 60점)`],[D.score.ok,D.score.ok?"과거 시험에서 시장 평균을 뚜렷하게 이긴 방법이 있음":"과거 시험에서 시장 평균을 뚜렷하게 이긴 방법이 아직 없음"]]}
const P={"전부 합치기":["load","liq","flow","disc","top","vcp","prob","plan","weight","debate","trader","approve","order"],"1장 TradingAgents":["load","liq","flow","disc","vcp","weight","debate","trader","approve"],"2장 Kronos 자리":["load","liq","prob","plan","weight"],"3장 Vibe-Trading":["load","liq","theme","vcp","chart"],"4장 시장 먼저 보기":["load","liq","breadth","ftd","top","vcp"],"5장 day-trader":["load","liq","flow","plan","chart"]};
let G={n:[],e:[]},R={},sel=null,uid=0,pre=null,busy=0;const KEY="node-lab-2";
const mk=(k,x=0,y=0)=>({id:++uid,k,x,y,o:Object.fromEntries(Object.entries(N[k].o||{}).map(([a,b])=>[a,b.v]))});
const stage=$("#stage"),nw=()=>innerWidth<=480?146:168;
function arrange(){const W=stage.clientWidth,w=nw(),c=Math.max(1,Math.floor((W-20)/(w+34))),gap=(W-c*w)/(c+1);order().forEach((n,i)=>{const r=Math.floor(i/c),j=r%2?c-1-i%c:i%c;n.x=gap+j*(w+gap);n.y=74+r*128});fit()}
function fit(){stage.style.height=Math.max(560,...G.n.map(n=>n.y+140))+"px"}
function order(){const out=[],d={};G.n.forEach(n=>d[n.id]=G.e.filter(e=>e[1]===n.id).length);const q=G.n.filter(n=>!d[n.id]);while(q.length){const n=q.shift();out.push(n);G.e.filter(e=>e[0]===n.id).forEach(e=>{if(!--d[e[1]])q.push(G.n.find(m=>m.id===e[1]))})}return out}
function preset(name){pre=name;G={n:P[name].map(k=>mk(k)),e:[]};if(name.startsWith("5장")){const f=G.n.find(n=>n.k==="flow");f.o.who="둘 다";f.o.n=3}if(name.startsWith("2장"))G.n.at(-1).o.by="5일 확률";G.n.slice(1).forEach((n,i)=>G.e.push([G.n[i].id,n.id]));R={};sel=G.n[0].id;arrange();run()}
function calc(n){const K=N[n.k],ins=G.e.filter(e=>e[1]===n.id).map(e=>R[e[0]]).filter(Boolean);if(n.k!=="load"&&!ins.length)return{rows:[],note:"이어진 노드가 없음",off:1,in:0};let r=ins.length?ins[0].rows:[];ins.slice(1).forEach(b=>{const m=new Map(b.rows.map(x=>[x.cd,x]));r=r.filter(x=>m.has(x.cd)).map(x=>({...m.get(x.cd),...x}))});if(K.key&&!D.keys[K.key])return{rows:r,note:"열쇠가 없어 그냥 통과",off:1,in:r.length};return{...K.f(r,n.o),in:r.length}}
async function run(anim=true){const me=++busy;R={};draw();const q=order();for(const n of q){if(me!==busy)return;R[n.id]=calc(n);if(anim&&!matchMedia("(prefers-reduced-motion:reduce)").matches){const el=document.getElementById("n"+n.id);draw();document.getElementById("n"+n.id)?.classList.add("go");await new Promise(s=>setTimeout(s,90))}}if(me!==busy)return;sel=[...q].reverse().find(n=>!N[n.k].lock)?.id??sel;draw();panel();save()}
function save(){try{localStorage.setItem(KEY,JSON.stringify({G,uid,pre}))}catch{}}
function draw(){stage.querySelectorAll(".n").forEach(x=>x.remove());for(const n of G.n){const K=N[n.k],r=R[n.id],el=H("div",{class:"n"+(sel===n.id?" sel":"")+(r?.stop?" stop":r?.off||K.lock?" off":""),id:"n"+n.id,tabindex:0,role:"button","aria-label":K.t},H("b",{},K.t),H("strong",{},r?won(r.rows.length)+"종목":"대기"),H("small",{},r?.note||(r&&r.in>r.rows.length?`${won(r.in-r.rows.length)}종목 빠짐`:K.src)),H("span",{class:"k",title:"끌어서 잇기"}));el.style.left=n.x+"px";el.style.top=n.y+"px";el.onkeydown=e=>{if(e.key==="Enter"||e.key===" "){e.preventDefault();pick(n.id)}if(e.key==="Delete")drop(n.id)};el.onpointerdown=e=>grab(e,n,el);stage.append(el)}wires();document.querySelectorAll("#pre button").forEach(b=>b.setAttribute("aria-pressed",b.textContent===pre))}
const box=n=>{const e=document.getElementById("n"+n.id);return{x:n.x,y:n.y,w:e?.offsetWidth||nw(),h:e?.offsetHeight||86}};
function line(a,b){const p=box(a),q=box(b),dx=(q.x+q.w/2)-(p.x+p.w/2),dy=(q.y+q.h/2)-(p.y+p.h/2);if(Math.abs(dx)>p.w*.8){const s=Math.sign(dx),x1=s>0?p.x+p.w:p.x,x2=s>0?q.x:q.x+q.w,y1=p.y+p.h/2,y2=q.y+q.h/2,m=Math.max(14,Math.abs(x2-x1)/2)*s;return`M${x1} ${y1}C${x1+m} ${y1} ${x2-m} ${y2} ${x2} ${y2}`}const s=Math.sign(dy)||1,y1=s>0?p.y+p.h:p.y,y2=s>0?q.y:q.y+q.h,x1=p.x+p.w/2,x2=q.x+q.w/2,m=Math.max(12,Math.abs(y2-y1)/2)*s;return`M${x1} ${y1}C${x1} ${y1+m} ${x2} ${y2-m} ${x2} ${y2}`}
function wires(draft){const s=$("#wires"),ns="http://www.w3.org/2000/svg";s.innerHTML='<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 0L10 5L0 10z" fill="#8fa4c9"/></marker></defs>';const add=(d,c)=>{const p=document.createElementNS(ns,"path");p.setAttribute("d",d);p.setAttribute("class",c);if(c==="e")p.setAttribute("marker-end","url(#a)");s.append(p);return p};G.e.forEach(e=>{const a=G.n.find(n=>n.id===e[0]),b=G.n.find(n=>n.id===e[1]),d=line(a,b);add(d,"hit").onclick=()=>{G.e=G.e.filter(x=>x!==e);pre=null;run(false)};add(d,"e")});if(draft)add(draft,"draft")}
const reach=(a,b)=>a===b||G.e.some(e=>e[0]===a&&reach(e[1],b));
function grab(e,n,el){if(e.button>0)return;const wire=e.target.classList.contains("k"),s=stage.getBoundingClientRect(),sx=e.clientX,sy=e.clientY,ox=n.x,oy=n.y;let moved=0;e.preventDefault();el.focus({preventScroll:true});el.setPointerCapture(e.pointerId);
el.onpointermove=v=>{const dx=v.clientX-sx,dy=v.clientY-sy;if(Math.abs(dx)+Math.abs(dy)>5)moved=1;if(!moved)return;if(wire){const b=box(n);return wires(`M${b.x+b.w} ${b.y+b.h}L${v.clientX-s.left} ${v.clientY-s.top}`)}n.x=Math.max(0,Math.min(stage.clientWidth-el.offsetWidth,ox+dx));n.y=Math.max(60,oy+dy);el.style.left=n.x+"px";el.style.top=n.y+"px";wires()};
el.onpointerup=el.onpointercancel=v=>{el.onpointermove=el.onpointerup=el.onpointercancel=null;if(wire&&moved){const px=v.clientX-s.left,py=v.clientY-s.top,t=G.n.find(m=>{const b=box(m);return m!==n&&px>=b.x-8&&px<=b.x+b.w+8&&py>=b.y-8&&py<=b.y+b.h+8});if(t&&t.k!=="load"&&!reach(t.id,n.id)&&!G.e.some(x=>x[0]===n.id&&x[1]===t.id)){G.e.push([n.id,t.id]);pre=null;return run(false)}return wires()}if(moved){fit();save()}else pick(n.id)}}
function pick(id){sel=id;stage.querySelectorAll(".n").forEach(x=>x.classList.toggle("sel",x.id==="n"+id));panel()}
function drop(id){const a=G.e.filter(e=>e[1]===id).map(e=>e[0]),b=G.e.filter(e=>e[0]===id).map(e=>e[1]);G.e=G.e.filter(e=>!e.includes(id));a.forEach(x=>b.forEach(y=>{if(!G.e.some(e=>e[0]===x&&e[1]===y))G.e.push([x,y])}));G.n=G.n.filter(n=>n.id!==id);sel=a[0]??G.n[0]?.id??null;pre=null;run(false)}
function add(k){const from=G.n.find(n=>n.id===sel)||G.n.at(-1),n=mk(k);if(from&&k!=="load"){G.e.filter(e=>e[0]===from.id).forEach(e=>e[0]=n.id);G.e.push([from.id,n.id])}G.n.push(n);pre=null;arrange();run(false).then(()=>{pick(n.id)})}
const spark=(x,h=70)=>{const v=x.sp,a=Math.min(...v),b=Math.max(...v)||1,s=document.createElement("div");s.innerHTML=`<svg class="ch" viewBox="0 0 320 ${h}" role="img" aria-label="최근 120거래일 가격"><path d="${v.map((y,i)=>(i?"L":"M")+(i*320/(v.length-1)).toFixed(1)+" "+(h-4-(h-8)*(y-a)/((b-a)||1)).toFixed(1)).join("")}"/></svg>`;return s.firstChild};
function talk(x){const g=[],b=[];x.p[0]>=20?g.push("최근 고점 가까이 있습니다"):b.push("고점에서 꽤 떨어져 있습니다");x.p[1]>=20?g.push("평균선들이 차례로 오르고 있습니다"):b.push("오름세가 고르지 않습니다");x.p[2]>=12?g.push("흔들림이 줄었습니다"):b.push("흔들림이 줄지 않았습니다");x.p[3]>=12?g.push("거래량이 말라 팔 사람이 줄었습니다"):b.push("거래량이 아직 많습니다");x.pr>=.55?g.push(`5일 재생에서 ${pc(x.pr)}가 올랐습니다`):b.push(`5일 재생에서 오른 비율이 ${pc(x.pr)}뿐입니다`);if(x.fl){const m=Math.max(...x.fl);m>=4?g.push(`큰손이 ${m}일 연속 샀습니다`):b.push("큰손의 연속 매수가 없습니다")}if(x.amt<50)b.push(`하루 거래대금이 ${won(x.amt)}억원으로 적습니다`);b.push(`손절가까지 ${((1-x.st/x.cl)*100).toFixed(1)}% 잃을 수 있습니다`);(x.ds||[]).forEach(d=>(d[0]>0?g:b).push("공시: "+d[1]));return[g,b]}
function one(x){const s=$("#side");s.replaceChildren(H("h2",{},x.nm),H("p",{},H("small",{},`${x.cd} · ${x.mk==="K"?"코스피":"코스닥"} · ${x.tx||"업종 정보 없음"}`)),spark(x,110));const t=H("table"),row=(a,b)=>t.append(H("tr",{},H("td",{},a),H("td",{},b)));row("종가",won(x.cl)+"원");if(x.vcp!=null)row("차트 점수 VCP",`${x.vcp}점 (고점 ${x.p[0]} · 추세 ${x.p[1]} · 흔들림 ${x.p[2]} · 거래량 ${x.p[3]})`);if(x.pr!=null)row("5일 확률 재생",pc(x.pr));if(x.st){row("다음 날 상한가 / 하한가",`${won(x.hi)} / ${won(x.lo)}원`);row("손절가",won(x.st)+"원");row("목표가",won(x.tg)+"원");row("본전 가격",won(x.ev)+"원")}row("하루 거래대금",won(x.amt)+"억원");s.append(t,H("div",{class:"acts"},H("button",{onclick:panel},"노드로 돌아가기")))}
function panel(){const s=$("#side"),n=G.n.find(x=>x.id===sel);s.scrollTop=0;if(!n)return s.replaceChildren(H("h2",{},"빈 화면"),H("p",{},"왼쪽에서 종목 가져오기를 눌러 시작하거나 위의 추천 조합을 고르세요."));const K=N[n.k],r=R[n.id];s.replaceChildren(H("h2",{},K.t),H("p",{},H("small",{},"출처: "+K.src)),H("p",{},K.d()));
if(K.key&&!D.keys[K.key])s.append(H("p",{class:"set"},`이 노드는 ${K.need}가 있어야 켜집니다. 지금은 종목을 거르지 않고 그대로 넘깁니다.`));
if(K.o){const b=H("div",{class:"set"});for(const[k,o]of Object.entries(K.o)){const f=o.c?H("select",{},...o.c.map(c=>{const p=H("option",{value:c},MODE[c]||c);p.selected=c===n.o[k];return p})):H("input",{type:o.s?"text":"number",value:n.o[k],step:"any"});f.onchange=()=>{n.o[k]=o.c||o.s?f.value:Number.isFinite(parseFloat(f.value))?parseFloat(f.value):o.v;const id=n.id;run(false).then(()=>pick(id))};b.append(H("label",{},o.l,f))}s.append(b)}
if(r?.ck)s.append(H("ul",{class:"ck"},...r.ck.map(c=>H("li",{class:c[0]?"y":"x"},c[1]))));
const L=r?r.seen||r.rows:[];if(r&&!L.length)s.append(H("p",{},H("b",{},"남은 종목이 없습니다. ")," 조건에 맞는 것이 없을 때는 사지 않는 것이 결과입니다."));
if(n.k==="debate")L.slice(0,10).filter(x=>x.vcp!=null&&x.st).forEach(x=>{const[g,b]=talk(x);s.append(H("div",{class:"say"},H("b",{},x.nm),H("p",{},H("i",{class:"up"},"강세 "),g.length?g.join(". ")+".":"내세울 근거가 없습니다."),H("p",{},H("i",{class:"down"},"약세 "),b.join(". ")+".")))});
else if(n.k==="chart")L.slice(0,12).forEach(x=>s.append(H("div",{class:"say"},H("b",{},x.nm),` ${won(x.cl)}원`,spark(x))));
else if(L.length){const C={prob:["5일 확률",x=>x.pr==null?"-":pc(x.pr)],plan:["손절 / 목표",x=>`${won(x.st)} / ${won(x.tg)}`],weight:["비중",x=>pc(x.w)],trader:["비중 · 확신도",x=>`${pc(x.w||0)} · ${x.cf.toFixed(2)} ${x.gr}`],approve:["비중",x=>pc(x.w||0)],flow:["외국인 / 기관",x=>x.fl?`${x.fl[0]}일 / ${x.fl[1]}일`:"-"],liq:["거래대금",x=>won(x.amt)+"억"]}[n.k]||["차트 점수",x=>x.vcp==null?"-":x.vcp];const t=H("table",{},H("tr",{},H("th",{},"종목"),H("th",{},"종가"),H("th",{},C[0])));L.slice(0,40).forEach(x=>t.append(H("tr",{},H("td",{},H("button",{onclick:()=>one(x)},x.nm)),H("td",{},won(x.cl)),H("td",{},C[1](x)))));s.append(t);if(L.length>40)s.append(H("p",{},H("small",{},`${won(L.length)}종목 중 앞의 40개만 보입니다.`)))}
s.append(H("div",{class:"acts"},H("button",{onclick:()=>drop(n.id)},"이 노드 빼기")))}
$("#when").textContent=`국내 장 마감 ${D.day} 기준 · 주문 없음`+(D.sample?` · ${D.sample}`:"");
Object.keys(P).forEach(k=>$("#pre").append(H("button",{onclick:()=>preset(k)},k)));
Object.entries(N).forEach(([k,v])=>$("#lib").append(H("button",{onclick:()=>add(k)},v.t)));
$("#run").onclick=()=>run();$("#clear").onclick=()=>{busy++;G={n:[],e:[]};R={};sel=null;pre=null;draw();panel();save()};
const Q=D.acct,AC=$("#acct");if(!Q)AC.remove();else{const g=Q.now/Q.seed-1,cv=Q.curve,kb=cv.at(-1)[2]/Q.seed-1,sg=v=>(v>0?"+":"")+(v*100).toFixed(2)+"%",cl=v=>v>0?"up":v<0?"down":"",card=(l,v,c="")=>H("div",{},H("small",{},l),H("b",{class:c},v)),tb=(h,r)=>H("div",{class:"s"},H("table",{},H("tr",{},...h.map(x=>H("th",{},x))),...r.map(x=>H("tr",{},...x.map(y=>y instanceof Node?y:H("td",{},y))))));
AC.append(H("h2",{},"국내 가상 1억 계좌"),H("div",{class:"cards"},card("지금 평가액",won(Q.now)+"원"),card("내 계좌",sg(g),cl(g)),card("같은 기간 코스피",sg(kb),cl(kb)),card("현금",won(Math.round(Q.cash))+"원")));
if(cv.length>1){const W=760,h=190,all=cv.flatMap(c=>[c[1],c[2]]),a=Math.min(...all),b=Math.max(...all),y=v=>(h-12-(h-24)*(v-a)/((b-a)||1)).toFixed(1),path=k=>cv.map((c,i)=>(i?"L":"M")+(i*W/(cv.length-1)).toFixed(1)+" "+y(c[k])).join(""),d=H("div");d.innerHTML=`<svg viewBox="0 0 ${W} ${h}" style="width:100%;height:auto;display:block" role="img" aria-label="내 계좌 ${sg(g)}, 코스피 ${sg(kb)}"><line x1="0" x2="${W}" y1="${y(Q.seed)}" y2="${y(Q.seed)}" stroke="#aab4c4" stroke-dasharray="4 4"/><path d="${path(2)}" fill="none" stroke="#8a94a6" stroke-width="2"/><path d="${path(1)}" fill="none" stroke="#2a78d6" stroke-width="2.5"/></svg><p class="legend"><span><i style="background:#2a78d6"></i>내 계좌</span><span><i style="background:#8a94a6"></i>코스피에 다 넣었다면</span><span>점선은 1억원</span></p>`;AC.append(d)}
if(Q.orders.length)AC.append(H("h3",{},"다음 장에서 가상으로 살 종목"),tb(["종목","비중","손절가","목표가"],Q.orders.map(o=>[o.nm,pc(o.w),won(Math.round(o.st))+"원",won(Math.round(o.tg))+"원"])));else AC.append(H("p",{},"다음 장에서 새로 살 종목이 없습니다."));
if(Q.pos.length)AC.append(H("h3",{},"지금 들고 있는 종목"),tb(["종목","산 날","산 가격","지금 가격","손익"],Q.pos.map(p=>{const r=p.qty*p.px/p.cost-1;return[p.nm,p.day.slice(5),won(Math.round(p.buy)),won(Math.round(p.px)),H("td",{class:cl(r)},sg(r))]})));
if(Q.trades.length){const w=Q.trades.filter(t=>t.pnl>0).length;AC.append(H("h3",{},`끝난 거래 ${Q.trades.length}번 중 ${w}번 이익`),tb(["종목","산 날","판 날","이유","손익"],Q.trades.slice(-15).reverse().map(t=>[t.nm,t.in.slice(5),t.out.slice(5),t.why,H("td",{class:cl(t.pnl)},(t.pnl>0?"+":"")+won(t.pnl)+"원")])))}
AC.append(H("p",{},H("small",{},"'전부 합치기' 기본 설정으로 고른 종목을 다음 날 시작 가격에 사고, 손절가나 목표가에 닿거나 5거래일째 마감이 되면 팝니다. 최대 5종목, 현금 20% 이상, 코스닥과 한 업종은 각각 40%까지입니다. '과거 성적' 항목은 빼고 연습합니다. 화면에서 설정을 바꿔도 이 계좌는 바뀌지 않습니다. 실제 주문이 아닙니다.")))}
const Z=D.test,PS=$("#past");if(!Z)PS.remove();else{const sg=v=>(v>0?"+":"")+(v*100).toFixed(1)+"%",cell=v=>H("td",{class:v>0?"up":v<0?"down":""},sg(v)),C=[["acct","#2a78d6","가상 계좌 규칙"],["free","#c2571a","쉬기 없이 계속 사기"],["idx","#1a7f5a","코스피 100일 평균"],["kospi","#8a94a6","코스피 보유"]],ord=["acct","free","kospi","idx"],tb=r=>H("div",{class:"s"},H("table",{},H("tr",{},...["기간",...C.map(c=>c[2]),"쉬라고 한 날"].map(x=>H("th",{},x))),...r.map(x=>H("tr",{},H("td",{},x.name),...C.map(c=>cell(x[c[0]])),H("td",{},pc(x.rest))))));
const W=760,h=230,v=Z.curve,all=v.flatMap(x=>x.slice(1)),a=Math.min(...all),b=Math.max(...all),y=q=>(h-12-(h-24)*(q-a)/(b-a)).toFixed(1),d=H("div");d.innerHTML=`<svg viewBox="0 0 ${W} ${h}" style="width:100%;height:auto;display:block" role="img" aria-label="올해 네 가지 방법의 흐름"><line x1="0" x2="${W}" y1="${y(1)}" y2="${y(1)}" stroke="#aab4c4" stroke-dasharray="4 4"/>${[...C].reverse().map(c=>`<path d="${v.map((x,i)=>(i?"L":"M")+(i*W/(v.length-1)).toFixed(1)+" "+y(x[1+ord.indexOf(c[0])])).join("")}" fill="none" stroke="${c[1]}" stroke-width="2.2"/>`).join("")}</svg><p class="legend" style="flex-wrap:wrap">${C.map(c=>`<span><i style="background:${c[1]}"></i>${c[2]}</span>`).join("")}<span>점선은 시작 금액</span></p>`;
PS.append(H("h2",{},"올해 1월부터 돌렸다면"),d,tb(Z.seg),H("p",{},`올해 끝난 거래 ${Z.trades.year.n}번 중 ${Z.trades.year.win}번 이익.`),H("h3",{},"다른 해에도 통했을까"),tb([...Z.years,{name:"전체 기간",...Z.total,rest:Z.years.reduce((s,x)=>s+x.rest,0)/Z.years.length}]),H("p",{},`전체 기간 최대 손실: ${C.map(c=>c[2]+" "+(Z.mdd[c[0]]*100).toFixed(0)+"%").join(", ")}.`),H("p",{},H("small",{},"야후 시세로 계산했습니다. 그때그때의 자료로만 골랐고 비용을 뺐습니다. 지금 상장돼 있는 종목만 들어 있어 망해서 사라진 회사가 빠졌으므로, 옛날로 갈수록 실제보다 좋게 나옵니다. 공시 거르기는 넣지 못했습니다. 오르던 때와 내리던 때는 올해 코스피 최고점을 기준으로 지나고 나서 나눈 것입니다.")))}
const B=D.score;$("#verdict").textContent=B.verdict;$("#score").append(H("tr",{},...["고르는 법","고른 날 수","5일 뒤 평균","돈을 번 날","시장 평균을 이긴 날"].map(x=>H("th",{},x))),...B.rows.map(r=>H("tr",{},H("td",{},r.n),H("td",{},r.k+"일"),H("td",{class:r.m>0?"up":"down"},(r.m*100).toFixed(2)+"%"),H("td",{},pc(r.w)),H("td",{},r.b==null?"기준":pc(r.b)))));$("#scnote").textContent=B.note;
try{const z=JSON.parse(localStorage.getItem(KEY));if(z?.G?.n?.length&&z.G.n.every(n=>N[n.k])){G=z.G;uid=z.uid;pre=z.pre;sel=G.n[0].id;arrange();run(false)}else preset("전부 합치기")}catch{preset("전부 합치기")}
let last=innerWidth;addEventListener("resize",()=>{if(innerWidth!==last){last=innerWidth;arrange();draw()}});
</script></body></html>
"""


if __name__ == "__main__":
    main()
