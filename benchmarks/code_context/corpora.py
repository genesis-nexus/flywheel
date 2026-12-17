"""Deterministic offline corpora for the code-context comparison.

Two synthetic repositories carry the language mix the pilot needed and could not
measure on the Python-ast index: TypeScript and JavaScript calling into Python,
an aliased import, a re-export, and a duplicate route served by a second service.
A third corpus is this repository at a pinned commit, so the same cases run on
real code. Everything is built into a temporary directory with fixed content and
fixed commit identities, so a rerun produces the same SHAs.
"""
from dataclasses import dataclass
import subprocess
from pathlib import Path

WEB = {
    "package.json": """{
  "name": "helios-web",
  "private": true,
  "type": "module",
  "scripts": {"test": "node --test tests/"},
  "dependencies": {"react": "^18.3.1"}
}
""",
    "tsconfig.json": """{
  "compilerOptions": {
    "target": "ES2022",
    "module": "ESNext",
    "strict": true,
    "baseUrl": ".",
    "paths": {"@ui/*": ["src/ui/*"]}
  }
}
""",
    "AGENTS.md": """# helios-web source map

- `src/ui/` renders the operator console; `src/ui/app.js` owns routing.
- `src/api/` holds the typed client and the route table.
- `services/analytics/` is the Python service behind the metrics endpoints.
- `config/runtime.json` carries the deployment base URL.
""",
    ".github/workflows/ci.yml": """name: ci
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: node --test tests/
      - run: python -m unittest discover -s tests -p 'test_*.py'
""",
    "src/ui/assets/metrics.js": """// Metrics view: reporting window, chart interval and activity feed.
const RANGE_SELECTOR = "#metrics-range";
const CHART_SELECTOR = "#metrics-chart";

function formatRange(days) {
  if (days === 1) return "Last 24 hours";
  if (days === 7) return "Last 7 days";
  return `Last ${days} days`;
}

function paintChart(root, points) {
  const canvas = root.querySelector(CHART_SELECTOR);
  if (!canvas) return;
  canvas.dataset.points = String(points.length);
  canvas.dataset.interval = String(points[1] ? points[1].at - points[0].at : 0);
}

export function mountMetrics(root, {api, esc, icon = () => "", mountActivity}) {
  root.innerHTML = `<header>${icon("chart")} Metrics</header>
    <select id="metrics-range"></select>
    <canvas id="metrics-chart"></canvas>
    <section id="metrics-activity"></section>`;
  const select = root.querySelector(RANGE_SELECTOR);
  for (const days of [1, 7, 14, 30]) {
    const option = document.createElement("option");
    option.value = String(days);
    option.textContent = formatRange(days);
    select.append(option);
  }
  select.addEventListener("change", async () => {
    const days = Number(select.value);
    select.dataset.selected = formatRange(days);
    const series = await api.reportingWindow(days);
    paintChart(root, series.points);
  });
  select.value = "14";
  select.dataset.selected = formatRange(14);
  api.reportingWindow(14).then((series) => paintChart(root, series.points));
  mountActivity(root.querySelector("#metrics-activity"));
  return root;
}
""",
    "src/ui/app.js": """import { mountMetrics } from "./assets/metrics.js";
import { mountCoding } from "./assets/coding.js";
import { api } from "../api/client.ts";

const $ = (selector) => document.querySelector(selector);

function route() {
  const page = window.location.hash.replace("#", "") || "Overview";
  $("#view").replaceChildren();
  if (page === "Metrics") mountMetrics($("#view"), {api, esc: (s) => s, icon: () => "", mountActivity: window.mountActivity});
  if (page === "Coding") mountCoding($("#view"), {api});
}

window.addEventListener("hashchange", route);
route();
""",
    "src/ui/assets/coding.js": """// Coding view: unrelated to metrics, kept as a navigation distractor.
export function mountCoding(root, {api}) {
  root.innerHTML = "<h1>Coding</h1><ul id=\\"coding-runs\\"></ul>";
  api.recentRuns().then((runs) => {
    for (const run of runs) {
      const item = document.createElement("li");
      item.textContent = run.branch;
      root.querySelector("#coding-runs").append(item);
    }
  });
}
""",
    "src/ui/pages/activity.js": """// Activity feed mounted inside the metrics view.
export function mountActivity(root) {
  if (!root) return;
  root.innerHTML = "<h2>Activity</h2><ol id=\\"activity-list\\"></ol>";
  fetch("/api/activity?limit=20")
    .then((response) => response.json())
    .then((rows) => {
      for (const row of rows) {
        const item = document.createElement("li");
        item.textContent = row.summary;
        root.querySelector("#activity-list").append(item);
      }
    });
}
""",
    "src/api/client.ts": """import { METRICS_WINDOW_ROUTE } from "./routes.ts";

export type Point = {at: number; value: number};
export type Series = {days: number; points: Point[]};

const baseUrl = () => (globalThis as any).__RUNTIME__?.baseUrl ?? "";

export const api = {
  async reportingWindow(days: number): Promise<Series> {
    const response = await fetch(`${baseUrl()}${METRICS_WINDOW_ROUTE}?days=${days}`);
    if (!response.ok) throw new Error(`metrics window failed: ${response.status}`);
    return (await response.json()) as Series;
  },
  async recentRuns() {
    const response = await fetch(`${baseUrl()}/api/coding/runs`);
    return (await response.json()) as {branch: string}[];
  },
};
""",
    "src/api/routes.ts": """// One route table for the console; the analytics service serves the metrics paths.
export const METRICS_WINDOW_ROUTE = "/api/metrics/window";

export const routes: Record<string, string> = {
  [METRICS_WINDOW_ROUTE]: "analytics.window",
  "/api/activity": "analytics.activity",
  "/api/coding/runs": "coding.runs",
};
""",
    "src/api/reports.ts": """// Report ranges offered by the console. Kept beside the route table.
export const RANGES = [1, 7, 14, 30];

export function buildReportRange(days: number, now = Date.now()) {
  if (!RANGES.includes(days)) throw new Error(`unsupported range: ${days}`);
  const step = days <= 7 ? 3600_000 : 86_400_000;
  return {days, from: now - days * 86_400_000, to: now, step};
}
""",
    "src/services/metrics/index.ts": """// Public surface of the metrics module.
export { mountMetrics } from "../../ui/assets/metrics.js";
export { mountActivity } from "../../ui/pages/activity.js";
""",
    "src/lib/alias.ts": """// The console imports the metrics view under a shorter local name.
import { mountMetrics as mount } from "@ui/assets/metrics.js";

export function renderMetricsPage(root: HTMLElement, deps: any) {
  return mount(root, deps);
}
""",
    "src/api/auth.ts": """// Session handling for the console; unrelated to metrics.
export function attachSession(headers: HeadersInit) {
  const token = sessionStorage.getItem("session");
  return token ? {...headers, authorization: `Bearer ${token}`} : headers;
}
""",
    "services/analytics/handler.py": '''"""Analytics service: the reporting window endpoint and its validation."""
from datetime import datetime, timedelta, timezone

SUPPORTED_WINDOWS = (1, 7, 14, 30)
MAX_POINTS = 720


def validate_window(days):
    """Reject a window the console cannot chart."""
    if days not in SUPPORTED_WINDOWS:
        raise ValueError(f"unsupported reporting window: {days}")
    return days


def reporting_window(days, now=None):
    """Return a series for one reporting window."""
    days = validate_window(int(days))
    now = now or datetime.now(timezone.utc)
    step = 3600 if days <= 7 else 86400
    start = now - timedelta(days=days)
    points = []
    at = int(start.timestamp())
    while at <= int(now.timestamp()) and len(points) < MAX_POINTS:
        points.append({"at": at, "value": 0})
        at += step
    return {"days": days, "points": points}


def handle(path, query):
    """Route table for the analytics service."""
    if path == "/api/metrics/window":
        return reporting_window(query.get("days", 14))
    if path == "/api/activity":
        return {"rows": []}
    raise KeyError(path)
''',
    "services/analytics/service.py": '''"""Process wiring for the analytics service."""
from handler import handle


def serve(request):
    return handle(request["path"], request.get("query", {}))
''',
    "config/runtime.json": """{
  "baseUrl": "https://analytics.example.test",
  "featureFlags": {"metricsWindow": true}
}
""",
    "tests/metrics.test.js": """// Browser test for the metrics view. Uses a minimal DOM stand-in.
import test from "node:test";
import assert from "node:assert/strict";

test("the metrics view offers a 14 day window", async () => {
  const selected = [];
  const rangeButton = {dataset: {}, addEventListener: () => {}};
  await mountMetrics(root, {api: {reportingWindow: async () => ({points: [{at: 1, value: 2}, {at: 2, value: 3}]})},
    esc: (s) => s, icon: () => "", mountActivity: () => {}});
  assert.equal(rangeButton.dataset.selected, "Last 14 days");
  assert.equal(root.querySelector("#metrics-chart").dataset.interval, "1");
});
""",
    "tests/test_window.py": """import unittest

from services.analytics.handler import reporting_window, validate_window


class WindowTests(unittest.TestCase):
    def test_fourteen_days_is_supported(self):
        self.assertEqual(validate_window(14), 14)

    def test_series_length_is_bounded(self):
        series = reporting_window(14)
        self.assertEqual(series["days"], 14)
        self.assertLessEqual(len(series["points"]), 720)
""",
}

BILLING = {
    "AGENTS.md": """# helios-billing source map

- `services/billing/` serves invoicing and one legacy metrics endpoint.
""",
    "package.json": """{"name": "helios-billing", "private": true}
""",
    "services/billing/handler.py": '''"""Billing service. It also answers one legacy metrics path."""
from datetime import datetime, timedelta, timezone


def billing_window(days):
    """Legacy metrics window kept for the old console."""
    now = datetime.now(timezone.utc)
    return {"days": int(days), "points": [{"at": int((now - timedelta(days=days)).timestamp()), "value": 0}]}


def handle(path, query):
    if path == "/api/metrics/window":
        return billing_window(query.get("days", 7))
    raise KeyError(path)
''',
    "services/billing/invoices.py": '''"""Invoice math, unrelated to the metrics route."""


def total(lines):
    return sum(line["amount"] for line in lines)
''',
    "tests/test_billing.py": """import unittest

from services.billing.invoices import total


class InvoiceTests(unittest.TestCase):
    def test_total(self):
        self.assertEqual(total([{"amount": 2}, {"amount": 3}]), 5)
""",
}

# The real repository, at the commit the plan pins. Only files inside the grant
# are readable, and every one of them is a regular UTF-8 file under the size cap.
FLYWHEEL_PATHS = (
    "AGENTS.md",
    "ui/app.js",
    "ui/assets/metrics.js",
    "runtime/repository_tools.py",
    "benchmarks/repository_context/retrieval.py",
    "runtime/native-build/supervisor.py",
    "runtime/native-build/broker.py",
    "tests/repository_context_retrieval.py",
)

FILES = {"helios-web": WEB, "helios-billing": BILLING}


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "user.name=offline-fixture",
         "-c", "user.email=fixture@example.test", *args], text=True)


def create_fixture(name, root):
    """Write one fixture repository and commit it. Returns the commit SHA."""
    root = Path(root)
    for path, content in sorted(FILES[name].items()):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", f"{name} fixture")
    return git(root, "rev-parse", "HEAD").strip()


def edit_fixture(name, root, path, content, message="fixture edit"):
    """Append one commit that changes a single file. Returns the new SHA."""
    target = Path(root) / path
    target.write_text(content, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD").strip()


@dataclass(frozen=True)
class Corpus:
    key: str
    repository: str
    mirror: Path
    sha: str
    paths: tuple

    def grant(self, owner="offline-fixture", paths=None):
        from benchmarks.repository_context.snapshot import Grant
        return Grant(owner, self.repository, self.sha, tuple(paths or self.paths))

    def open(self, paths=None):
        from benchmarks.repository_context.snapshot import Snapshot
        grant = self.grant(paths=paths)
        return Snapshot(self.mirror, grant, owner=grant.owner, repository=grant.repository, sha=grant.sha)
