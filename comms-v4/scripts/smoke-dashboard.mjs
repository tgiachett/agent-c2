#!/usr/bin/env node
import { spawnSync } from "node:child_process";

const session = process.env.QTC_DASHBOARD_SESSION || "qtc-dashboard-smoke";
const url = process.env.QTC_DASHBOARD_URL || "http://127.0.0.1:8765/";
const agentBrowser = process.env.AGENT_BROWSER || "agent-browser";

function run(args, options = {}) {
  const env = { ...process.env };
  const result = spawnSync(agentBrowser, ["--session", session, ...args], {
    encoding: "utf8",
    env,
    stdio: options.stdio || "pipe",
  });
  if (result.status !== 0) {
    throw new Error(`${agentBrowser} ${args.join(" ")} failed\n${result.stderr || result.stdout}`);
  }
  return (result.stdout || "").trim();
}

function openDashboard() {
  const attempts = [
    ["open", url],
    ["goto", url],
    ["reload"],
  ];
  let lastError = null;
  for (const args of attempts) {
    try {
      run(args);
      return;
    } catch (error) {
      lastError = error;
    }
  }
  throw lastError;
}

function parseEval(raw) {
  const parsed = JSON.parse(raw);
  return typeof parsed === "string" ? JSON.parse(parsed) : parsed;
}

function assert(condition, message, details = undefined) {
  if (!condition) {
    const suffix = details === undefined ? "" : `\n${JSON.stringify(details, null, 2)}`;
    throw new Error(`${message}${suffix}`);
  }
}

const probe = String.raw`
(async () => {
  const q = (selector) => document.querySelector(selector);
  const qa = (selector) => [...document.querySelectorAll(selector)];
  const click = (selector) => {
    const target = q(selector);
    if (!target) {
      throw new Error("missing selector: " + selector);
    }
    target.click();
  };
  const activeValues = (selector, key) => qa(selector + ".active").map((button) => button.dataset[key]);

  click("[data-view-mode='map']");
  click("[data-map-resolution='concern']");
  const initial = {
    scripts: qa("script").map((script) => script.src),
    styles: qa("link[rel='stylesheet']").map((link) => link.href),
    view: activeValues("[data-view-mode]", "viewMode"),
    resolution: activeValues("[data-map-resolution]", "mapResolution"),
    regions: qa(".territory-path").length,
    provinces: qa(".province-path").length,
    taskDots: qa(".map-task-node").length,
    tasks: Number(q("#task-count")?.textContent || 0),
    territories: Number(q("#territory-count")?.textContent || 0),
  };

  click("[data-map-resolution='area']");
  const area = {
    resolution: activeValues("[data-map-resolution]", "mapResolution"),
    regions: qa(".territory-path").length,
    provinces: qa(".province-path").length,
    taskDots: qa(".map-task-node").length,
  };

  click("[data-map-resolution='task']");
  const taskMap = {
    resolution: activeValues("[data-map-resolution]", "mapResolution"),
    regions: qa(".territory-path").length,
    provinces: qa(".province-path").length,
    taskDots: qa(".map-task-node").length,
  };

  click("[data-view-mode='network']");
  const firstAgent = q(".graph-node.agent,.graph-node.orchestrator");
  firstAgent?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  const graph = q("#network-graph");
  const rect = graph.getBoundingClientRect();
  const network = {
    view: activeValues("[data-view-mode]", "viewMode"),
    nodes: qa(".graph-node").length,
    edges: qa(".graph-edge").length,
    roles: qa(".graph-node.role").length,
    agents: qa(".graph-node.agent,.graph-node.orchestrator").length,
    concerns: qa(".graph-node.concern").length,
    tasks: qa(".graph-node.task").length,
    selected: qa(".graph-node.selected").length,
    detailTitle: q("#network-detail .detail-title")?.textContent || "",
    visible: getComputedStyle(q("#network-workspace")).display,
    mapVisible: getComputedStyle(q("#map-workspace")).display,
    viewBox: graph.getAttribute("viewBox"),
    width: Math.round(rect.width),
    height: Math.round(rect.height),
  };

  click("[data-view-mode='map']");
  const firstTask = q(".task-row");
  firstTask?.click();
  await new Promise((resolve) => setTimeout(resolve, 500));
  const taskDetail = {
    title: q("#task-detail .detail-title")?.textContent || "",
    summary: q("#task-detail .task-summary")?.textContent || "",
    docCards: qa("#task-detail .doc-card").length,
    docExcerpts: qa("#task-detail .doc-excerpt").filter((node) => node.textContent.trim()).length,
    evidence: Boolean(q("#task-detail .evidence-details")),
  };

  return JSON.stringify({ initial, area, taskMap, network, taskDetail });
})()
`;

openDashboard();
run(["wait", "1000"]);
const result = parseEval(run(["eval", probe]));
const errors = run(["errors"]);

assert(result.initial.scripts.some((src) => src.includes("taskdocs")), "dashboard is not serving taskdocs app.js", result.initial);
assert(result.initial.styles.some((src) => src.includes("taskdocs")), "dashboard is not serving taskdocs style.css", result.initial);
assert(result.initial.view.includes("map"), "map projection is not selectable", result.initial);
assert(result.initial.resolution.includes("concern"), "concern resolution is not selectable", result.initial);
assert(result.initial.regions >= 20, "Italy projection did not render expected regions", result.initial);
assert(result.initial.tasks > 0, "dashboard task list is empty", result.initial);
assert(result.area.provinces >= 20, "area resolution did not render province/area geometry", result.area);
assert(result.taskMap.taskDots > 0, "task resolution did not render task work-site points", result.taskMap);
assert(result.network.view.includes("network"), "node projection is not selectable", result.network);
assert(result.network.visible === "block" && result.network.mapVisible === "none", "workspace view toggle is inconsistent", result.network);
assert(result.network.nodes >= result.network.roles + result.network.agents + result.network.concerns, "node graph count is inconsistent", result.network);
assert(result.network.edges > 0, "node graph did not render edges", result.network);
assert(result.network.agents > 0, "node graph did not render agent nodes", result.network);
assert(result.network.concerns > 0, "node graph did not render concern nodes", result.network);
assert(result.network.tasks > 0, "task-level node graph did not render task nodes", result.network);
assert(result.network.selected === 1 && result.network.detailTitle, "node selection did not populate detail panel", result.network);
assert(result.taskDetail.title, "task selection did not populate task detail", result.taskDetail);
assert(result.taskDetail.summary, "task detail did not render a readable summary", result.taskDetail);
assert(result.taskDetail.docCards > 0, "task detail did not render connected document cards", result.taskDetail);
assert(result.taskDetail.docExcerpts > 0, "task detail did not render document preview excerpts", result.taskDetail);
assert(result.taskDetail.evidence, "task detail did not retain evidence JSON drilldown", result.taskDetail);
assert(errors.length === 0, "browser console errors were reported", errors);

console.log(JSON.stringify({
  ok: true,
  url,
  session,
  map: result.taskMap,
  network: result.network,
  taskDetail: result.taskDetail,
}, null, 2));
