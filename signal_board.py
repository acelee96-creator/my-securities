#!/usr/bin/env python3
"""관심 종목 신호판 1.0  (주문 기능 없음 · 기록용)

  python3 signal_board.py      시세를 받아 board.html 을 만들고 오늘 신호를 signals_log.csv 에 기록

같은 폴더에 stock_lab.py 가 있어야 하고, 처음 한 번 'pip install yfinance' 가 필요합니다.

신호 규칙(모든 종목에 똑같이 적용, 종목마다 숫자를 맞추지 않음)
  매수: 종가가 200일 평균보다 3% 넘게 위로 올라온 날
  매도: 종가가 200일 평균보다 3% 넘게 아래로 내려간 날
  주문은 다음 거래일 시가에 낸 것으로 계산
"""
import csv
import datetime as dt
import html
import pathlib
import statistics
import sys

try:
    import stock_lab as lab
except ImportError:
    raise SystemExit("[중단] stock_lab.py 를 이 파일과 같은 폴더에 넣어 주세요.")

# ------------------------------ 설정 ------------------------------
STOCKS = {
    "MPWR": "모놀리식 파워", "SVCO": "실바코", "GCTS": "GCT 세미컨덕터", "AVGO": "브로드컴", "CBRS": "세레브라스",
    "CDNS": "케이던스", "ON": "온세미", "GLW": "코닝", "CRWV": "코어위브", "AMAT": "어플라이드", "MU": "마이크론",
    "CRDO": "크레도", "INTC": "인텔", "MRVL": "마벨",
}
DAYS = 200            # 평균선 기간
BAND = 0.03           # 평균선 위아래 여유(잦은 매매 방지)
COST = 0.0025         # 사고팔 때 한 번마다 드는 비용(수수료·환전·호가 차이) 0.25%
MIN_YEARS = 5         # 과거 시험 기간이 이보다 짧으면 판정하지 않음
OTHER_DAYS = (100, 150, 250, 300)   # 숫자를 바꿔도 통하는지 볼 때 쓰는 값
# ------------------------------------------------------------------
HERE = pathlib.Path(__file__).resolve().parent
LOG = HERE / "signals_log.csv"


class Band:
    key, name = "band", "평균선 신호"

    def __init__(self, days=DAYS, band=BAND):
        self.days, self.band = days, band

    def decide(self, i, closes, dates, acct):
        if i + 1 < self.days:
            return None
        gap = closes[i] / (sum(closes[i + 1 - self.days:i + 1]) / self.days) - 1
        if acct.units == 0 and gap > self.band:
            return ("buy", acct.cash)
        if acct.units > 0 and gap < -self.band:
            return ("sell", "평균선 아래")
        return None


# ------------------------------ 시세 ------------------------------
def drop_live_bar(bars, now=None):
    """미국 장이 아직 안 끝났으면 오늘의 미완성 시세를 뺀다."""
    if now is None:
        from zoneinfo import ZoneInfo
        now = dt.datetime.now(ZoneInfo("America/New_York"))
    if bars and bars[-1][0] == now.date().isoformat() and (now.hour, now.minute) < (16, 20):
        return bars[:-1]
    return bars


def fetch(tickers):
    try:
        import yfinance as yf
    except ImportError:
        raise SystemExit("[중단] 먼저 실행하세요:  pip install yfinance")
    out = {}
    for t in tickers:
        bars = []
        for _ in range(2):
            try:
                df = yf.Ticker(t).history(period="max", interval="1d", auto_adjust=False, actions=False)
                bars = [(d.strftime("%Y-%m-%d"), float(o) if o == o else 0.0, float(c))
                        for d, o, c in zip(df.index, df["Open"], df["Close"]) if c == c and c > 0]
            except Exception as e:
                print(f"   {t}: {type(e).__name__}")
            if bars:
                break
        out[t] = drop_live_bar(bars)
        print(f"   {t}: {len(out[t]):,}거래일" if out[t] else f"   {t}: 시세를 받지 못함")
    return out


# ------------------------------ 판정 ------------------------------
def analyse(bars):
    r = {"n": len(bars), "verdict": "자료 부족", "kind": "none", "state": "판단 불가", "why": f"{DAYS}일치 시세가 아직 없음"}
    if not bars:
        return dict(r, why="시세를 받지 못함")
    dates, closes = [b[0] for b in bars], [b[2] for b in bars]
    r.update(date=dates[-1], close=closes[-1], since=dates[0])
    if len(bars) < DAYS + 1:
        return r
    avg = sum(closes[-DAYS:]) / DAYS
    gap = closes[-1] / avg - 1
    start = dates[DAYS]
    sig = lab.simulate(bars, Band(), start=start, cost=COST)
    held, order = sig["units"] > 0, sig["next"]
    r["state"] = {"buy": "매수 신호", "sell": "매도 신호"}[order[0]] if order else ("보유 구간" if held else "관망")
    r["why"] = f"200일 평균보다 {abs(gap) * 100:.1f}% {'위' if gap >= 0 else '아래'}"
    r.update(avg=avg, gap=gap)
    years = (dt.date.fromisoformat(dates[-1]) - dt.date.fromisoformat(start)).days / 365.25
    r["years"] = years
    if years < 1:
        return r
    hold = lab.measure(lab.simulate(bars, lab.Hold(), start=start, cost=COST)["equity"])
    mine = lab.measure(sig["equity"])
    r.update(hold=hold, mine=mine, sells=len(sig["trades"]), wins=sum(t["gain"] > 0 for t in sig["trades"]))
    if years < MIN_YEARS:
        return r
    # 해마다 다른 시점에 시작해도, 평균선 기간을 바꿔도 통했는지
    first = int(start[:4]) + 1
    last = int(dates[-1][:4]) - 2
    tries = []
    for y in range(first, last + 1):
        a = lab.measure(lab.simulate(bars, Band(), start=f"{y}-01-01", cost=COST)["equity"])["final"]
        b = lab.measure(lab.simulate(bars, lab.Hold(), start=f"{y}-01-01", cost=COST)["equity"])["final"]
        tries.append(a > b)
    others = [lab.measure(lab.simulate(bars, Band(d), start=dates[max(OTHER_DAYS)], cost=COST)["equity"])["final"] for d in OTHER_DAYS] if len(bars) > 600 else []
    base = lab.measure(lab.simulate(bars, lab.Hold(), start=dates[max(OTHER_DAYS)], cost=COST)["equity"])["final"] if others else 0
    r.update(start_win=sum(tries), start_n=len(tries), other_win=sum(o > base for o in others), other_n=len(others))
    better = mine["final"] > hold["final"] and sum(tries) * 2 > len(tries) and r["other_win"] * 2 >= r["other_n"]
    calmer = mine["mdd"] - hold["mdd"] >= 0.05
    if better and calmer:
        r.update(verdict="과거에 통함", kind="good")
    elif mine["final"] > hold["final"]:
        r.update(verdict="더 벌었지만 조건 바꾸면 불확실" if calmer else "손실폭은 못 줄임", kind="mid")
    elif calmer:
        r.update(verdict="수익은 줄고 손실폭만 감소", kind="mid")
    else:
        r.update(verdict="타이밍 효과 없음", kind="bad")
    return r


def correlation(data, days=250):
    """최근 1년, 같은 날 함께 움직인 정도의 평균(1 = 완전히 같이 움직임)."""
    rets = {}
    for t, bars in data.items():
        b = bars[-days - 1:]
        if len(b) >= 120:
            rets[t] = {b[k][0]: b[k][2] / b[k - 1][2] - 1 for k in range(1, len(b))}
    vals, names = [], list(rets)
    for i, a in enumerate(names):
        for c in names[i + 1:]:
            common = sorted(set(rets[a]) & set(rets[c]))
            if len(common) >= 100:
                vals.append(statistics.correlation([rets[a][d] for d in common], [rets[c][d] for d in common]))
    return (sum(vals) / len(vals), len(names)) if vals else (None, len(names))


def save_log(results):
    """날짜·종목마다 한 줄만. 나중에 신호가 맞았는지 되돌아보는 기록."""
    head = ["시세 날짜", "티커", "종목", "종가($)", "상태", "이유", "과거 판정"]
    seen = set()
    if LOG.exists():
        with LOG.open(encoding="utf-8-sig", newline="") as f:
            seen = {(r["시세 날짜"], r["티커"]) for r in csv.DictReader(f)}
    new = [[r["date"], t, STOCKS[t], f"{r['close']:.2f}", r["state"], r["why"], r["verdict"]]
           for t, r in results.items() if r.get("date") and (r["date"], t) not in seen]
    fresh = not LOG.exists()
    with LOG.open("a", encoding="utf-8-sig" if fresh else "utf-8", newline="") as f:
        w = csv.writer(f)
        if fresh:
            w.writerow(head)
        w.writerows(new)
    return len(new)


# ------------------------------ 화면 ------------------------------
def spark(bars, w=220, h=56):
    """최근 1년 종가(실선)와 200일 평균(점선)."""
    closes = [b[2] for b in bars]
    if len(closes) < 30:
        return ""
    n = min(250, len(closes))
    c = closes[-n:]
    m = [sum(closes[k + 1 - DAYS:k + 1]) / DAYS if k + 1 >= DAYS else None for k in range(len(closes) - n, len(closes))]
    vals = c + [x for x in m if x]
    lo, hi = min(vals), max(vals)
    pt = lambda k, v: f"{2 + (w - 4) * k / (n - 1):.1f} {2 + (h - 4) * (1 - (v - lo) / ((hi - lo) or 1)):.1f}"
    line = "M" + "L".join(pt(k, v) for k, v in enumerate(c))
    pts = [pt(k, v) for k, v in enumerate(m) if v]
    dash = f"<path class='a' d='M{'L'.join(pts)}'/>" if len(pts) > 1 else ""
    return f"<svg viewBox='0 0 {w} {h}' width='{w}' height='{h}' role='img' aria-label='최근 1년 주가와 200일 평균'><path class='p' d='{line}'/>{dash}</svg>"


def build(results, data, corr):
    order = {"매수 신호": 0, "매도 신호": 1, "보유 구간": 2, "관망": 3, "판단 불가": 4}
    p = lambda v: f"{v * 100:.0f}%"
    times = lambda m: f"{m['final'] / lab.SEED:,.1f}배"
    rows = ""
    for t, r in sorted(results.items(), key=lambda x: (order[x[1]["state"]], x[0])):
        if "hold" in r:
            past = (f"<div>신호대로 <b>{times(r['mine'])}</b> · 그냥 보유 <b>{times(r['hold'])}</b></div>"
                    f"<small>최대 손실 {p(r['mine']['mdd'])} · 보유 {p(r['hold']['mdd'])} ({r['years']:.0f}년, 매도 {r['sells']}회 중 이익 {r['wins']}회)</small>")
        else:
            past = f"<small>{r['since']}부터 {r['n']:,}거래일뿐</small>" if r["n"] else "<small>다음 실행 때 다시 받습니다</small>"
        if r.get("start_n"):
            past += f"<small>시작 연도 {r['start_n']}가지 중 {r['start_win']}번 보유를 이김</small>"
        price = f"${r['close']:,.2f}" if "close" in r else "-"
        rows += (f"<tr><th scope='row'>{html.escape(STOCKS[t])}<small>{t} · {price}</small></th><td><b class='s'>{r['state']}</b><small>{html.escape(r['why'])}</small></td>"
                 f"<td>{spark(data[t])}</td><td>{past}</td><td><span class='v {r['kind']}'>{r['verdict']}</span></td></tr>")
    act = [f"{STOCKS[t]} {r['state'][:2]}" for t, r in results.items() if r["state"] in ("매수 신호", "매도 신호")]
    judged = [r for r in results.values() if r["kind"] != "none"]
    good = sum(r["kind"] == "good" for r in judged)
    dates = [r["date"] for r in results.values() if r.get("date")]
    head = "새 신호: " + ", ".join(act) if act else "오늘 새로 나온 신호는 없습니다"
    note = f"판정할 수 있는 {len(judged)}종목 중 과거에 이 신호가 통한 종목은 {good}개입니다." if judged else "아직 과거 시험을 할 수 있는 종목이 없습니다."
    c = (f"<li><b>함께 움직이는 정도 {corr[0]:.2f}</b> (최근 1년 평균, 1이면 완전히 같이 움직임). 값이 클수록 종목 수가 많아도 분산 효과가 작습니다.</li>" if corr[0] is not None else "")
    page = PAGE
    for k, v in {"@@D@@": max(dates) if dates else "-", "@@H@@": html.escape(head), "@@N@@": html.escape(note), "@@R@@": rows, "@@C@@": c,
                 "@@B@@": f"{BAND * 100:g}", "@@F@@": f"{COST * 100:g}", "@@Y@@": str(MIN_YEARS)}.items():
        page = page.replace(k, v)
    (HERE / "board.html").write_text(page, encoding="utf-8")


PAGE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>관심 종목 신호판</title><style>
:root{color-scheme:light dark;--bg:#fcfcfb;--ink:#0b0b0b;--mut:#52514e;--line:#e1e0d9;--blue:#2a78d6}
@media(prefers-color-scheme:dark){:root{--bg:#1a1a19;--ink:#fff;--mut:#c3c2b7;--line:#2c2c2a;--blue:#3987e5}}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,"Malgun Gothic","Apple SD Gothic Neo",sans-serif;word-break:keep-all}
main{max-width:1080px;margin:auto;padding:32px 16px 64px}h1{font-size:26px;line-height:1.35;margin:4px 0 8px}h2{font-size:19px;margin:40px 0 8px}p{margin:0 0 16px}.mut,small{color:var(--mut)}small{display:block;font-size:13px;font-weight:400}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:12px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top;white-space:nowrap}thead th{font-size:14px;font-weight:500;color:var(--mut)}
svg{display:block}.p{fill:none;stroke:var(--blue);stroke-width:2;stroke-linejoin:round}.a{fill:none;stroke:var(--mut);stroke-width:1.5;stroke-dasharray:4 3}
.v{font-weight:600;display:block;min-width:110px;white-space:normal}.v.none,.v.bad{color:var(--mut);font-weight:400}li{margin-bottom:8px}ul{padding-left:20px;margin:0}
@media(max-width:700px){thead{display:none}tr{display:block;padding:14px 0;border-bottom:1px solid var(--line)}th,td{display:block;border:0;padding:4px 0;white-space:normal}}
</style></head><body><main><p class="mut">미국 장 마감 기준 @@D@@</p><h1>@@H@@</h1><p>@@N@@</p>
<div class="scroll"><table><thead><tr><th scope="col">종목</th><th scope="col">현재 상태</th><th scope="col">최근 1년 (점선: 200일 평균)</th><th scope="col">과거에 따랐다면</th><th scope="col">판정</th></tr></thead><tbody>@@R@@</tbody></table></div>
<h2>신호의 뜻</h2><ul><li><b>매수 신호</b> 종가가 200일 평균보다 @@B@@% 넘게 위로 올라온 날. <b>매도 신호</b> @@B@@% 넘게 아래로 내려간 날.</li><li><b>보유 구간</b>은 매수 뒤 매도 신호를 기다리는 중, <b>관망</b>은 매수 신호를 기다리는 중입니다. 지금 사라는 뜻이 아닙니다.</li><li><b>과거에 통함</b>은 그냥 보유보다 더 벌고 손실폭도 5%포인트 이상 작았으며, 시작 연도와 평균선 기간을 바꿔도 절반 이상 이겼다는 뜻입니다. 시험 기간이 @@Y@@년보다 짧으면 판정하지 않습니다.</li></ul>
<h2>읽을 때 주의</h2><ul>@@C@@<li>지금 유명한 종목을 골라 과거를 시험하면 성적이 실제보다 좋아 보입니다. 배수의 크기가 아니라 '그냥 보유'와의 차이를 보세요.</li><li>거래마다 비용 @@F@@%를 뺐고, 배당·환율 변화·세금은 넣지 않았습니다.</li><li>정해진 규칙의 계산 결과이며 매수·매도 추천이 아닙니다. 앞으로도 통한다는 보장은 없습니다.</li></ul></main></body></html>"""


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    print("1) 시세 받기")
    data = fetch(STOCKS)
    if not any(data.values()):
        raise SystemExit("[중단] 시세를 하나도 받지 못했습니다. 잠시 뒤 다시 실행하고, 계속 안 되면 이 화면을 보내 주세요.")
    print("2) 신호 계산과 과거 시험")
    results = {t: analyse(b) for t, b in data.items()}
    for t, r in results.items():
        print(f"   {STOCKS[t]}({t}): {r['state']} - {r['why']} / {r['verdict']}")
    build(results, data, correlation(data))
    print(f"3) board.html 저장, 신호 기록 {save_log(results)}줄 추가(signals_log.csv)")


if __name__ == "__main__":
    main()
