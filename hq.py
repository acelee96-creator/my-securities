#!/usr/bin/env python3
"""나만의 증권사 1.0  (가상 자금 전용 · 주문 기능 없음)

  python3 hq.py     시세 받기 → 신호 계산 → 모의 계좌 운용 → site/index.html 만들기

같은 폴더에 stock_lab.py, signal_board.py 가 있어야 합니다. 관심 종목은 signal_board.py 의 STOCKS 에서 바꿉니다.
모의 계좌는 처음 실행한 날의 다음 거래일부터 시작하고, 시작일은 data/start.json 에 적어 둡니다.
"""
import csv
import html
import json
import pathlib
import sys

import signal_board as sb
import stock_lab as lab

# ------------------------------ 설정 ------------------------------
COMPANY = "나만의 증권사"
PAPER = 10_000              # 모의 계좌 시작 금액(달러, 가상)
WARN_DROP = 0.20            # 모의 계좌가 최고점보다 이만큼 빠지면 경고
WARN_CORR = 0.50            # 종목들이 이만큼 같이 움직이면 경고
# ------------------------------------------------------------------
HERE = pathlib.Path(__file__).resolve().parent
DATA, SITE = HERE / "data", HERE / "site"


class Follow:
    """날마다 정해진 '보유 여부' 를 그대로 따라가는 규칙."""
    key = name = "follow"

    def __init__(self, want):
        self.want = want

    def decide(self, i, closes, dates, acct):
        if self.want[i] and acct.units == 0:
            return ("buy", acct.cash)
        if not self.want[i] and acct.units > 0:
            return ("sell", "매도 신호")
        return None


def wanted(closes):
    """각 날짜의 종가까지 본 뒤 보유해야 하는지. 신호판과 같은 규칙."""
    out, on, total = [], False, 0.0
    for i, c in enumerate(closes):
        total += c - (closes[i - sb.DAYS] if i >= sb.DAYS else 0)
        if i + 1 >= sb.DAYS:
            gap = c / (total / sb.DAYS) - 1
            on = gap > sb.BAND or (on and gap >= -sb.BAND)
        out.append(on)
    return out


def start_after(data):
    """모의 계좌가 시작되는 기준일(이 날짜 다음 거래일부터). 처음 한 번만 정한다."""
    path = DATA / "start.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["after"]
    after = max(b[-1][0] for b in data.values() if b)
    DATA.mkdir(exist_ok=True)
    path.write_text(json.dumps({"after": after}), encoding="utf-8")
    return after


def run_paper(data, after):
    """시작 금액을 종목 수로 똑같이 나눠, 종목마다 신호를 따라간다. 비교용으로 '전부 사서 보유' 도 계산."""
    share = PAPER / len(data)
    days = sorted({b[0] for bars in data.values() for b in bars if b[0] > after})
    mine, hold = dict.fromkeys(days, 0.0), dict.fromkeys(days, 0.0)
    pos, deals = [], []
    for t, bars in data.items():
        want = wanted([b[2] for b in bars])
        live = [b[0] for b in bars if b[0] > after]
        if not live:                                  # 아직 시작 전이거나 시세를 못 받은 종목: 현금으로 둔다
            for d in days:
                mine[d] += share
                hold[d] += share
            pos.append({"t": t, "held": False, "plan": "buy" if want and want[-1] else None, "value": share})
            continue
        for rule, book in ((Follow(want), mine), (lab.Hold(), hold)):
            r = lab.simulate(bars, rule, start=live[0], seed=share, cost=sb.COST)
            eq, last = dict(r["equity"]), share
            for d in days:
                last = eq.get(d, last)
                book[d] += last
            if book is mine:
                held = r["units"] > 0
                pos.append({"t": t, "held": held, "plan": r["next"][0] if r["next"] else None, "value": last,
                            "gain": bars[-1][2] / r["avg"] - 1 if held else None})
                deals += [{"date": x["date"], "t": t, "gain": x["gain"]} for x in r["trades"]]
    return {"days": days, "mine": [mine[d] for d in days], "hold": [hold[d] for d in days], "pos": pos, "deals": deals}


def alerts(results, data, paper, corr):
    out = []
    if corr[0] is not None and corr[0] >= WARN_CORR:
        out.append(f"종목들이 서로 비슷하게 움직입니다(함께 움직이는 정도 {corr[0]:.2f}, 1이 최대). 떨어질 때 한꺼번에 떨어질 수 있습니다.")
    if paper["mine"]:
        drop = paper["mine"][-1] / max([PAPER] + paper["mine"]) - 1
        if drop <= -WARN_DROP:
            out.append(f"모의 계좌가 최고점보다 {abs(drop) * 100:.0f}% 줄었습니다.")
    missing = [sb.STOCKS[t] for t, b in data.items() if not b]
    if missing:
        out.append(f"시세를 받지 못한 종목: {', '.join(missing)}")
    newest = max(b[-1][0] for b in data.values() if b)
    stale = [sb.STOCKS[t] for t, b in data.items() if b and b[-1][0] < newest]
    if stale:
        out.append(f"시세 날짜가 뒤처진 종목: {', '.join(stale)}")
    judged = [r for r in results.values() if r["kind"] != "none"]
    weak = [r for r in judged if r["kind"] != "good"]
    if weak:
        out.append(f"판정할 수 있는 {len(judged)}종목 중 {len(weak)}종목은 과거에 이 신호가 확실히 통하지 않았습니다.")
    return out


def history(limit=12):
    """signals_log.csv 에서 상태가 바뀐 날만 최근 순으로."""
    if not sb.LOG.exists():
        return []
    last, out = {}, []
    with sb.LOG.open(encoding="utf-8-sig", newline="") as f:
        for r in sorted(csv.DictReader(f), key=lambda r: r["시세 날짜"]):
            before = last.get(r["티커"])
            if before and before != r["상태"]:
                out.append((r["시세 날짜"], r["종목"], before, r["상태"]))
            last[r["티커"]] = r["상태"]
    return out[::-1][:limit]


# ------------------------------ 화면 ------------------------------
def money(v):
    return f"${v:,.0f}"


def build(results, data, paper, corr, after, sample=""):
    e = html.escape
    pct = lambda v: f"{v * 100:+.1f}%"
    newest = max(b[-1][0] for b in data.values() if b)
    started = bool(paper["days"])
    now = paper["mine"][-1] if started else PAPER
    held = [p for p in paper["pos"] if p["held"]]
    plans = [p for p in paper["pos"] if p["plan"]]
    plan_text = ", ".join(f"{sb.STOCKS[p['t']]} {'매수' if p['plan'] == 'buy' else '매도'}" for p in plans)
    head = f"다음 거래일에 모의 계좌가 할 일: {plan_text}" if plans else "오늘은 할 일이 없습니다"
    if started:
        base = paper["hold"][-1]
        diff = now - base
        sub = f"신호를 따른 모의 계좌는 {money(now)}로, 그냥 다 사서 들고 있었을 때({money(base)})보다 {money(abs(diff))} {'많습니다' if diff >= 0 else '적습니다'}."
    else:
        sub = f"모의 계좌는 {after} 다음 거래일에 {money(PAPER)}(가상)로 시작합니다."
    warn = "".join(f"<li>{e(a)}</li>" for a in alerts(results, data, paper, corr)) or "<li>지금은 경고가 없습니다.</li>"
    prow = "".join(f"<tr><th scope='row'>{e(sb.STOCKS[p['t']])}<small>{p['t']}</small></th><td class='r'>{money(p['value'])}</td><td class='r'>{pct(p['gain'])}</td></tr>"
                   for p in sorted(held, key=lambda p: -p["value"]))
    ptable = (f"<table><thead><tr><th scope='col'>보유 종목</th><th scope='col' class='r'>평가액</th><th scope='col' class='r'>산 가격 대비</th></tr></thead><tbody>{prow}</tbody></table>"
              if held else "<p class='mut'>지금은 모두 현금입니다.</p>")
    rank = {"매수 신호": 0, "매도 신호": 1, "보유 구간": 2, "관망": 3, "판단 불가": 4}
    cards = ""
    for t, r in sorted(results.items(), key=lambda x: (rank[x[1]["state"]], x[0])):
        if "hold" in r:
            past = f"과거 {r['years']:.0f}년: 신호대로 {r['mine']['final'] / lab.SEED:,.1f}배, 그냥 보유 {r['hold']['final'] / lab.SEED:,.1f}배"
        else:
            past = "과거 시험을 하기에 자료가 짧음" if r["n"] else "다음 실행 때 다시 받습니다"
        price = f"${r['close']:,.2f}" if "close" in r else "-"
        hot = " hot" if "신호" in r["state"] else ""
        cards += (f"<li class='card'><div class='top'><b>{e(sb.STOCKS[t])}</b><span class='st{hot}'>{r['state']}</span></div><small>{t} · {price} · {e(r['why'])}</small>"
                  f"{sb.spark(data[t])}<small>{past}</small><small class='j'>{e(r['verdict'])}</small></li>")
    hist = "".join(f"<tr><td>{d}</td><th scope='row'>{e(n)}</th><td>{a} → {b}</td></tr>" for d, n, a, b in history())
    hist = f"<table><tbody>{hist}</tbody></table>" if hist else "<p class='mut'>아직 바뀐 신호가 없습니다. 매일 기록이 쌓입니다.</p>"
    chart = {"d": paper["days"], "s": [["신호대로", [round(v) for v in paper["mine"]]], ["그냥 보유", [round(v) for v in paper["hold"]]]]}
    page = PAGE
    for k, v in {"@@NAME@@": e(COMPANY), "@@DATE@@": newest, "@@SAMPLE@@": f"<p class='sample'>{e(sample)}</p>" if sample else "", "@@HEAD@@": e(head), "@@SUB@@": e(sub),
                 "@@NOW@@": money(now), "@@RET@@": pct(now / PAPER - 1), "@@HELD@@": f"{len(held)}개", "@@DEALS@@": f"{len(paper['deals'])}번", "@@WARN@@": warn,
                 "@@CHART@@": "<div class='lg'><span><i class='a'></i>신호대로</span><span><i class='b'></i>그냥 보유</span></div><div id='c'></div>" if len(paper["days"]) > 1 else "<p class='mut'>이틀 이상 기록이 쌓이면 그래프가 나옵니다.</p>",
                 "@@POS@@": ptable, "@@CARDS@@": cards, "@@HIST@@": hist, "@@BAND@@": f"{sb.BAND * 100:g}", "@@COST@@": f"{sb.COST * 100:g}",
                 "@@DATA@@": json.dumps(chart, ensure_ascii=False).replace("<", "\\u003c")}.items():
        page = page.replace(k, v)
    SITE.mkdir(exist_ok=True)
    (SITE / "index.html").write_text(page, encoding="utf-8")


PAGE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><title>@@NAME@@</title><style>
:root{color-scheme:light dark;--bg:#fcfcfb;--ink:#0b0b0b;--mut:#52514e;--line:#e1e0d9;--a:#2a78d6;--b:#1baf7a;--hot:#0b0b0b;--hott:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#1a1a19;--ink:#fff;--mut:#c3c2b7;--line:#383835;--a:#3987e5;--b:#199e70;--hot:#fff;--hott:#0b0b0b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,"Malgun Gothic","Apple SD Gothic Neo",sans-serif;word-break:keep-all}
main{max-width:1080px;margin:auto;padding:20px 16px 64px}header{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;border-bottom:1px solid var(--line);padding-bottom:12px;margin-bottom:28px}
h1{font-size:26px;line-height:1.35;margin:0 0 8px}h2{font-size:19px;margin:0 0 10px}p{margin:0 0 12px}a{color:inherit}.mut,small{color:var(--mut)}small{display:block;font-size:13px;font-weight:400}.sample{border:2px solid var(--ink);padding:10px 14px;font-weight:600}
dl{display:grid;grid-template-columns:repeat(4,1fr);margin:24px 0 40px;gap:16px}dt{color:var(--mut);font-size:14px}dd{margin:0;font-size:24px;font-weight:600}
.two{display:grid;grid-template-columns:3fr 2fr;gap:40px}section{margin-bottom:44px;min-width:0}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:8px 0;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}td+td,.r{text-align:right}thead th{font-size:14px;font-weight:500;color:var(--mut)}
.cards{list-style:none;padding:0;margin:0;display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}.card{border:1px solid var(--line);border-radius:8px;padding:14px}.top{display:flex;justify-content:space-between;gap:8px;align-items:baseline}.st{font-size:14px;color:var(--mut);white-space:nowrap}.st.hot{background:var(--hot);color:var(--hott);border-radius:4px;padding:1px 8px;font-weight:600}.j{color:var(--ink);margin-top:2px}
svg{display:block;max-width:100%}.card svg{width:100%;height:auto;margin:10px 0}.p{fill:none;stroke:var(--a);stroke-width:2;stroke-linejoin:round}path.a{fill:none;stroke:var(--mut);stroke-width:1.5;stroke-dasharray:4 3}
.lg{display:flex;gap:20px;font-size:14px}i{display:inline-block;width:14px;height:3px;border-radius:2px;margin-right:8px;vertical-align:middle}i.a{background:var(--a)}i.b{background:var(--b)}#c{position:relative}#c svg{width:100%;touch-action:pan-y}#c text{font-size:12px;fill:var(--mut)}
#tip{position:absolute;top:4px;display:none;pointer-events:none;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px 12px;font-size:13px;white-space:nowrap}ul.w{padding-left:20px;margin:0}ul.w li{margin-bottom:8px}
@media(max-width:760px){dl{grid-template-columns:1fr 1fr}.two{grid-template-columns:1fr;gap:0}}
</style></head><body><main><header><b>@@NAME@@</b><span class="mut">미국 장 마감 @@DATE@@ 기준 · 가상 자금</span></header>@@SAMPLE@@
<h1>@@HEAD@@</h1><p>@@SUB@@</p>
<dl><div><dt>모의 계좌</dt><dd>@@NOW@@</dd></div><div><dt>시작 후 수익률</dt><dd>@@RET@@</dd></div><div><dt>보유 종목</dt><dd>@@HELD@@</dd></div><div><dt>판 횟수</dt><dd>@@DEALS@@</dd></div></dl>
<div class="two"><section><h2>운용팀: 모의 계좌 성적</h2>@@CHART@@</section><section><h2>보유 현황</h2>@@POS@@</section></div>
<div class="two"><section><h2>리스크팀: 오늘의 경고</h2><ul class="w">@@WARN@@</ul></section><section><h2>기록실: 바뀐 신호</h2>@@HIST@@</section></div>
<section><h2>리서치팀: 종목별 신호</h2><p><a href="research.html">규칙 대회 결과 보기</a></p><p class="mut">종가가 200일 평균보다 @@BAND@@% 넘게 오르면 매수, @@BAND@@% 넘게 내리면 매도. 점선이 200일 평균입니다.</p><ul class="cards">@@CARDS@@</ul></section>
<p class="mut">실제 주문은 나가지 않습니다. 거래마다 비용 @@COST@@%를 뺐고 배당·환율·세금은 넣지 않았습니다. 정해진 규칙의 계산 결과이며 투자 추천이 아닙니다.</p></main><script>
const D=@@DATA@@,box=document.getElementById("c");if(box){const N="http://www.w3.org/2000/svg",f=v=>"$"+v.toLocaleString(),tip=document.createElement("div");tip.id="tip";
const draw=()=>{const W=Math.max(300,box.clientWidth),H=260,L=64,R=10,T=12,B=26,all=D.s.flatMap(s=>s[1]),a=Math.min(...all),b=Math.max(...all),q=(b-a)*.08||100,lo=a-q,hi=b+q,n=D.d.length,x=i=>L+(W-L-R)*i/(n-1),y=v=>T+(H-T-B)*(1-(v-lo)/(hi-lo));
const s=document.createElementNS(N,"svg"),el=(t,o,x)=>{const e=document.createElementNS(N,t);for(const k in o)e.setAttribute(k,o[k]);if(x)e.textContent=x;s.append(e);return e};s.setAttribute("viewBox",`0 0 ${W} ${H}`);s.setAttribute("role","img");s.setAttribute("aria-label","모의 계좌와 그냥 보유의 금액 변화");
const st=[1,2,5].flatMap(m=>[1,10,100,1e3,1e4].map(p=>m*p)).sort((a,b)=>a-b).find(v=>(hi-lo)/v<=5)||5e4;for(let v=Math.ceil(lo/st)*st;v<hi;v+=st){el("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:"var(--line)"});el("text",{x:L-8,y:y(v)+4,"text-anchor":"end"},f(v))}
el("text",{x:L,y:H-6},D.d[0]);el("text",{x:W-R,y:H-6,"text-anchor":"end"},D.d[n-1]);D.s.forEach((z,j)=>el("path",{d:z[1].map((v,i)=>(i?"L":"M")+x(i).toFixed(1)+" "+y(v).toFixed(1)).join(""),fill:"none",stroke:j?"var(--b)":"var(--a)","stroke-width":2,"stroke-linejoin":"round"}));
const c=el("line",{y1:T,y2:H-B,stroke:"var(--mut)",visibility:"hidden"});box.replaceChildren(s,tip);
s.onpointermove=e=>{const r=s.getBoundingClientRect(),i=Math.max(0,Math.min(n-1,Math.round(((e.clientX-r.left)*W/r.width-L)/(W-L-R)*(n-1))));c.setAttribute("x1",x(i));c.setAttribute("x2",x(i));c.setAttribute("visibility","visible");tip.replaceChildren(D.d[i],...D.s.map((z,j)=>{const p=document.createElement("div"),k=document.createElement("i"),b=document.createElement("b");k.className=j?"b":"a";b.textContent=f(z[1][i]);p.append(k,b," "+z[0]);return p}));tip.style.display="block";const w=tip.offsetWidth,p=x(i)*r.width/W;tip.style.left=(p+w+14>r.width?Math.max(0,p-w-10):p+10)+"px"};
s.onpointerleave=()=>{tip.style.display="none";c.setAttribute("visibility","hidden")}};draw();addEventListener("resize",draw)}
</script></body></html>"""


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    DATA.mkdir(exist_ok=True)
    sb.LOG = DATA / "signals_log.csv"
    print("1) 시세 받기")
    data = sb.fetch(sb.STOCKS)
    got = sum(bool(b) for b in data.values())
    if got < len(data) / 2:
        raise SystemExit(f"[중단] {len(data)}종목 중 {got}종목만 받았습니다. 화면을 바꾸지 않고 다음에 다시 시도합니다.")
    known = DATA / "known.json"                   # 전에 받았던 종목이 빠지면 모의 계좌 금액이 틀어지므로 갱신하지 않는다
    before = set(json.loads(known.read_text(encoding="utf-8"))) if known.exists() else set()
    lost = [f"{sb.STOCKS[t]}({t})" for t in data if t in before and not data[t]]
    if lost:
        raise SystemExit(f"[중단] 전에 받던 시세를 못 받았습니다: {', '.join(lost)}. 며칠 계속되면 상장폐지·티커 변경인지 확인하세요.")
    known.write_text(json.dumps(sorted(t for t in data if data[t])), encoding="utf-8")
    print("2) 신호 계산과 모의 계좌")
    results = {t: sb.analyse(b) for t, b in data.items()}
    after = start_after(data)
    paper = run_paper(data, after)
    sb.save_log(results)
    build(results, data, paper, sb.correlation(data), after)
    print("3) 규칙 대회 (한 달에 한 번)")
    try:
        import research
        research.monthly(data, DATA, SITE / "research.html")
    except Exception as err:                      # 대회가 실패해도 매일 화면은 나와야 한다
        print(f"   이번에는 건너뜀: {type(err).__name__}: {err}")
        (SITE / "research.html").write_text("<!DOCTYPE html><meta charset='utf-8'><p>규칙 대회 결과가 아직 없습니다. <a href='index.html'>돌아가기</a></p>", encoding="utf-8")
    total = paper["mine"][-1] if paper["mine"] else PAPER
    print(f"4) 완료: 모의 계좌 {money(total)}, 보유 {sum(p['held'] for p in paper['pos'])}종목, 화면 site/index.html")


if __name__ == "__main__":
    main()
