#!/usr/bin/env python3
"""내 주식 규칙 시험기 1.0  (주문 기능 없음 · 추가 설치 없음)

  python3 stock_lab.py          최신 지수 자료를 받아 시험하고 report.html 을 만듭니다
  python3 stock_lab.py --offline  이미 받은 자료로만 시험합니다

정해 둔 매매 규칙을 실제 과거 지수에 적용해, 시드 하나로 끝까지 굴렸을 때의 성적을 봅니다.
규칙의 숫자는 아래 '설정' 에서 바꿀 수 있습니다.

계산 원칙
- 그날 종가까지 보고 판단하고, 주문은 '다음 거래일 시가' 에 체결된 것으로 봅니다(미래 정보 사용 금지).
- 사고팔 때마다 비용을 뺍니다. 현금 이자와 배당은 넣지 않습니다.
"""
import csv
import datetime as dt
import html
import io
import json
import pathlib
import sys
import urllib.request

# ------------------------------ 설정 ------------------------------
INDEX = "ks200"            # ks200 = 코스피200, ks11 = 코스피, kq11 = 코스닥
START = "1995-01-03"       # 시가 자료가 있는 첫날(코스피200)
SEED = 10_000_000          # 시작 금액(원)
COST = 0.001               # 사고팔 때 한 번마다 드는 비용(수수료+호가 차이) 0.1%
TREND_DAYS = 200           # 추세 규칙: 며칠 평균선을 볼지
DIP_STEPS = (0.10, 0.15, 0.20, 0.25, 0.30)   # 하락 규칙: 60일 고점보다 이만큼 빠질 때마다 시드 1/5씩
DIP_TARGET = 0.10          # 하락 규칙: 평균 매수가보다 이만큼 오르면 전부 매도
DIP_STOP = 0.15            # 손절 규칙: 평균 매수가보다 이만큼 빠지면 전부 매도
STOP_WAIT = 20             # 손절 뒤 쉬는 거래일 수
PERIODS = (("1995~2004", "1995", "2004"), ("2005~2014", "2005", "2014"), ("2015~현재", "2015", "2099"))
# ------------------------------------------------------------------

HERE = pathlib.Path(__file__).resolve().parent
DATA = HERE / "data"
URL = "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/refs/heads/master/data/index/year_{0}/{1}.csv"
FIRST_YEAR = {"ks200": 1990, "ks11": 1995, "kq11": 1996}
INDEX_NAME = {"ks200": "코스피200", "ks11": "코스피", "kq11": "코스닥"}


# ------------------------------ 자료 ------------------------------
def download(index, offline=False):
    folder = DATA / index
    folder.mkdir(parents=True, exist_ok=True)
    this_year = dt.date.today().year
    for year in range(FIRST_YEAR[index], this_year + 1):
        path = folder / f"{year}.csv"
        if path.exists() and (offline or year < this_year - 1):
            continue
        if offline:
            continue
        try:
            with urllib.request.urlopen(URL.format(index, year), timeout=30) as r:
                raw = r.read()
            if b"Close" not in raw[:200]:
                raise ValueError("형식이 다른 파일")
            path.write_bytes(raw)
        except Exception as e:
            if year == this_year and dt.date.today().month == 1:
                continue                       # 새해 첫 거래일 전에는 올해 파일이 없을 수 있음
            if not path.exists():
                raise SystemExit(f"[중단] {year}년 자료를 받지 못했습니다: {e}")
            print(f"  {year}년은 새로 받지 못해 전에 받은 자료를 씁니다.")


def load(index):
    """[(날짜, 시가, 종가)] 날짜순."""
    rows = {}
    for path in sorted((DATA / index).glob("*.csv")):
        for r in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))):
            close = float(r["Close"] or 0)
            if close > 0:
                rows[r["Date"]] = (float(r["Open"]) if r["Open"] else 0.0, close)
    if not rows:
        raise SystemExit("[중단] 자료가 없습니다. 인터넷을 연결하고 다시 실행하세요.")
    return [(d, *rows[d]) for d in sorted(rows)]


# ------------------------------ 규칙 ------------------------------
# 규칙 함수는 '그날 종가까지' 의 정보만 받아 주문을 돌려준다.
#   ("buy", 금액) / ("sell", 이유) / None
class Hold:
    name, key = "그냥 보유", "hold"
    desc = "첫날 전부 사서 끝까지 들고 있기. 다른 규칙이 이겨야 하는 기준입니다."

    def decide(self, i, closes, dates, acct):
        return ("buy", acct.cash) if acct.units == 0 else None


class Trend:
    key = "trend"

    def __init__(self, days=TREND_DAYS):
        self.days, self.name = days, "추세 따라가기"
        self.desc = f"매달 마지막 거래일 종가가 {days}일 평균보다 높으면 전부 보유, 낮으면 전부 현금."

    def decide(self, i, closes, dates, acct):
        if not acct.month_end(i) or i + 1 < self.days:
            return None
        up = closes[i] > sum(closes[i + 1 - self.days:i + 1]) / self.days
        if up and acct.units == 0:
            return ("buy", acct.cash)
        if not up and acct.units > 0:
            return ("sell", "평균선 아래")
        return None


class Dip:
    def __init__(self, stop=None, target=DIP_TARGET):
        self.stop, self.target, self.step, self.base, self.wait = stop, target, 0, 0.0, 0
        self.key = "dipstop" if stop else "dip"
        self.name = "하락 매수 + 손절" if stop else "하락 매수 (손절 없음)"
        steps = "·".join(f"{s * 100:.0f}" for s in DIP_STEPS)
        self.desc = f"60일 고점보다 {steps}% 빠질 때마다 1/{len(DIP_STEPS)}씩 사고, 평균 매수가보다 {target * 100:.0f}% 오르면 전부 매도."
        if stop:
            self.desc += f" {stop * 100:.0f}% 손해면 전부 팔고 {STOP_WAIT}거래일 쉼."

    def decide(self, i, closes, dates, acct):
        c = closes[i]
        if acct.units > 0:
            gain = c / acct.avg - 1
            if gain >= self.target or (self.stop and gain <= -self.stop):
                self.step, self.wait = 0, (STOP_WAIT if gain < 0 else 0)
                return ("sell", "목표 도달" if gain > 0 else "손절")
        elif self.wait > 0:
            self.wait -= 1
            return None
        drop = 1 - c / max(closes[max(0, i - 59):i + 1])
        reached = sum(drop >= s for s in DIP_STEPS)
        if reached > self.step:
            if self.step == 0:
                self.base = acct.cash
            n, self.step = reached - self.step, reached
            return ("buy", self.base * n / len(DIP_STEPS))
        return None


# ------------------------------ 모의 계좌 ------------------------------
class Account:
    def __init__(self, seed, dates):
        self.cash, self.units, self.avg = float(seed), 0.0, 0.0
        self._dates = dates

    def month_end(self, i):
        """오늘이 그 달 마지막 '평일' 인지. 다음 거래일을 미리 보지 않고 달력으로만 판단한다.
        달의 마지막 평일이 휴장일이면 그다음 거래일에 판단한다."""
        d = dt.date.fromisoformat(self._dates[i])
        if _next_weekday(d).month != d.month:
            return True
        if i == 0:
            return False
        p = dt.date.fromisoformat(self._dates[i - 1])
        return p.month != d.month and _next_weekday(p).month == p.month


def _next_weekday(d):
    d += dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def simulate(bars, rule, start=START, seed=SEED, cost=COST):
    dates = [b[0] for b in bars]
    closes = [b[2] for b in bars]
    first = next(i for i, d in enumerate(dates) if d >= start)
    acct = Account(seed, dates)
    equity, trades, invested, order = [], [], 0, None
    paid = 0.0                                      # 지금 보유분에 쓴 돈(비용 포함)
    for i in range(max(0, first - 1), len(bars)):
        if i >= first:
            if order:                               # 어제 종가로 낸 주문을 오늘 시가에 체결
                price = bars[i][1] or closes[i - 1]
                if order[0] == "buy":
                    amount = min(order[1], acct.cash)
                    if amount > 0:
                        got = amount * (1 - cost) / price
                        acct.avg = (acct.avg * acct.units + price * got) / (acct.units + got)
                        acct.units += got
                        acct.cash -= amount
                        paid += amount
                elif acct.units > 0:
                    money = acct.units * price * (1 - cost)
                    trades.append({"date": dates[i], "gain": money / paid - 1, "why": order[1]})
                    acct.cash += money
                    acct.units = acct.avg = paid = 0.0
            value = acct.cash + acct.units * closes[i]
            equity.append((dates[i], value))
            invested += acct.units * closes[i] / value
        order = rule.decide(i, closes, dates, acct)
    return {"rule": rule, "equity": equity, "trades": trades, "exposure": invested / len(equity),
            "units": acct.units, "avg": acct.avg, "next": order}


# ------------------------------ 성적 ------------------------------
def measure(equity, base=None):
    """base = 구간 시작 직전 금액(없으면 첫날 금액)."""
    start = base or equity[0][1]
    years = (dt.date.fromisoformat(equity[-1][0]) - dt.date.fromisoformat(equity[0][0])).days / 365.25
    peak, peak_day, mdd, mdd_day, under = start, equity[0][0], 0.0, equity[0][0], 0
    for d, v in equity:
        if v >= peak:
            peak, peak_day = v, d
        else:
            if v / peak - 1 < mdd:
                mdd, mdd_day = v / peak - 1, d
            under = max(under, (dt.date.fromisoformat(d) - dt.date.fromisoformat(peak_day)).days)
    last = equity[-1][1]
    return {"final": last, "total": last / start - 1, "cagr": (last / start) ** (1 / years) - 1,
            "mdd": mdd, "mdd_day": mdd_day, "under_years": under / 365.25, "years": years}


def part(equity, a, b):
    idx = [i for i, (d, _) in enumerate(equity) if a <= d[:4] <= b]
    if len(idx) < 60:
        return None
    return measure([equity[i] for i in idx], equity[idx[0] - 1][1] if idx[0] else None)


def state_text(r):
    held = "보유 중" if r["units"] > 0 else "현금"
    if r["next"]:
        held += " → 다음 거래일 " + ("매수" if r["next"][0] == "buy" else "매도") + " 신호"
    return held


# ------------------------------ 화면 ------------------------------
def won(v):
    v = round(v / 10_000)
    return f"{v // 10000}억 {v % 10000:,}만원" if v >= 10000 and v % 10000 else f"{v // 10000}억원" if v >= 10000 else f"{v:,}만원"


def pct(v, sign=False):
    return f"{v * 100:+.1f}%" if sign else f"{v * 100:.1f}%"


def build_report(results, sens, starts, bars):
    esc = html.escape
    ms = [measure(r["equity"]) for r in results]
    hold = ms[0]
    step = max(1, len(results[0]["equity"]) // 900)
    days = [d for d, _ in results[0]["equity"]]
    pick = sorted(set(range(0, len(days), step)) | {len(days) - 1})
    chart = {"dates": [days[i] for i in pick],
             "series": [{"name": r["rule"].name, "key": r["rule"].key,
                         "v": [round(r["equity"][i][1] / 10_000, 1) for i in pick]} for r in results]}
    better = [r["rule"].name for r, m in zip(results[1:], ms[1:]) if m["final"] > hold["final"]]
    calmer = [r["rule"].name for r, m in zip(results[1:], ms[1:]) if m["mdd"] > hold["mdd"]]
    head = (f"그냥 보유보다 더 번 규칙: {', '.join(better)}" if better else "그냥 보유보다 더 번 규칙은 없습니다")
    rivals = [i for i, r in enumerate(results) if r["rule"].name in better]
    flips = [y for y, cs in starts if any(cs[i] <= cs[0] for i in rivals)]
    if flips:
        head += ", 단 시작 연도에 따라 결과가 뒤집힙니다"
    sub = (f"최대 손실폭이 더 작았던 규칙: {', '.join(calmer)}." if calmer else "최대 손실폭도 줄이지 못했습니다.")
    rows = "".join(
        f"<tr><th scope='row'><i class='k {r['rule'].key}'></i>{esc(r['rule'].name)}</th><td>{won(m['final'])}</td><td>{pct(m['cagr'])}</td>"
        f"<td>{pct(m['mdd'])}</td><td>{m['under_years']:.1f}년</td><td>{len(r['trades'])}회</td><td>{pct(r['exposure'])}</td><td>{state_text(r)}</td></tr>"
        for r, m in zip(results, ms))
    prow = ""
    for r in results:
        cells = ""
        for _, a, b in PERIODS:
            m = part(r["equity"], a, b)
            cells += f"<td>{pct(m['cagr'], True)}<small>최대 손실 {pct(m['mdd'])}</small></td>" if m else "<td>-</td>"
        prow += f"<tr><th scope='row'><i class='k {r['rule'].key}'></i>{esc(r['rule'].name)}</th>{cells}</tr>"
    srow = "".join(f"<tr><th scope='row'>{esc(n)}</th><td>{won(m['final'])}</td><td>{pct(m['cagr'])}</td><td>{pct(m['mdd'])}</td></tr>" for n, m in sens)
    trow = "".join(f"<tr><th scope='row'>{y}년</th>" + "".join(f"<td>{'<b>' if c == max(cs) else ''}{pct(c, True)}{'</b>' if c == max(cs) else ''}</td>" for c in cs) + "</tr>" for y, cs in starts)
    rules = "".join(f"<li><b>{esc(r['rule'].name)}</b> {esc(r['rule'].desc)}</li>" for r in results)
    page = TEMPLATE
    for k, v in {"@@INDEX@@": INDEX_NAME[INDEX], "@@FROM@@": days[0], "@@TO@@": days[-1], "@@SEED@@": won(SEED), "@@HEAD@@": esc(head), "@@SUB@@": esc(sub),
                 "@@ROWS@@": rows, "@@PHEAD@@": "".join(f"<th scope='col'>{p[0]}</th>" for p in PERIODS), "@@PROWS@@": prow, "@@SROWS@@": srow,
                 "@@RULES@@": rules, "@@THEAD@@": "".join(f"<th scope='col'>{esc(r['rule'].name)}</th>" for r in results), "@@TROWS@@": trow, "@@COST@@": f"{COST * 100:g}", "@@DATA@@": json.dumps(chart, ensure_ascii=False).replace("<", "\\u003c")}.items():
        page = page.replace(k, v)
    (HERE / "report.html").write_text(page, encoding="utf-8")


TEMPLATE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>내 주식 규칙 성적표</title>
<style>
:root{color-scheme:light dark;--bg:#fcfcfb;--ink:#0b0b0b;--mut:#52514e;--line:#e1e0d9;--hold:#2a78d6;--trend:#1baf7a;--dip:#eda100;--dipstop:#008300}
@media(prefers-color-scheme:dark){:root{--bg:#1a1a19;--ink:#fff;--mut:#c3c2b7;--line:#2c2c2a;--hold:#3987e5;--trend:#199e70;--dip:#c98500;--dipstop:#008300}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,"Malgun Gothic","Apple SD Gothic Neo",sans-serif;word-break:keep-all}
main{max-width:980px;margin:auto;padding:32px 16px 64px}h1{font-size:26px;line-height:1.35;margin:4px 0 8px}h2{font-size:19px;margin:40px 0 8px}p{margin:0 0 12px}.mut,small{color:var(--mut)}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:10px 12px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}th:first-child{text-align:left}thead th{color:var(--mut);font-weight:500;font-size:14px}tbody th{font-weight:600}td small{display:block;font-size:13px}
.k{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:8px;vertical-align:middle}.k.hold{background:var(--hold)}.k.trend{background:var(--trend)}.k.dip{background:var(--dip)}.k.dipstop{background:var(--dipstop)}
.legend{display:flex;flex-wrap:wrap;gap:4px 20px;font-size:14px;margin:8px 0}#c{position:relative}svg{display:block;width:100%;height:auto;touch-action:pan-y}svg text{fill:var(--mut);font-size:12px}
#tip{position:absolute;top:8px;pointer-events:none;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px 12px;font-size:13px;line-height:1.5;display:none;white-space:nowrap}
li{margin-bottom:8px}ul{padding-left:20px;margin:0}
</style></head><body><main>
<p class="mut">@@INDEX@@ · @@FROM@@ ~ @@TO@@ · 시작 금액 @@SEED@@</p>
<h1>@@HEAD@@</h1><p>@@SUB@@</p>
<div class="legend" id="lg"></div><div id="c"></div>
<p class="mut">세로축은 한 칸마다 같은 비율로 커집니다. 선 위에 손이나 마우스를 올리면 그날 금액이 보입니다.</p>
<h2>전체 성적</h2><div class="scroll"><table><thead><tr><th scope="col">규칙</th><th scope="col">마지막 금액</th><th scope="col">1년 평균</th><th scope="col">최대 손실폭</th><th scope="col">본전 못 찾은 최장 기간</th><th scope="col">매도 횟수</th><th scope="col">평균 투자 비중</th><th scope="col">현재 상태</th></tr></thead><tbody>@@ROWS@@</tbody></table></div>
<h2>다른 해에 시작했다면</h2><p>그해 첫 거래일에 시작해 지금까지 굴린 1년 평균 수익률입니다. 줄마다 가장 높은 값을 굵게 표시했습니다.</p><div class="scroll"><table><thead><tr><th scope="col">시작</th>@@THEAD@@</tr></thead><tbody>@@TROWS@@</tbody></table></div>
<h2>기간을 나눠도 통했나</h2><p>한 시기에만 좋았던 규칙은 믿기 어렵습니다. 숫자는 1년 평균 수익률입니다.</p><div class="scroll"><table><thead><tr><th scope="col">규칙</th>@@PHEAD@@</tr></thead><tbody>@@PROWS@@</tbody></table></div>
<h2>숫자를 조금 바꿔도 통했나</h2><p>숫자 하나에서만 성적이 좋다면 우연일 가능성이 큽니다.</p><div class="scroll"><table><thead><tr><th scope="col">바꾼 값</th><th scope="col">마지막 금액</th><th scope="col">1년 평균</th><th scope="col">최대 손실폭</th></tr></thead><tbody>@@SROWS@@</tbody></table></div>
<h2>시험한 규칙</h2><ul>@@RULES@@</ul>
<h2>읽을 때 주의</h2><ul>
<li>지수를 그대로 사고팔 수 있다고 가정했습니다. 실제 ETF는 보수와 가격 차이가 있어 성적이 조금 다릅니다.</li>
<li>배당과 현금 이자는 넣지 않았습니다. 배당은 오래 들고 있는 규칙에, 이자는 현금이 많은 규칙에 유리합니다.</li>
<li>종가로 판단해 다음 거래일 시가에 거래하고, 거래마다 비용 @@COST@@%를 뺐습니다. 세금은 넣지 않았습니다.</li>
<li>과거 성적이며 앞으로의 수익을 보장하지 않습니다.</li></ul>
</main><script>
const D=@@DATA@@,N="http://www.w3.org/2000/svg",box=document.getElementById("c"),lg=document.getElementById("lg");
D.series.forEach(s=>{const e=document.createElement("span"),k=document.createElement("i");k.className="k "+s.key;e.append(k,s.name);lg.append(e)});
const tip=document.createElement("div");tip.id="tip";
const money=v=>{v=Math.round(v);return v>=10000?Math.floor(v/10000)+"억"+(v%10000?" "+(v%10000).toLocaleString()+"만원":"원"):v.toLocaleString()+"만원"};
function draw(){const W=Math.max(320,box.clientWidth),H=W<600?300:380,L=62,R=12,T=10,B=26,all=D.series.flatMap(s=>s.v),lo=Math.log(Math.min(...all)*.92),hi=Math.log(Math.max(...all)*1.08),n=D.dates.length;
const x=i=>L+(W-L-R)*i/(n-1),y=v=>T+(H-T-B)*(1-(Math.log(v)-lo)/(hi-lo));box.replaceChildren();
const s=document.createElementNS(N,"svg");s.setAttribute("viewBox",`0 0 ${W} ${H}`);s.setAttribute("role","img");s.setAttribute("aria-label","규칙별 금액 변화");
const el=(t,a,tx)=>{const e=document.createElementNS(N,t);for(const k in a)e.setAttribute(k,a[k]);if(tx)e.textContent=tx;s.append(e);return e};
for(const v of [250,500,1000,2000,4000,8000,16000,32000])if(Math.log(v)>lo&&Math.log(v)<hi){el("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:"var(--line)"});el("text",{x:L-8,y:y(v)+4,"text-anchor":"end"},v>=10000?v/10000+"억":v.toLocaleString()+"만")}
const every=W<600?10:5;let last="";D.dates.forEach((d,i)=>{const Y=d.slice(0,4);if(Y!==last){last=Y;if(Y%every===0)el("text",{x:x(i),y:H-6,"text-anchor":"middle"},Y)}});
D.series.forEach(q=>el("path",{d:q.v.map((v,i)=>(i?"L":"M")+x(i).toFixed(1)+" "+y(v).toFixed(1)).join(""),fill:"none",stroke:`var(--${q.key})`,"stroke-width":2,"stroke-linejoin":"round"}));
const c=el("line",{y1:T,y2:H-B,stroke:"var(--mut)",visibility:"hidden"});box.append(s,tip);
s.onpointermove=e=>{const r=s.getBoundingClientRect(),i=Math.max(0,Math.min(n-1,Math.round(((e.clientX-r.left)*W/r.width-L)/(W-L-R)*(n-1))));c.setAttribute("x1",x(i));c.setAttribute("x2",x(i));c.setAttribute("visibility","visible");
tip.replaceChildren(D.dates[i],...D.series.map(q=>{const p=document.createElement("div"),k=document.createElement("i");k.className="k "+q.key;const b=document.createElement("b");b.textContent=money(q.v[i]);p.append(k,b," "+q.name);return p}));tip.style.display="block";const w=tip.offsetWidth,px=x(i)*r.width/W;tip.style.left=(px+w+16>r.width?Math.max(0,px-w-12):px+12)+"px"};
s.onpointerleave=()=>{tip.style.display="none";c.setAttribute("visibility","hidden")}}
draw();addEventListener("resize",draw);
</script></body></html>"""


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    print("1) 지수 자료 준비")
    download(INDEX, "--offline" in sys.argv)
    bars = load(INDEX)
    print(f"   {INDEX_NAME[INDEX]} {bars[0][0]} ~ {bars[-1][0]}, {len(bars):,}거래일")
    print("2) 규칙 시험")
    make = (Hold, Trend, Dip, lambda: Dip(stop=DIP_STOP))
    results = [simulate(bars, m()) for m in make]
    for r in results:
        m = measure(r["equity"])
        print(f"   {r['rule'].name}: {won(m['final'])}, 1년 평균 {pct(m['cagr'])}, 최대 손실폭 {pct(m['mdd'])}, 현재 {state_text(r)}")
    sens = [(f"추세: {n}일 평균", measure(simulate(bars, Trend(n))["equity"])) for n in (100, 150, 200, 250, 300)]
    sens += [(f"하락 매수: 목표 +{t * 100:.0f}%", measure(simulate(bars, Dip(target=t))["equity"])) for t in (0.05, 0.10, 0.20)]
    first, last = int(START[:4]), int(bars[-1][0][:4])
    starts = [(y, [measure(simulate(bars, m(), start=START if y == first else f"{y}-01-01")["equity"])["cagr"] for m in make])
              for y in range(first, last - 2, 3)]
    build_report(results, sens, starts, bars)
    print("3) 성적표 저장: report.html")


if __name__ == "__main__":
    main()
