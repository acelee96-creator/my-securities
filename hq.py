#!/usr/bin/env python3
"""나만의 증권사 4.0  (가상 자금 전용 · 주문 기능 없음)

  python3 hq.py     시세 받기 → 신호 계산 → 가상 계좌 네 개 운용 → site/index.html 만들기

같은 폴더에 stock_lab.py, signal_board.py, research.py, kr.py, kr_test.py 가 있어야 합니다. 관심 종목은 signal_board.py 의 STOCKS 에서 바꿉니다.
가상 계좌는 처음 실행한 날의 다음 거래일부터 시작하고, 시작일은 data/start.json 에 적어 둡니다.
"""
import csv
import html
import json
import pathlib
import sys

import research as rs
import signal_board as sb
import stock_lab as lab

# ------------------------------ 설정 ------------------------------
COMPANY = "나만의 증권사"      # 사옥 간판 이름
MARKET = {"^GSPC": "S&P500", "BTC-USD": "비트코인", "KRW=X": "달러/원"}
PAPER = 100_000_000         # 가상 계좌 시작 금액(원)
TARGET = 500_000_000        # 목표 금액(원)
WARN_DROP = 0.20            # 가상 계좌가 최고점보다 이만큼 빠지면 경고
WARN_CORR = 0.50            # 종목들이 이만큼 같이 움직이면 경고
# ------------------------------------------------------------------
HERE = pathlib.Path(__file__).resolve().parent
DATA, SITE = HERE / "data", HERE / "site"


def start_after(data):
    """가상 계좌가 시작되는 기준일(이 날짜 다음 거래일부터). 처음 한 번만 정한다."""
    path = DATA / "start.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))["after"]
    after = max(b[-1][0] for b in data.values() if b)
    DATA.mkdir(exist_ok=True)
    path.write_text(json.dumps({"after": after}), encoding="utf-8")
    return after


def alerts(results, data, accts, corr):
    out = []
    if corr[0] is not None and corr[0] >= WARN_CORR:
        out.append(f"종목들이 서로 비슷하게 움직입니다(함께 움직이는 정도 {corr[0]:.2f}, 1이 최대). 떨어질 때 한꺼번에 떨어질 수 있습니다.")
    for a in accts:
        if a["v"] and a["v"][-1] / max([1.0] + a["v"]) - 1 <= -WARN_DROP:
            out.append(f"'{a['name']}' 계좌가 최고점보다 {(1 - a['v'][-1] / max([1.0] + a['v'])) * 100:.0f}% 줄었습니다.")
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
def won(v):
    """원 단위 금액을 '1억 2,345만원' 꼴로."""
    m = round(v / 10_000)
    return f"{m // 10000}억 {m % 10000:,}만원" if m >= 10000 and m % 10000 else f"{m // 10000}억원" if m >= 10000 else f"{m:,}만원"


def goal_table(res):
    """1억이 5억이 된 비율: 부진했던 종목 / 내 종목."""
    rows = [r for r in (res or {}).get("rows", []) if r.get("goal")]
    if not rows:
        return "<p class='mut'>규칙 대회를 다시 계산하면 나옵니다.</p>"
    p = lambda v: f"{v * 100:.0f}%"
    out = ""
    for r in rows:
        cells = ""
        for y in ("10", "20"):
            for g in (r["goal"][y][1], r["goal"][y][0]):
                cells += f"<td class='r'>{p(g['hit'])}<small>가운데 {won(g['mid'] * PAPER)}<br>최악 {won(g['low'] * PAPER)}</small></td>" if g else "<td class='r'>-</td>"
        out += f"<tr><th scope='row'>{html.escape(r['name'])}</th>{cells}</tr>"
    return ("<div class='s'><table class='g'><thead><tr><th scope='col' rowspan='2'>규칙</th><th scope='colgroup' colspan='2' class='r'>10년 안에 5억</th><th scope='colgroup' colspan='2' class='r'>20년 안에 5억</th></tr>"
            "<tr><th scope='col' class='r'>부진했던 종목</th><th scope='col' class='r'>내 종목</th><th scope='col' class='r'>부진했던 종목</th><th scope='col' class='r'>내 종목</th></tr></thead><tbody>" + out + "</tbody></table></div>")


def drawdown(v):
    """최고점(시작 금액 포함)에서 가장 많이 빠진 폭."""
    peak, low = 1.0, 0.0
    for x in v:
        peak = max(peak, x)
        low = min(low, x / peak - 1)
    return low


def board(market):
    """1층 로비 전광판: 종가, 전날 대비, 최근 1년 최고가 대비."""
    out = ""
    for t, name in MARKET.items():
        c = [x[2] for x in market.get(t, [])]
        if len(c) < 260:
            continue
        day, top = c[-1] / c[-2] - 1, c[-1] / max(c[-260:]) - 1
        unit = "원" if t == "KRW=X" else ""
        out += (f"<li><span>{html.escape(name)}</span><b>{'$' if t == 'BTC-USD' else ''}{c[-1]:,.0f}{unit}</b>"
                f"<em class='{'up' if day >= 0 else 'down'}'>{'▲' if day >= 0 else '▼'} {abs(day) * 100:.1f}%</em><small>1년 최고보다 {abs(top) * 100:.0f}% 낮음</small></li>")
    return f"<ul class='ticker' aria-label='주요 시세'>{out}</ul>" if out else ""


def build(results, data, accts, corr, after, res, market=None, sample="", node=None):
    e = html.escape
    pct = lambda v: f"{v * 100:+.1f}%"
    tone = lambda v: "up" if v > 0.00005 else "down" if v < -0.00005 else ""
    newest = max(b[-1][0] for b in data.values() if b)
    days = len(accts[0]["days"])
    best = max(accts, key=lambda a: a["v"][-1]) if days else None
    warns = alerts(results, data, accts, corr)
    changed = history()
    signals = [f"{sb.STOCKS[t]} {r['state'][:2]}" for t, r in results.items() if "신호" in r["state"]]
    holding = sum(r["state"] in ("보유 구간", "매수 신호") for r in results.values())
    rules = [r for r in (res or {}).get("rows", []) if r["verdict"] != "기준"]
    passed = sum(r["verdict"] == "합격" for r in rules)

    # 사옥: 층, 팀, 하는 일, 오늘 보고, 창문(켜짐 여부와 설명)
    floors = [
        ("6", "대표실", "최종 결정", f"확인할 신호 {len(signals)}건: {', '.join(signals)}" if signals else "오늘 결정할 일이 없습니다.", [(True, "대표실")] * 3),
        ("5", "전략연구소", "매매 규칙 시험", f"규칙 {len(rules)}개 중 합격 {passed}개." if rules else "규칙 시험 결과를 기다리는 중.", [(r["verdict"] == "합격", f"{r['name']}: {r['verdict']}") for r in rules] or [(False, "대기")] * 10),
        ("4", "운용팀", "가상 1억 계좌 4개", f"{days}일째, 선두는 {best['name']} {won(best['v'][-1] * PAPER)}." if days else "다음 미국 장에서 네 계좌가 함께 출발합니다.",
         [(bool(days) and a["v"][-1] >= 1, f"{a['name']}: {'원금 이상' if days and a['v'][-1] >= 1 else '원금 아래' if days else '출발 전'}") for a in accts]),
        ("3", "리서치팀", "종목 신호", f"{len(results)}종목 중 {holding}종목이 보유 구간입니다.", [(r["state"] in ("보유 구간", "매수 신호"), f"{sb.STOCKS[t]}: {r['state']}") for t, r in results.items()]),
        ("2", "리스크관리팀", "경고와 제동", f"경고 {len(warns)}건이 있습니다." if warns else "경고가 없습니다.", [("alarm", w) for w in warns] or [(False, "경고 없음")] * 3),
        ("1", "기록실", "신호 변경 기록", f"최근 바뀐 신호: {changed[0][1]} {changed[0][3]}." if changed else "기록을 쌓기 시작했습니다.", [(bool(changed), "기록")] * 2),
    ]
    if node:
        t = node["market"]["top"]
        floors.append(("B1", "노드 연구실", "국내 종목 고르기와 가상 계좌", f"{node['day']} 종가 {len(node['rows']):,}종목. 시장 위험 {t['score']:g}점, {t['name']}." + (f" 국내 가상 계좌 {node['acct']['now']:,}원." if node.get("acct") else ""), [(t["score"] <= 60, f"시장 천장 위험 {t['name']}"), (node["score"]["ok"], "과거 성적이 시장을 이김")]))
    tower = ""
    for n, team, job, report, wins in floors:
        w = "".join(f"<i class='{'alarm' if on == 'alarm' else 'on' if on else ''}' title='{e(tip)}'></i>" for on, tip in wins)
        tower += f"<li><a href='{'node.html' if n == 'B1' else '#f' + n}'><span class='no'>{n if n == 'B1' else n + 'F'}</span><span class='team'><b>{team}</b><small>{job}</small></span><span class='say'>{e(report)}</span><span class='win' aria-hidden='true'>{w}</span></a></li>"

    arow = ""
    for k, a in enumerate(accts):
        v = a["v"][-1] if days else 1.0
        arow += (f"<li><div class='name'><i class='c{k}'></i>{e(a['name'])}</div><strong>{won(v * PAPER)}</strong><em class='{tone(v - 1)}'>{pct(v - 1) if days else '출발 전'}</em>"
                 f"<div class='bar' role='img' aria-label='목표 5억의 {v * PAPER / TARGET * 100:.0f}%'><span style='width:{min(100, v * PAPER / TARGET * 100):.1f}%'></span></div>"
                 f"<dl><div><dt>목표 5억까지</dt><dd>{v * PAPER / TARGET * 100:.0f}%</dd></div><div><dt>최대 손실</dt><dd>{f'{drawdown(a["v"]) * 100:.1f}%' if days else '-'}</dd></div>"
                 f"<div><dt>{'주식 비중' if days else '출발 비중'}</dt><dd>{(a['stock'] if days else a['next']) * 100:.0f}%</dd></div></dl><small>{e(a['desc'])}</small></li>")
    chart = {"d": accts[0]["days"], "s": [[a["name"], [round(v * PAPER / 10_000) for v in a["v"]]] for a in accts]}
    graph = ("<div class='lg'>" + "".join(f"<span><i class='c{k}'></i>{e(a['name'])}</span>" for k, a in enumerate(accts)) + "</div><div id='c'></div>") if days > 1 else "<p class='empty'>이틀 치 기록이 쌓이면 여기에 네 계좌의 경주 그래프가 나옵니다.</p>"

    rank = {"매수 신호": 0, "매도 신호": 1, "보유 구간": 2, "관망": 3, "판단 불가": 4}
    cls = {"매수 신호": "buy", "매도 신호": "sell", "보유 구간": "own"}
    cards = ""
    for t, r in sorted(results.items(), key=lambda x: (rank[x[1]["state"]], x[0])):
        price = f"${r['close']:,.2f}" if "close" in r else "-"
        past = f"과거 {r['years']:.0f}년, 신호대로 {r['mine']['final'] / lab.SEED:,.1f}배 · 그냥 보유 {r['hold']['final'] / lab.SEED:,.1f}배" if "hold" in r else "과거 시험을 하기에 자료가 짧음"
        cards += (f"<li class='{cls.get(r['state'], '')}'><div class='top'><b>{e(sb.STOCKS[t])}</b><span class='tag'>{r['state']}</span></div><div class='px'>{price}<small>{t} · {e(r['why'])}</small></div>"
                  f"{sb.spark(data[t])}<small>{past}</small><small class='j'>{e(r['verdict'])}</small></li>")
    verdicts = "".join(f"<li class='{'pass' if r['verdict'] != '탈락' else ''}'><b>{e(r['name'])}</b><span>{r['verdict']}</span><small>네 시험 중 {sum(r['checks'])}개 통과</small></li>" for r in sorted(rules, key=lambda r: -sum(r["checks"])))
    hist = "".join(f"<tr><td>{d}</td><th scope='row'>{e(n)}</th><td>{x} → <b>{y}</b></td></tr>" for d, n, x, y in changed)
    page = PAGE
    for k, v in {"@@B1@@": "지하 1층을 누르면 노드 연구실로 갑니다." if node else "", "@@NAME@@": e(COMPANY), "@@DATE@@": newest, "@@SAMPLE@@": f"<p class='sample'>{e(sample)}</p>" if sample else "", "@@TOWER@@": tower, "@@BOARD@@": board(market or {}),
                 "@@AROW@@": arow, "@@CHART@@": graph, "@@CARDS@@": cards, "@@GOAL@@": goal_table(res), "@@VERD@@": f"<ul class='verd'>{verdicts}</ul>" if verdicts else "",
                 "@@LINES@@": "".join(f"<li>{e(r)}</li>" for r in ([f"신호 확인: {x}" for x in signals] or ["새 매수·매도 신호가 없습니다."])),
                 "@@WARN@@": "".join(f"<li>{e(w)}</li>" for w in warns) or "<li class='calm'>지금은 경고가 없습니다.</li>",
                 "@@HIST@@": f"<table><tbody>{hist}</tbody></table>" if hist else "<p class='empty'>아직 바뀐 신호가 없습니다. 바뀌는 날부터 한 줄씩 쌓입니다.</p>",
                 "@@BAND@@": f"{sb.BAND * 100:g}", "@@COST@@": f"{sb.COST * 100:g}", "@@DATA@@": json.dumps(chart, ensure_ascii=False).replace("<", "\\u003c")}.items():
        page = page.replace(k, v)
    SITE.mkdir(exist_ok=True)
    (SITE / "index.html").write_text(page, encoding="utf-8")


PAGE = """<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex"><meta name="theme-color" content="#13213a"><title>@@NAME@@</title>
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Do+Hyeon&family=IBM+Plex+Sans+KR:wght@400;500;600;700&display=swap"><style>
:root{color-scheme:light;--night:#13213a;--wall:#1d3154;--edge:#31486f;--glow:#ffd166;--paper:#f3f5f8;--card:#fff;--ink:#14202f;--mut:#56637a;--line:#d8dee8;--up:#c9302c;--down:#1f5fc4;--c0:#2a78d6;--c1:#1baf7a;--c2:#eda100;--c3:#008300}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.6 "IBM Plex Sans KR","Malgun Gothic",system-ui,sans-serif;word-break:keep-all}ul{list-style:none;margin:0;padding:0}a{color:inherit}small{display:block;font-size:13px;color:var(--mut)}em{font-style:normal}p{margin:0 0 12px}.up{color:var(--up)}.down{color:var(--down)}
.in{max-width:1120px;margin:auto;padding:0 20px}
header{background:var(--night);color:#fff;padding:28px 0 0}.meta{display:flex;justify-content:space-between;gap:8px 20px;flex-wrap:wrap;color:#b9c5da;font-size:14px;margin-bottom:24px}.sample{background:var(--glow);color:var(--ink);padding:10px 14px;font-weight:600}
.sign{letter-spacing:.02em;font:400 clamp(38px,8vw,68px)/1 "Do Hyeon","Malgun Gothic",sans-serif;color:var(--glow);margin:0;text-align:center;padding:0 12px 14px}
.tower{background:var(--wall);border:1px solid var(--edge);border-bottom:0;max-width:960px;margin:auto}.tower li+li{border-top:1px solid var(--edge)}.tower a{display:grid;grid-template-columns:56px 150px 1fr auto;gap:16px;align-items:center;padding:13px 20px;text-decoration:none}.tower a:hover{background:#274069}.tower a:focus-visible{outline:3px solid var(--glow);outline-offset:-3px}
.no{font:400 26px/1 "Do Hyeon",sans-serif;color:#9fb0cd}.team b{display:block;font-size:17px;line-height:1.3}.team small{color:#9fb0cd}.say{color:#e6ecf6}.win{display:flex;flex-wrap:wrap;gap:5px;justify-content:flex-end;width:154px}.win i{width:15px;height:21px;background:#0e1a30;border:1px solid #3d557f}.win .on{background:var(--glow);border-color:var(--glow)}.win .alarm{background:#ff6b5e;border-color:#ff6b5e}
.street{background:#0c1628;color:#b9c5da;font-size:13px;padding:10px 0;text-align:center}
.ticker{display:grid;grid-template-columns:repeat(3,1fr);background:var(--card);border:1px solid var(--line)}.ticker li{padding:14px 18px;display:grid;grid-template-columns:auto 1fr;gap:0 10px;align-items:baseline}.ticker li+li{border-left:1px solid var(--line)}.ticker span{grid-column:1/-1;color:var(--mut);font-size:14px}.ticker b{font-size:22px;font-variant-numeric:tabular-nums}.ticker small{grid-column:1/-1}
main.in{padding-top:28px;padding-bottom:64px}section{padding-top:52px;scroll-margin-top:0}.h{display:flex;align-items:baseline;gap:12px;border-bottom:3px solid var(--night);padding-bottom:8px;margin-bottom:18px}.h span{font:400 30px/1 "Do Hyeon",sans-serif;color:var(--night)}h2{font-size:23px;line-height:1.3;margin:0}.h p{margin:0 0 0 auto;color:var(--mut);font-size:14px;text-align:right}h3{font-size:17px;margin:28px 0 8px}.empty{background:#e9edf3;padding:18px;color:var(--mut)}
.todo li{font-size:19px;font-weight:600}
.acc{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-bottom:20px}.acc>li{background:var(--card);border:1px solid var(--line);padding:18px}.acc .name{font-weight:600}.acc strong{display:block;font-size:22px;line-height:1.35;font-variant-numeric:tabular-nums;margin-top:6px}.acc em{font-weight:600}.bar{height:8px;background:#e3e8f0;margin:12px 0}.bar span{display:block;height:100%;background:var(--night)}.acc dl{margin:0 0 10px;font-size:14px}.acc dl div{display:flex;justify-content:space-between}.acc dt{color:var(--mut)}.acc dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
i.c0,i.c1,i.c2,i.c3{display:inline-block;width:14px;height:4px;margin-right:8px;vertical-align:middle}i.c0{background:var(--c0)}i.c1{background:var(--c1)}i.c2{background:var(--c2)}i.c3{background:var(--c3)}.lg{display:flex;flex-wrap:wrap;gap:4px 20px;font-size:14px}#c{position:relative}svg{display:block;max-width:100%}#c svg{width:100%;touch-action:pan-y}#c text{font-size:12px;fill:var(--mut)}#tip{position:absolute;top:4px;display:none;pointer-events:none;background:var(--card);border:1px solid var(--line);padding:8px 12px;font-size:13px;white-space:nowrap}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px}.cards>li{background:var(--card);border:1px solid var(--line);padding:16px}.cards>.own,.cards>.buy{background:#fff8e4;border-color:#e8cf8a}.cards>.sell{border-color:var(--down)}.top{display:flex;justify-content:space-between;align-items:baseline;gap:8px}.top b{font-size:17px}.tag{font-size:13px;font-weight:600;color:var(--mut);white-space:nowrap}.own .tag{color:#7a5600}.buy .tag{color:var(--up)}.sell .tag{color:var(--down)}.px{font-size:20px;font-weight:600;font-variant-numeric:tabular-nums}.px small{font-weight:400}.cards svg{width:100%;height:auto;margin:10px 0}.p{fill:none;stroke:var(--c0);stroke-width:2;stroke-linejoin:round}path.a{fill:none;stroke:var(--mut);stroke-width:1.5;stroke-dasharray:4 3}.j{color:var(--ink);font-weight:500}
.verd{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:10px;margin-bottom:8px}.verd li{border:1px solid var(--line);background:var(--card);padding:12px 14px;display:grid;grid-template-columns:1fr auto}.verd span{color:var(--mut);font-weight:600}.verd .pass{background:#fff8e4}.verd small{grid-column:1/-1}
.s{overflow-x:auto;background:var(--card);border:1px solid var(--line)}.s table{min-width:620px}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:10px 14px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}tr:last-child>*{border-bottom:0}.r{text-align:right}thead th{font-size:14px;font-weight:500;color:var(--mut)}
.alarm-list li{background:#fff;border:1px solid #e9b5b0;padding:14px 16px 14px 46px;margin-bottom:10px;position:relative}.alarm-list li::before{content:"";position:absolute;left:16px;top:17px;width:13px;height:18px;background:#e2574c}.alarm-list .calm{border-color:var(--line)}.alarm-list .calm::before{background:#c9d2df}#f1 td:first-child{white-space:nowrap}#f1 table{background:var(--card);border:1px solid var(--line)}
footer{background:var(--night);color:#b9c5da;font-size:14px;padding:24px 0}footer p{margin:0}
@media(max-width:860px){.acc{grid-template-columns:1fr 1fr}.tower a{grid-template-columns:44px 1fr auto;gap:4px 12px;padding:12px 14px}.say{grid-column:2/-1;grid-row:2}.win{width:114px}}
@media(max-width:480px){.ticker li{padding:10px}.ticker b{font-size:16px;grid-column:1/-1}.ticker em{grid-column:1/-1;font-size:14px}.acc,.cards,.verd{grid-template-columns:1fr 1fr;gap:8px}.acc>li,.cards>li{padding:12px;min-width:0}.acc strong{font-size:18px}.acc>li>small,.cards>li>small:not(.j){display:none}.cards .top{flex-wrap:wrap;gap:0 8px}.px{font-size:17px}th,td{padding:10px 8px}.h{flex-wrap:wrap}.h p{margin:0;width:100%;text-align:left}.in{padding:0 14px}.tower{margin:0}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
</style></head><body><header><div class="in"><div class="meta"><span>미국 장 마감 @@DATE@@ 기준 아침 보고</span><span>가상 자금 · 실제 주문 없음</span></div>@@SAMPLE@@<h1 class="sign">@@NAME@@</h1><ul class="tower">@@TOWER@@</ul></div><div class="street"><div class="in">불 켜진 창: 3층은 보유 구간 종목, 4층은 원금 이상인 계좌, 5층은 합격한 규칙. 2층 빨간 창은 경고입니다. @@B1@@</div></div></header>
<main class="in">@@BOARD@@
<section id="f6"><div class="h"><span>6F</span><h2>대표실</h2><p>최종 결정은 대표가 합니다</p></div><ul class="todo">@@LINES@@</ul></section>
<section id="f5"><div class="h"><span>5F</span><h2>전략연구소</h2><p>합격해야 실제 투자 후보가 됩니다</p></div>@@VERD@@<p><a href="research.html">시험 성적표 전체 보기</a></p><h3>과거라면 1억이 5억이 됐을까</h3><p>매달 첫 거래일마다 1억으로 시작했다고 치고, 기간 안에 한 번이라도 5억에 닿은 비율입니다. 내 종목은 성공한 뒤에 골랐으니 <b>부진했던 종목 쪽을 먼저 보세요.</b></p>@@GOAL@@</section>
<section id="f4"><div class="h"><span>4F</span><h2>운용팀</h2><p>가상 1억원 계좌 4개의 경주</p></div><ul class="acc">@@AROW@@</ul>@@CHART@@</section>
<section id="f3"><div class="h"><span>3F</span><h2>리서치팀</h2><p>200일 평균보다 @@BAND@@% 위면 매수, @@BAND@@% 아래면 매도 (점선이 200일 평균)</p></div><ul class="cards">@@CARDS@@</ul></section>
<section id="f2"><div class="h"><span>2F</span><h2>리스크관리팀</h2><p>크게 잃지 않기 위한 경고</p></div><ul class="alarm-list">@@WARN@@</ul></section>
<section id="f1"><div class="h"><span>1F</span><h2>기록실</h2><p>신호가 바뀐 날의 기록</p></div>@@HIST@@</section></main>
<footer><div class="in"><p>혼자 쓰는 투자 연습용 화면입니다. 실제 증권회사가 아니며 주문은 나가지 않습니다. 거래마다 비용 @@COST@@%를 뺐고 배당·세금은 넣지 않았으며, 환율이 그대로라고 보고 원화로 나타냈습니다. 정해진 규칙의 계산 결과이며 투자 추천이 아닙니다.</p></div></footer><script>
const D=@@DATA@@,box=document.getElementById("c");if(box){const N="http://www.w3.org/2000/svg",f=v=>v>=10000?Math.floor(v/10000)+"억"+(v%10000?" "+(v%10000).toLocaleString()+"만":""):v.toLocaleString()+"만",tip=document.createElement("div");tip.id="tip";
const draw=()=>{const W=Math.max(300,box.clientWidth),H=260,L=84,R=10,T=12,B=26,all=D.s.flatMap(s=>s[1]),a=Math.min(...all),b=Math.max(...all),q=(b-a)*.08||100,lo=a-q,hi=b+q,n=D.d.length,x=i=>L+(W-L-R)*i/(n-1),y=v=>T+(H-T-B)*(1-(v-lo)/(hi-lo));
const s=document.createElementNS(N,"svg"),el=(t,o,x)=>{const e=document.createElementNS(N,t);for(const k in o)e.setAttribute(k,o[k]);if(x)e.textContent=x;s.append(e);return e};s.setAttribute("viewBox",`0 0 ${W} ${H}`);s.setAttribute("role","img");s.setAttribute("aria-label","가상 계좌 네 개의 금액 변화");
const st=[1,2,5].flatMap(m=>[1,10,100,1e3,1e4,1e5].map(p=>m*p)).sort((a,b)=>a-b).find(v=>(hi-lo)/v<=5)||5e4;for(let v=Math.ceil(lo/st)*st;v<hi;v+=st){el("line",{x1:L,x2:W-R,y1:y(v),y2:y(v),stroke:"var(--line)"});el("text",{x:L-8,y:y(v)+4,"text-anchor":"end"},f(v))}
el("text",{x:L,y:H-6},D.d[0]);el("text",{x:W-R,y:H-6,"text-anchor":"end"},D.d[n-1]);D.s.forEach((z,j)=>el("path",{d:z[1].map((v,i)=>(i?"L":"M")+x(i).toFixed(1)+" "+y(v).toFixed(1)).join(""),fill:"none",stroke:`var(--c${j})`,"stroke-width":2,"stroke-linejoin":"round"}));
const c=el("line",{y1:T,y2:H-B,stroke:"var(--mut)",visibility:"hidden"});box.replaceChildren(s,tip);
s.onpointermove=e=>{const r=s.getBoundingClientRect(),i=Math.max(0,Math.min(n-1,Math.round(((e.clientX-r.left)*W/r.width-L)/(W-L-R)*(n-1))));c.setAttribute("x1",x(i));c.setAttribute("x2",x(i));c.setAttribute("visibility","visible");tip.replaceChildren(D.d[i],...D.s.map((z,j)=>{const p=document.createElement("div"),k=document.createElement("i"),b=document.createElement("b");k.className="c"+j;b.textContent=f(z[1][i]);p.append(k,b," "+z[0]);return p}));tip.style.display="block";const w=tip.offsetWidth,p=x(i)*r.width/W;tip.style.left=(p+w+14>r.width?Math.max(0,p-w-10):p+10)+"px"};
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
    known = DATA / "known.json"                   # 전에 받았던 종목이 빠지면 가상 계좌 금액이 틀어지므로 갱신하지 않는다
    before = set(json.loads(known.read_text(encoding="utf-8"))) if known.exists() else set()
    lost = [f"{sb.STOCKS[t]}({t})" for t in data if t in before and not data[t]]
    if lost:
        raise SystemExit(f"[중단] 전에 받던 시세를 못 받았습니다: {', '.join(lost)}. 며칠 계속되면 상장폐지·티커 변경인지 확인하세요.")
    known.write_text(json.dumps(sorted(t for t in data if data[t])), encoding="utf-8")
    print("2) 신호 계산과 가상 계좌")
    results = {t: sb.analyse(b) for t, b in data.items()}
    after = start_after(data)
    accts = rs.accounts(data, after)
    sb.save_log(results)
    print("3) 규칙 대회 (한 달에 한 번)")
    res = None
    try:
        res = rs.monthly(data, DATA, SITE / "research.html")
    except Exception as err:                      # 대회가 실패해도 매일 화면은 나와야 한다
        print(f"   이번에는 건너뜀: {type(err).__name__}: {err}")
        (SITE / "research.html").write_text("<!DOCTYPE html><meta charset='utf-8'><p>규칙 대회 결과가 아직 없습니다. <a href='index.html'>돌아가기</a></p>", encoding="utf-8")
    try:
        market = sb.fetch(MARKET)
    except Exception:
        market = {}
    print("4) 노드 연구실 (국내 전 종목)")
    node = None
    try:
        import kr
        root = kr.get_cache()
        node = kr.make(root)
        kr.write(node)
        try:
            import kr_test
            node["test"] = kr_test.main(root)
            kr.write(node)
        except Exception as err:                  # 시험이 안 되면 다음 실행 때 다시 해 본다
            print(f"   지난 시험 건너뜀: {type(err).__name__}: {str(err)[:200]}")
    except Exception as err:                      # 국내 시세를 못 받아도 사옥 화면은 나와야 한다
        node = None
        print(f"   이번에는 건너뜀: {type(err).__name__}: {str(err)[:200]}")
    build(results, data, accts, sb.correlation(data), after, res, market, node=node)
    print("5) 완료: " + ", ".join(f"{a['name']} {won((a['v'][-1] if a['v'] else 1) * PAPER)}" for a in accts))


if __name__ == "__main__":
    main()
