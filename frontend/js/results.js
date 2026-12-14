import { api, $, esc, inr, num, pct, cls, makeChart, timeStr } from "./ui.js";

// Live paper results: hybrid desk vs algorithmic desk vs your manual trades (proposal H1, live).
export async function renderResults(view) {
  const names = { hybrid: "Hybrid desk (LLM + algos)", algo: "Algorithmic desk", manual: "Your manual trades" };
  const colors = { hybrid: "#9d6cff", algo: "#22c79a", manual: "#f5b942" };
  const accts = Object.fromEntries(await Promise.all(Object.keys(names).map(async (n) => [n, await api(`/api/account/${n}`)])));
  view.innerHTML = `
    <div class="accgrid">${Object.entries(accts).map(([n, a]) => `<div class="panel panel-b">
      <div class="kv"><b style="color:${colors[n]}">${names[n]}</b><button class="btn small admin-only" data-reset="${n}">Reset</button></div>
      <div style="font-size:24px;font-weight:800" class="mono ${cls(a.equity - a.starting_capital)}">${inr(a.equity)}</div>
      <div class="kv">Return<b class="${cls(a.return_pct)}">${pct(a.return_pct)}</b></div>
      <div class="kv">Closed trades<b>${a.wins + a.losses} (${a.wins}W / ${a.losses}L)</b></div>
      <div class="kv">Win rate<b>${a.wins + a.losses ? Math.round((a.wins / (a.wins + a.losses)) * 100) + "%" : "—"}</b></div>
      <div class="kv">Open positions<b>${a.positions.length}</b></div>
      <div class="kv">Drawdown from peak<b class="${cls(a.drawdown_pct)}">${pct(a.drawdown_pct)}</b></div>
      <div class="kv">Costs paid<b>${inr(a.costs_paid)}</b></div></div>`).join("")}</div>
    <div class="panel" style="margin-top:12px"><div class="panel-h">Equity, all paper accounts <span class="sub">starting capital ${inr(accts.manual.starting_capital)} each</span></div><div id="cmp" style="height:340px"></div></div>
    <div class="panel" style="margin-top:12px"><div class="panel-h">Recent closed trades</div><div class="panel-b" style="max-height:360px;overflow:auto">
      <table class="t"><tr><th>Account</th><th>Closed</th><th>Market</th><th>Side</th><th>P&L</th><th>Return</th><th>Reason</th></tr>
      ${Object.entries(accts).flatMap(([n, a]) => a.history.map((x) => ({ n, ...x }))).sort((a, b) => b.closed_at - a.closed_at).slice(0, 80)
        .map((x) => `<tr><td style="color:${colors[x.n]}">${x.n}</td><td>${timeStr(x.closed_at)}</td><td>${x.market}</td><td>${x.side}</td><td class="${cls(x.pnl_inr)}">${inr(x.pnl_inr)}</td><td class="${cls(x.return_pct)}">${pct(x.return_pct)}</td><td>${esc(x.reason)}</td></tr>`).join("") || `<tr><td colspan="7" class="empty">No closed trades yet.</td></tr>`}
      </table></div></div>
    <p class="muted">A few days of paper trading is a live functional test, not evidence of performance; the backtests on the Strategies page carry the statistical weight (proposal §4.6).</p>`;
  const chart = makeChart($("#cmp"));
  Object.entries(accts).forEach(([n, a]) => {
    const s = chart.addLineSeries({ color: colors[n], lineWidth: 2, title: n });
    s.setData(a.equity_curve.length ? a.equity_curve : [{ time: Math.floor(Date.now() / 1000), value: a.equity }]);
  });
  chart.timeScale().fitContent();
  view.querySelectorAll("[data-reset]").forEach((b) => (b.onclick = async () => {
    if (!confirm(`Reset the ${b.dataset.reset} paper account to its starting capital? Its positions and history are deleted.`)) return;
    await api(`/api/account/${b.dataset.reset}/reset`, { method: "POST" }); renderResults(view);
  }));
  return () => chart.remove();
}
