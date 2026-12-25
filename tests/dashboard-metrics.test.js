// Offline tests for the dashboard metric functions embedded in index.html.
// Run with: node --test tests/
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "index.html"), "utf8");
const start = html.indexOf("/* METRICS-START");
const end = html.indexOf("/* METRICS-END */");
assert.ok(start >= 0 && end > start, "metrics block markers not found in index.html");
const { tradeStats, drawdownSeries, executionStats } = new Function(
  html.slice(start, end) + "\nreturn { tradeStats, drawdownSeries, executionStats };"
)();

const closed = (pnl, extra = {}) => ({ status: "closed", realized_pnl_gross: String(pnl), ...extra });

test("tradeStats: win rate, profit factor, averages, expectancy", () => {
  const s = tradeStats([closed(30), closed(10), closed(-20), closed(0), { status: "open", realized_pnl_gross: "0.00" }]);
  assert.equal(s.closed, 4); // open trades are excluded
  assert.equal(s.wins, 2);
  assert.equal(s.losses, 1);
  assert.equal(s.breakeven, 1);
  assert.equal(s.winRate, 0.5);
  assert.equal(s.profitFactor, 2); // 40 / 20
  assert.equal(s.avgWin, 20);
  assert.equal(s.avgLoss, -20);
  assert.equal(s.expectancy, 5); // 20 / 4
  assert.equal(s.best, 30);
  assert.equal(s.worst, -20);
  assert.equal(s.total, 20);
});

test("tradeStats: partially closed trades are not counted", () => {
  assert.equal(tradeStats([{ status: "partially_closed", realized_pnl_gross: "-4.00" }]).closed, 0);
});

test("tradeStats: no trades gives nulls, not NaN", () => {
  const s = tradeStats([]);
  assert.equal(s.closed, 0);
  for (const key of ["winRate", "profitFactor", "avgWin", "avgLoss", "expectancy", "best", "worst"]) {
    assert.equal(s[key], null, key);
  }
  assert.equal(s.total, 0);
});

test("tradeStats: profit factor with no losses is infinite, with no profit is null", () => {
  assert.equal(tradeStats([closed(5)]).profitFactor, Infinity);
  assert.equal(tradeStats([closed(0)]).profitFactor, null);
  assert.equal(tradeStats([closed(-5)]).profitFactor, 0);
});

test("tradeStats: tolerates blank or missing P/L", () => {
  const s = tradeStats([{ status: "closed", realized_pnl_gross: "" }, { status: "closed" }]);
  assert.equal(s.closed, 2);
  assert.equal(s.breakeven, 2);
});

test("drawdownSeries: peak starts at zero and tracks high-water mark", () => {
  const d = drawdownSeries([
    { exit_date: "2026-12-01", realized_pnl_gross: "10" },
    { exit_date: "2026-12-02", realized_pnl_gross: "-25" },
    { exit_date: "2026-12-03", realized_pnl_gross: "5" },
    { exit_date: "2026-12-04", realized_pnl_gross: "30" },
  ]);
  assert.deepEqual(d.dates, ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]);
  assert.deepEqual(d.cumulative, [10, -15, -10, 20]);
  assert.deepEqual(d.drawdown, [0, -25, -20, 0]);
  assert.equal(d.maxDrawdown, -25);
  assert.equal(d.currentDrawdown, 0);
});

test("drawdownSeries: starting with a loss is a drawdown from the $0 start", () => {
  const d = drawdownSeries([{ exit_date: "2026-12-01", realized_pnl_gross: "-7" }]);
  assert.equal(d.maxDrawdown, -7);
  assert.equal(d.currentDrawdown, -7);
});

test("drawdownSeries: aligns to a shared date list and merges duplicate dates", () => {
  const d = drawdownSeries(
    [{ exit_date: "2026-12-02", realized_pnl_gross: "4" }, { exit_date: "2026-12-02", realized_pnl_gross: "6" }],
    ["2026-12-01", "2026-12-02", "2026-12-03"]
  );
  assert.deepEqual(d.cumulative, [0, 10, 10]);
  assert.deepEqual(d.drawdown, [0, 0, 0]);
});

test("drawdownSeries: no rows is all zeros", () => {
  const d = drawdownSeries([]);
  assert.deepEqual(d.dates, []);
  assert.equal(d.maxDrawdown, 0);
  assert.equal(d.currentDrawdown, 0);
});

test("executionStats: totals slippage and counts exit reasons; blanks are excluded", () => {
  const e = executionStats([
    { entry_slippage_usd: "1.50", exit_slippage_usd: "2.00", exit_reason: "stop_loss" },
    { entry_slippage_usd: "-0.50", exit_slippage_usd: "-1.00", exit_reason: "take_profit" },
    { entry_slippage_usd: "", exit_slippage_usd: "", exit_reason: "eod_flatten" },
    { exit_reason: "mixed" },
    { exit_reason: "" },
    { exit_reason: "something_new" },
  ]);
  assert.equal(e.entryTrades, 2);
  assert.equal(e.entrySlippage, 1);
  assert.equal(e.exitTrades, 2);
  assert.equal(e.exitSlippage, 1);
  assert.deepEqual(e.reasons, { take_profit: 1, stop_loss: 1, eod_flatten: 1, mixed: 1 });
});
