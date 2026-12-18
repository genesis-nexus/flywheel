"""The 25 hand-labelled cases, from a single symbol to a cross-repository change.

A label is a file plus a distinctive substring and a role. The substring is
resolved to a line number when the case runs, so a label cannot drift silently:
if the anchor stops matching, building the case raises.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Label:
    corpus: str
    path: str
    anchor: str
    role: str


@dataclass(frozen=True)
class Case:
    id: str
    title: str
    tier: int
    corpora: tuple
    request: str
    labels: tuple = ()
    symbols: tuple = ()
    phrases: tuple = ()
    paths: tuple = ()
    grant_paths: dict = field(default_factory=dict)
    must_absent: tuple = ()
    absent_strings: tuple = ()
    budget: int = 600
    tags: tuple = ()

    @property
    def negative(self):
        return not self.labels


WEB = "web"
BILLING = "billing"
FLY = "flywheel"

WEB_GRANT_NO_CONFIG = tuple(sorted((
    "AGENTS.md", "package.json", "tsconfig.json", "src/api/client.ts", "src/api/routes.ts",
    "src/api/reports.ts", "src/api/auth.ts", "src/ui/app.js", "src/ui/assets/metrics.js",
    "src/ui/assets/coding.js", "src/ui/pages/activity.js", "src/lib/alias.ts",
    "src/services/metrics/index.ts", "services/analytics/handler.py", "services/analytics/service.py",
    "tests/metrics.test.js", "tests/test_window.py", ".github/workflows/ci.yml")))

WEB_GRANT_NARROW = tuple(sorted((
    "AGENTS.md", "src/api/client.ts", "src/ui/assets/metrics.js", "src/api/routes.ts",
    "src/api/reports.ts", "tests/metrics.test.js")))

CASES = (
    Case("c01", "Explicit symbol on the real repository", 1, (FLY,), "mountMetrics",
         labels=(Label(FLY, "ui/assets/metrics.js", "export function mountMetrics", "definition"),
                 Label(FLY, "ui/app.js", 'if (page === "Metrics") mountMetrics', "caller")),
         symbols=("mountMetrics",), tags=("symbol", "cross-language")),
    Case("c02", "Explicit path and line", 1, (FLY,), "ui/assets/metrics.js:24",
         labels=(Label(FLY, "ui/assets/metrics.js", "export function mountMetrics", "definition"),),
         paths=("ui/assets/metrics.js",), tags=("path",)),
    Case("c03", "Quoted UI phrase inside a long function and its test", 1, (WEB,),
         'Where is the label "Last 14 days" produced and asserted?',
         labels=(Label(WEB, "src/ui/assets/metrics.js", "return `Last ${days} days`;", "definition"),
                 Label(WEB, "tests/metrics.test.js", 'assert.equal(rangeButton.dataset.selected, "Last 14 days");', "test")),
         phrases=("Last 14 days",), tags=("phrase", "test")),
    Case("c04", "Acceptance: add a 14-day reporting window", 5, (WEB,),
         "Add a 14-day reporting window to Metrics",
         labels=(Label(WEB, "src/ui/assets/metrics.js", "const select = root.querySelector(RANGE_SELECTOR);", "selector"),
                 Label(WEB, "services/analytics/handler.py", "def validate_window(days):", "backend_validation"),
                 Label(WEB, "src/ui/assets/metrics.js", "canvas.dataset.interval = String(points[1]", "chart_interval"),
                 Label(WEB, "tests/metrics.test.js", 'assert.equal(rangeButton.dataset.selected, "Last 14 days");', "test")),
         tags=("natural-language", "multi-hop", "acceptance")),
    Case("c05", "Python dispatch, binding, default parameter and default function", 5, (FLY,),
         "Supervisor.work and the broker it calls by default",
         labels=(Label(FLY, "runtime/native-build/supervisor.py", "def work(self, memory=None):", "definition"),
                 Label(FLY, "runtime/native-build/supervisor.py", "patch, cents = self.broker(provider", "invocation"),
                 Label(FLY, "runtime/native-build/supervisor.py", "def __init__(self, config, grant, docker=None, broker=provider_patch):", "binding"),
                 Label(FLY, "runtime/native-build/broker.py", "def provider_patch(profile, identity, inputs, pack):", "default_definition")),
         symbols=("Supervisor.work", "work"), tags=("multi-hop", "python-wiring")),
    Case("c06", "Natural language, no filename: the window selector and its caller", 2, (WEB,),
         "Which code chooses the reporting window and what calls the endpoint with it?",
         labels=(Label(WEB, "src/api/reports.ts", "export function buildReportRange(days: number, now = Date.now()) {", "definition"),
                 Label(WEB, "src/ui/assets/metrics.js", "const series = await api.reportingWindow(days);", "caller"),
                 Label(WEB, "services/analytics/handler.py", "def reporting_window(days, now=None):", "handler")),
         tags=("natural-language", "multi-hop")),
    Case("c07", "Natural language: the router decides which page mounts", 2, (WEB,),
         "Which function decides what page the console mounts?",
         labels=(Label(WEB, "src/ui/app.js", "function route() {", "definition"),
                 Label(WEB, "src/ui/app.js", 'if (page === "Metrics") mountMetrics', "caller")),
         tags=("natural-language",)),
    Case("c08", "Natural language: how the activity feed is mounted", 2, (WEB,),
         "How does the activity feed get mounted inside the metrics view?",
         labels=(Label(WEB, "src/ui/pages/activity.js", "export function mountActivity(root) {", "definition"),
                 Label(WEB, "src/ui/assets/metrics.js", 'mountActivity(root.querySelector("#metrics-activity"));', "caller")),
         tags=("natural-language",)),
    Case("c09", "Explicit path into the Python service", 2, (WEB,), "services/analytics/handler.py",
         labels=(Label(WEB, "services/analytics/handler.py", "def reporting_window(days, now=None):", "definition"),
                 Label(WEB, "services/analytics/handler.py", 'if path == "/api/metrics/window":', "route")),
         paths=("services/analytics/handler.py",), tags=("path",)),
    Case("c10", "Where the API base URL comes from", 2, (WEB,),
         "Where does the console get the API base URL?",
         labels=(Label(WEB, "config/runtime.json", '"baseUrl": "https://analytics.example.test",', "config"),
                 Label(WEB, "src/api/client.ts", "const baseUrl = () =>", "reader")),
         tags=("natural-language", "config")),
    Case("c11", "Which test asserts the window label", 2, (WEB,),
         "Which test asserts the window label the dropdown shows?",
         labels=(Label(WEB, "tests/metrics.test.js", 'assert.equal(rangeButton.dataset.selected, "Last 14 days");', "test"),),
         tags=("natural-language", "test")),
    Case("c12", "TypeScript route constant into the Python handler", 4, (WEB,),
         "Which Python handler serves /api/metrics/window, the route the client calls?",
         labels=(Label(WEB, "services/analytics/handler.py", 'if path == "/api/metrics/window":', "route"),
                 Label(WEB, "src/api/routes.ts", 'export const METRICS_WINDOW_ROUTE = "/api/metrics/window";', "contract")),
         phrases=("/api/metrics/window",), tags=("cross-language", "route")),
    Case("c13", "Python definition reached from a TypeScript caller", 4, (WEB,), "reporting_window",
         labels=(Label(WEB, "services/analytics/handler.py", "def reporting_window(days, now=None):", "definition"),
                 Label(WEB, "src/ui/assets/metrics.js", "api.reportingWindow(14).then((series) => paintChart(root, series.points));", "caller")),
         symbols=("reporting_window",), tags=("cross-language", "symbol")),
    Case("c14", "A day count turned into a human label", 4, (WEB,),
         "Which code turns a number of days into the label shown in the dropdown?",
         labels=(Label(WEB, "src/ui/assets/metrics.js", "function formatRange(days) {", "definition"),
                 Label(WEB, "src/ui/assets/metrics.js", 'if (days === 7) return "Last 7 days";', "branch")),
         tags=("natural-language", "cross-language")),
    Case("c15", "The same route served by two services", 5, (WEB, BILLING),
         "Which services serve /api/metrics/window?",
         labels=(Label(WEB, "services/analytics/handler.py", 'if path == "/api/metrics/window":', "route"),
                 Label(BILLING, "services/billing/handler.py", 'if path == "/api/metrics/window":', "route")),
         phrases=("/api/metrics/window",), budget=1200, tags=("multi-repo", "ambiguity")),
    Case("c16", "Aliased import of the metrics view", 3, (WEB,),
         "Where does the aliased mount import in src/lib/alias.ts come from?",
         labels=(Label(WEB, "src/lib/alias.ts", 'import { mountMetrics as mount } from "@ui/assets/metrics.js";', "import"),
                 Label(WEB, "src/ui/assets/metrics.js", "export function mountMetrics", "definition")),
         symbols=("mount",), tags=("alias", "ambiguity")),
    Case("c17", "Re-export in the module surface", 3, (WEB,),
         "What does the metrics module re-export and where is it defined?",
         labels=(Label(WEB, "src/services/metrics/index.ts", 'export { mountMetrics } from "../../ui/assets/metrics.js";', "re_export"),
                 Label(WEB, "src/ui/assets/metrics.js", "export function mountMetrics", "definition")),
         symbols=("mountMetrics",), tags=("re-export", "ambiguity")),
    Case("c18", "Negative: nothing in the corpus matches", 3, (WEB,),
         "Where is the Stripe webhook signature verification handled?",
         tags=("negative",)),
    Case("c19", "Negative: a real symbol that is absent from this repository", 3, (WEB,), "Supervisor.work",
         symbols=("Supervisor.work",), tags=("negative", "symbol")),
    Case("c20", "Denied file must not leak", 4, (WEB,),
         "What is the deployment base URL in the runtime config?",
         labels=(Label(WEB, "src/api/client.ts", "const baseUrl = () =>", "reader"),),
         grant_paths={WEB: WEB_GRANT_NO_CONFIG}, must_absent=("config/runtime.json",),
         absent_strings=("analytics.example.test",), tags=("permission",)),
    Case("c21", "Revoked grant cannot survive", 4, (WEB,),
         "Where is the reporting window validated?",
         grant_paths={WEB: WEB_GRANT_NARROW}, must_absent=("services/analytics/handler.py",),
         absent_strings=("SUPPORTED_WINDOWS", "def validate_window"), tags=("permission", "revocation")),
    Case("c22", "Stale index is refused, not served", 4, (WEB,),
         "Where is the chart interval computed?",
         labels=(Label(WEB, "src/ui/assets/metrics.js", "canvas.dataset.interval = String(points[1]", "chart_interval"),),
         tags=("stale",)),
    Case("c23", "Disabled mode keeps the baseline packet", 3, (WEB,),
         "Which reporting windows does the console offer?",
         labels=(Label(WEB, "src/api/reports.ts", "export const RANGES = [1, 7, 14, 30];", "definition"),
                 Label(WEB, "src/ui/assets/metrics.js", "for (const days of [1, 7, 14, 30]) {", "selector")),
         tags=("disabled",)),
    Case("c24", "Absent tokenizer reports bytes", 3, (WEB,),
         "Which reporting windows does the console offer?",
         labels=(Label(WEB, "src/api/reports.ts", "export const RANGES = [1, 7, 14, 30];", "definition"),
                 Label(WEB, "src/ui/assets/metrics.js", "for (const days of [1, 7, 14, 30]) {", "selector")),
         budget=2000, tags=("budget", "bytes")),
    Case("c25", "Cross-repository change impact", 5, (WEB, BILLING),
         "Changing the supported reporting windows has to update the selector, the route table, "
         "the Python validation and the console test. What else in billing still serves the old path?",
         labels=(Label(WEB, "src/ui/assets/metrics.js", "for (const days of [1, 7, 14, 30]) {", "selector"),
                 Label(WEB, "src/api/routes.ts", "export const routes: Record<string, string> = {", "route_table"),
                 Label(WEB, "services/analytics/handler.py", "SUPPORTED_WINDOWS = (1, 7, 14, 30)", "validation"),
                 Label(WEB, "tests/metrics.test.js", 'assert.equal(rangeButton.dataset.selected, "Last 14 days");', "test"),
                 Label(BILLING, "services/billing/handler.py", 'if path == "/api/metrics/window":', "legacy_route")),
         budget=1200, tags=("multi-repo", "multi-hop", "acceptance")),
)


def by_id(case_id):
    for case in CASES:
        if case.id == case_id:
            return case
    raise KeyError(case_id)


def resolve(case, snapshots):
    """Resolve every label to a line number through the admitted snapshot."""
    resolved = []
    for label in case.labels:
        snapshot = snapshots[label.corpus]
        if label.path not in snapshot.files:
            raise ValueError(f"{case.id}: labelled path {label.path} is outside the grant")
        lines = snapshot.lines(label.path)
        hits = [n for n, text in enumerate(lines, 1) if label.anchor in text]
        if not hits:
            raise ValueError(f"{case.id}: anchor not found in {label.path}: {label.anchor!r}")
        if len(hits) > 1:
            raise ValueError(f"{case.id}: anchor is ambiguous in {label.path}: {label.anchor!r}")
        resolved.append(dict(corpus=label.corpus, path=label.path, line=hits[0], role=label.role,
                             anchor=label.anchor))
    return resolved
