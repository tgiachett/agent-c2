const state = {
  selectedTaskId: null,
  selectedTerritoryId: null,
  selectedGraphNodeId: null,
  viewMode: "map",
  mapResolution: "concern",
  nodePositions: new Map(),
  docPreviewCache: new Map(),
  socket: null,
  reconnectTimer: null,
  latest: {
    agents: [],
    tasks: [],
    territories: [],
    criticalPath: [],
    model: null,
  },
};

const els = {
  agents: document.querySelector("#agents"),
  tasks: document.querySelector("#tasks"),
  messages: document.querySelector("#messages"),
  taskDetail: document.querySelector("#task-detail"),
  agentCount: document.querySelector("#agent-count"),
  taskCount: document.querySelector("#task-count"),
  messageCount: document.querySelector("#message-count"),
  territoryCount: document.querySelector("#territory-count"),
  criticalCount: document.querySelector("#critical-count"),
  lastUpdated: document.querySelector("#last-updated"),
  refreshButton: document.querySelector("#refresh-button"),
  viewButtons: document.querySelectorAll("[data-view-mode]"),
  resolutionButtons: document.querySelectorAll("[data-map-resolution]"),
  mapWorkspace: document.querySelector("#map-workspace"),
  networkWorkspace: document.querySelector("#network-workspace"),
  italyMap: document.querySelector("#italy-map"),
  territoryDetail: document.querySelector("#territory-detail"),
  networkGraph: document.querySelector("#network-graph"),
  networkDetail: document.querySelector("#network-detail"),
  gantt: document.querySelector("#gantt"),
};

els.refreshButton.addEventListener("click", () => refresh());
els.viewButtons.forEach((button) => {
  button.addEventListener("click", () => {
    state.viewMode = button.dataset.viewMode;
    renderWorkspace();
  });
});
els.resolutionButtons.forEach((button) => {
  button.addEventListener("click", () => {
    state.mapResolution = button.dataset.mapResolution;
    renderWorkspace();
  });
});

async function api(path) {
  const response = await fetch(path, { headers: { accept: "application/json" } });
  if (!response.ok) {
    throw new Error(`${path}: ${response.status}`);
  }
  return response.json();
}

async function refresh() {
  try {
    const [agents, tasks, messages, territories] = await Promise.all([
      api("/agents"),
      api("/tasks"),
      api("/messages"),
      api("/territories"),
    ]);
    const criticalPath = await loadCriticalPath(tasks);
    const taskDetails = await Promise.all(
      tasks.map((task) => api(`/tasks/${encodeURIComponent(task.id)}`).catch(() => ({ ...task, dependencies: [] })))
    );
    const model = createWorkspaceModel(agents, taskDetails, territories, criticalPath);
    state.latest = { agents, tasks: taskDetails, territories, criticalPath, model };
    renderAgents(agents);
    renderTasks(taskDetails);
    renderMessages(messages.slice(-12).reverse());
    renderWorkspace();
    renderConcernGraph(model);
    els.lastUpdated.textContent = `Updated ${new Date().toLocaleTimeString()}`;
    if (state.selectedTaskId) {
      await showTask(state.selectedTaskId, false);
    }
  } catch (error) {
    els.lastUpdated.textContent = error.message;
  }
}

async function loadCriticalPath(tasks) {
  const preferred = tasks.find((task) => task.id === "demo-0-visual");
  const fallback =
    preferred ||
    tasks.find((task) => task.state === "in_progress") ||
    tasks.find((task) => task.state === "blocked") ||
    tasks[0];
  if (!fallback) {
    return [];
  }
  try {
    return await api(`/tasks/critical-path?target=${encodeURIComponent(fallback.id)}`);
  } catch {
    return [];
  }
}

function createWorkspaceModel(agents, tasks, territories, criticalPath = []) {
  const taskById = new Map(tasks.map((task) => [task.id, task]));
  const agentById = new Map(agents.map((agent) => [agent.id, agent]));
  const territoryById = new Map(territories.map((territory) => [territory.id, territory]));
  const tasksByTerritory = groupTasksByTerritory(tasks);
  const agentsByRole = new Map();
  for (const agent of agents) {
    const role = agent.role || "implementer";
    if (!agentsByRole.has(role)) {
      agentsByRole.set(role, []);
    }
    agentsByRole.get(role).push(agent);
  }
  const concerns = territories
    .map((territory) => ({
      id: territory.id,
      territory,
      label: territory.domain || territory.display_name,
      tasks: tasksByTerritory.get(territory.id) || [],
    }))
    .filter((concern) => concern.tasks.length > 0)
    .sort((left, right) => right.tasks.length - left.tasks.length || left.label.localeCompare(right.label));
  return {
    agents,
    tasks,
    territories,
    criticalPath,
    criticalIds: new Set(criticalPath.map((task) => task.id)),
    taskById,
    agentById,
    territoryById,
    tasksByTerritory,
    agentsByRole,
    concerns,
  };
}

function renderWorkspace() {
  const model = state.latest.model || createWorkspaceModel(state.latest.agents, state.latest.tasks, state.latest.territories, state.latest.criticalPath);
  els.viewButtons.forEach((button) => button.classList.toggle("active", button.dataset.viewMode === state.viewMode));
  els.resolutionButtons.forEach((button) => button.classList.toggle("active", button.dataset.mapResolution === state.mapResolution));
  els.mapWorkspace.classList.toggle("active", state.viewMode === "map");
  els.networkWorkspace.classList.toggle("active", state.viewMode === "network");
  if (state.viewMode === "network") {
    renderTeamNetwork(model);
  } else {
    renderMap(model);
  }
}

function renderMap(model) {
  const { territories, agents, tasks, taskById, territoryById, tasksByTerritory } = model;
  els.territoryCount.textContent = territories.length;
  els.italyMap.replaceChildren();
  const visualStateByTerritory = territoryStatesFromTasks(tasks);
  els.italyMap.setAttribute("viewBox", mapViewBox());
  for (const territory of territories) {
    const pathData = window.TERRITORY_PATHS[territory.id];
    if (!pathData) {
      continue;
    }
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", pathData);
    path.setAttribute(
      "class",
      `territory-path ${visualStateByTerritory.get(territory.id) || territory.state} ${territory.id === state.selectedTerritoryId ? "selected" : ""}`,
    );
    path.dataset.territoryId = territory.id;
    path.addEventListener("click", () => {
      state.selectedTerritoryId = territory.id;
      renderWorkspace();
      renderTerritoryDetail(territory, tasksByTerritory.get(territory.id) || []);
    });
    els.italyMap.appendChild(path);
  }
  renderProvinceLayer(model);
  renderTaskMapLayer(model);
  for (const agent of agents) {
    const task = taskById.get(agent.current_task);
    const territory = task ? territoryById.get(task.territory_id) : null;
    const centroid = task ? mapCentroid(task.territory_id, territory) : null;
    if (!territory || !centroid) {
      continue;
    }
    const marker = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    marker.setAttribute("class", "agent-marker");
    marker.setAttribute("cx", centroid[0]);
    marker.setAttribute("cy", centroid[1]);
    marker.setAttribute("r", state.selectedTerritoryId ? "4" : "11");
    els.italyMap.appendChild(marker);

    const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
    label.setAttribute("class", "agent-label");
    label.setAttribute("x", Number(centroid[0]) + (state.selectedTerritoryId ? 5 : 14));
    label.setAttribute("y", Number(centroid[1]) + (state.selectedTerritoryId ? 2 : 5));
    label.style.fontSize = state.selectedTerritoryId ? "5px" : "13px";
    label.textContent = agent.id;
    els.italyMap.appendChild(label);
  }
  if (state.selectedTerritoryId) {
    const selected = territoryById.get(state.selectedTerritoryId);
    if (selected) {
      renderTerritoryDetail(selected, tasksByTerritory.get(selected.id) || []);
    }
  } else {
    renderTerritoryEmpty();
  }
}

function territoryStatesFromTasks(tasks) {
  const stateByTerritory = new Map();
  const rank = {
    needs_remediation: 5,
    blocked: 4,
    in_progress: 3,
    todo: 2,
    done: 1,
  };
  const territoryState = {
    blocked: "needs_remediation",
    needs_remediation: "needs_remediation",
    in_progress: "partial",
    todo: "partial",
    done: "conquered",
  };
  for (const task of tasks) {
    if (!task.territory_id || !territoryState[task.state]) {
      continue;
    }
    const existing = stateByTerritory.get(task.territory_id);
    if (!existing || rank[task.state] > rank[existing.taskState]) {
      stateByTerritory.set(task.territory_id, {
        taskState: task.state,
        territoryState: territoryState[task.state],
      });
    }
  }
  return new Map([...stateByTerritory].map(([territoryId, value]) => [territoryId, value.territoryState]));
}

function renderTerritoryDetail(territory, tasks) {
  const provinceNames = (window.TERRITORY_PROVINCES?.[territory.id] || [])
    .map((province) => province.name)
    .sort((left, right) => left.localeCompare(right));
  els.territoryDetail.innerHTML = `
    <div class="detail-title">${escapeHtml(territory.display_name)}</div>
    <div class="detail-meta">${escapeHtml(territory.domain)} / ${tasks.length} task${tasks.length === 1 ? "" : "s"}</div>
    <dl class="detail-grid">
      <dt>State</dt><dd>${escapeHtml(territory.state)}</dd>
      <dt>Concern</dt><dd>${escapeHtml(territory.domain)}</dd>
      <dt>Notes</dt><dd>${escapeHtml(territory.notes || "none")}</dd>
      <dt>Provinces</dt><dd>${escapeHtml(provinceNames.slice(0, 10).join(", ") || "none")}${provinceNames.length > 10 ? ` +${provinceNames.length - 10}` : ""}</dd>
    </dl>
    <div class="territory-task-list">
      ${tasks.length ? tasks.map((task) => taskChip(task)).join("") : '<div class="detail-empty">No imported tasks in this concern.</div>'}
    </div>
    <button id="reset-map-button" class="text-button" type="button">Reset map</button>
  `;
  const reset = document.querySelector("#reset-map-button");
  reset?.addEventListener("click", () => {
    state.selectedTerritoryId = null;
    renderWorkspace();
  });
  wireTaskChips(els.territoryDetail);
}

function renderTerritoryEmpty() {
  const source = window.TERRITORY_SOURCE;
  els.territoryDetail.innerHTML = `
    <div class="detail-empty">Select a concern region. The map uses ${escapeHtml(source?.name || "regional")} geometry; click a region to zoom into its province detail and contained tasks.</div>
  `;
}

function renderProvinceLayer(model) {
  const showAreas = state.mapResolution !== "concern" || state.selectedTerritoryId;
  if (!showAreas) {
    return;
  }
  const territoryIds = state.selectedTerritoryId ? [state.selectedTerritoryId] : model.territories.map((territory) => territory.id);
  for (const territoryId of territoryIds) {
    for (const province of window.TERRITORY_PROVINCES?.[territoryId] || []) {
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", province.path);
      path.setAttribute("class", `province-path ${territoryId === state.selectedTerritoryId ? "selected-context" : ""}`);
      els.italyMap.appendChild(path);
    }
  }
}

function renderTaskMapLayer(model) {
  const showTasks = state.mapResolution === "task" || state.selectedTerritoryId;
  if (!showTasks) {
    return;
  }
  const tasks = state.selectedTerritoryId
    ? model.tasksByTerritory.get(state.selectedTerritoryId) || []
    : model.tasks.filter((task) => task.territory_id);
  for (const task of tasks) {
    const point = taskMapPoint(task, model);
    if (!point) {
      continue;
    }
    const group = document.createElementNS("http://www.w3.org/2000/svg", "g");
    group.setAttribute("class", `map-task-node ${escapeHtml(task.state)} ${task.id === state.selectedTaskId ? "selected" : ""}`);
    group.setAttribute("transform", `translate(${point[0]} ${point[1]})`);
    group.addEventListener("click", (event) => {
      event.stopPropagation();
      showTask(task.id, true);
    });
    const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
    title.textContent = `${task.id} / ${task.state}`;
    const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
    circle.setAttribute("r", state.selectedTerritoryId ? "3.2" : "5.5");
    group.append(title, circle);
    if (state.selectedTerritoryId === task.territory_id) {
      const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
      label.setAttribute("x", "5");
      label.setAttribute("y", "2");
      label.textContent = compactLabel(task.id, 24);
      group.appendChild(label);
    }
    els.italyMap.appendChild(group);
  }
}

function renderConcernGraph(model) {
  const { territoryById, tasksByTerritory, criticalIds } = model;
  const nodes = [...tasksByTerritory.entries()]
    .map(([territoryId, items]) => ({
      territory: territoryById.get(territoryId),
      tasks: items,
    }))
    .filter((node) => node.territory)
    .sort((left, right) => right.tasks.length - left.tasks.length || left.territory.display_name.localeCompare(right.territory.display_name));
  els.criticalCount.textContent = nodes.length;
  if (!nodes.length) {
    els.gantt.innerHTML = '<div class="detail-empty">No concern-tagged tasks yet.</div>';
    return;
  }
  els.gantt.replaceChildren(...nodes.map((node) => {
    const card = document.createElement("article");
    card.setAttribute("role", "button");
    card.tabIndex = 0;
    card.className = `concern-node ${node.territory.id === state.selectedTerritoryId ? "selected" : ""}`;
    const open = () => {
      state.selectedTerritoryId = node.territory.id;
      state.viewMode = "map";
      renderWorkspace();
    };
    card.addEventListener("click", open);
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    const activeCount = node.tasks.filter((task) => ["in_progress", "blocked", "needs_remediation"].includes(task.state)).length;
    card.innerHTML = `
      <div class="concern-node-header">
        <span>${escapeHtml(node.territory.domain)}</span>
        <span class="count">${node.tasks.length}</span>
      </div>
      <div class="detail-meta">${escapeHtml(node.territory.display_name)} / ${activeCount} active</div>
      <div class="task-chip-row">
        ${node.tasks.slice(0, 4).map((task) => taskChip(task, criticalIds.has(task.id))).join("")}
      </div>
    `;
    return card;
  }));
  wireTaskChips(els.gantt);
}

function renderTeamNetwork(model) {
  const graph = buildTeamGraph(model);
  els.territoryCount.textContent = graph.nodes.length;
  els.networkGraph.replaceChildren();
  els.networkGraph.setAttribute("viewBox", `0 0 ${graph.width} ${graph.height}`);
  els.networkGraph.setAttribute("preserveAspectRatio", "xMidYMin meet");
  els.networkGraph.style.aspectRatio = `${graph.width} / ${graph.height}`;
  els.networkGraph.style.height = "auto";
  const positionById = new Map(graph.nodes.map((node) => {
    const saved = state.nodePositions.get(node.id);
    if (saved) {
      node.x = saved.x;
      node.y = saved.y;
    }
    return [node.id, { x: node.x, y: node.y }];
  }));
  const nodeById = new Map(graph.nodes.map((node) => [node.id, node]));
  const edgeLayer = svgEl("g", { class: "graph-edge-layer" });
  const nodeLayer = svgEl("g", { class: "graph-node-layer" });
  const edgeEls = graph.edges.map((edge) => {
    const line = svgEl("line", {
      class: `graph-edge ${edge.kind || ""}`,
      "data-from": edge.from,
      "data-to": edge.to,
    });
    edgeLayer.appendChild(line);
    return line;
  });
  for (const node of graph.nodes) {
    nodeLayer.appendChild(renderGraphNode(node, positionById, nodeById, edgeEls));
  }
  els.networkGraph.append(edgeLayer, nodeLayer);
  updateGraphEdges(edgeEls, positionById, nodeById);
  renderNetworkDetail(model, nodeById.get(state.selectedGraphNodeId));
}

function buildTeamGraph(model) {
  const width = 900;
  const roleOrder = ["builder", "implementation", "implementer", "research", "qa", "audit", "data", "tooling", "architect", "orchestrator"];
  const activeRoles = roleOrder
    .filter((role) => model.agentsByRole.has(role))
    .sort((left, right) => {
      if (left === "orchestrator") {
        return -1;
      }
      if (right === "orchestrator") {
        return 1;
      }
      return roleOrder.indexOf(left) - roleOrder.indexOf(right);
    });
  for (const role of model.agentsByRole.keys()) {
    if (!activeRoles.includes(role)) {
      activeRoles.push(role);
    }
  }
  const orchestrator = model.agents.find((agent) => agent.role === "orchestrator") || model.agents.find((agent) => agent.id === "architect") || model.agents[0];
  const laneRoles = activeRoles.filter((role) => role !== "orchestrator");
  const laneXs = distribute(laneRoles.length || 1, 145, width - 145);
  const roleX = new Map(laneRoles.map((role, index) => [role, laneXs[index]]));
  const nodes = [];
  const edges = [];

  if (orchestrator) {
    nodes.push(graphNode(`agent:${orchestrator.id}`, "orchestrator", orchestrator.display_name || orchestrator.id, orchestrator.id, width / 2, 64, orchestrator.status, orchestrator));
  }

  for (const role of laneRoles) {
    const agents = model.agentsByRole.get(role) || [];
    const x = roleX.get(role);
    nodes.push(graphNode(`role:${role}`, "role", roleLabel(role), `${agents.length} agent${agents.length === 1 ? "" : "s"}`, x, 166, "role", { role }));
    if (orchestrator) {
      edges.push({ from: `agent:${orchestrator.id}`, to: `role:${role}`, kind: "orchestrates" });
    }
    agents.forEach((agent, index) => {
      const y = 266 + index * 82;
      nodes.push(graphNode(`agent:${agent.id}`, "agent", agent.display_name || agent.id, agent.id, x, y, agent.status, agent));
      edges.push({ from: `role:${role}`, to: `agent:${agent.id}`, kind: "membership" });
      if (orchestrator && agent.id !== orchestrator.id) {
        edges.push({ from: `agent:${orchestrator.id}`, to: `agent:${agent.id}`, kind: "orchestrates" });
      }
    });
  }

  const concerns = model.concerns;
  const concernColumns = Math.min(4, Math.max(1, concerns.length));
  const concernXs = distribute(concernColumns, 135, width - 135);
  const concernStartY = 430;
  concerns.forEach((concern, index) => {
    const x = concernXs[index % concernColumns];
    const y = concernStartY + Math.floor(index / concernColumns) * 94;
    const activeCount = concern.tasks.filter((task) => ["in_progress", "blocked", "needs_remediation"].includes(task.state)).length;
    nodes.push(graphNode(`concern:${concern.id}`, "concern", concern.label, `${concern.tasks.length} tasks / ${activeCount} active`, x, y, concernState(concern.tasks), concern));
  });

  for (const agent of model.agents) {
    const task = model.taskById.get(agent.current_task);
    if (task?.territory_id && concerns.some((concern) => concern.id === task.territory_id)) {
      edges.push({ from: `agent:${agent.id}`, to: `concern:${task.territory_id}`, kind: "current" });
    }
  }

  let height = concernStartY + Math.ceil(concerns.length / concernColumns) * 104 + 40;
  if (state.mapResolution === "task") {
    const taskColumns = 4;
    const taskXs = distribute(taskColumns, 120, width - 120);
    const taskStartY = height + 10;
    model.tasks.filter((task) => task.territory_id).forEach((task, index) => {
      const x = taskXs[index % taskColumns];
      const y = taskStartY + Math.floor(index / taskColumns) * 70;
      nodes.push(graphNode(`task:${task.id}`, "task", compactLabel(task.id, 26), taskConcern(task), x, y, task.state, task));
      edges.push({ from: `concern:${task.territory_id}`, to: `task:${task.id}`, kind: "contains" });
      if (task.assigned_to) {
        edges.push({ from: `agent:${task.assigned_to}`, to: `task:${task.id}`, kind: "assigned" });
      }
    });
    height = taskStartY + Math.ceil(model.tasks.filter((task) => task.territory_id).length / taskColumns) * 70 + 60;
  }

  return { width, height: Math.max(620, height), nodes, edges };
}

function graphNode(id, type, label, sublabel, x, y, status, data) {
  const sizes = {
    orchestrator: [170, 62],
    role: [144, 54],
    agent: [150, 58],
    concern: [182, 64],
    task: [168, 54],
  };
  const [width, height] = sizes[type] || [150, 58];
  return { id, type, label, sublabel, x, y, width, height, status, data };
}

function renderGraphNode(node, positionById, nodeById, edgeEls) {
  const group = svgEl("g", {
    class: `graph-node ${node.type} ${node.status || ""} ${node.id === state.selectedGraphNodeId ? "selected" : ""}`,
    transform: `translate(${node.x} ${node.y})`,
    tabindex: "0",
  });
  group.dataset.nodeId = node.id;
  group.appendChild(svgEl("rect", {
    x: -node.width / 2,
    y: -node.height / 2,
    width: node.width,
    height: node.height,
    rx: 8,
  }));
  const label = svgEl("text", { class: "graph-node-label", x: 0, y: -5, "text-anchor": "middle" });
  label.textContent = node.label;
  const sublabel = svgEl("text", { class: "graph-node-sublabel", x: 0, y: 15, "text-anchor": "middle" });
  sublabel.textContent = node.sublabel || node.type;
  group.append(label, sublabel);
  group.addEventListener("click", () => {
    state.selectedGraphNodeId = node.id;
    if (node.type === "task") {
      showTask(node.data.id, true);
    }
    if (node.type === "concern") {
      state.selectedTerritoryId = node.data.id;
    }
    renderTeamNetwork(state.latest.model);
  });
  group.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      group.dispatchEvent(new MouseEvent("click"));
    }
  });
  enableNodeDrag(group, node, positionById, nodeById, edgeEls);
  return group;
}

function enableNodeDrag(group, node, positionById, nodeById, edgeEls) {
  let drag = null;
  group.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) {
      return;
    }
    const point = svgPoint(els.networkGraph, event.clientX, event.clientY);
    drag = {
      pointerId: event.pointerId,
      startX: point.x,
      startY: point.y,
      nodeX: positionById.get(node.id).x,
      nodeY: positionById.get(node.id).y,
    };
    group.classList.add("dragging");
    group.setPointerCapture(event.pointerId);
  });
  group.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.pointerId) {
      return;
    }
    const point = svgPoint(els.networkGraph, event.clientX, event.clientY);
    const next = {
      x: drag.nodeX + point.x - drag.startX,
      y: drag.nodeY + point.y - drag.startY,
    };
    positionById.set(node.id, next);
    state.nodePositions.set(node.id, next);
    group.setAttribute("transform", `translate(${next.x} ${next.y})`);
    updateGraphEdges(edgeEls, positionById, nodeById);
  });
  group.addEventListener("pointerup", (event) => {
    if (drag && event.pointerId === drag.pointerId) {
      drag = null;
      group.classList.remove("dragging");
      group.releasePointerCapture(event.pointerId);
    }
  });
  group.addEventListener("pointercancel", () => {
    drag = null;
    group.classList.remove("dragging");
  });
}

function updateGraphEdges(edgeEls, positionById, nodeById) {
  for (const edge of edgeEls) {
    const from = positionById.get(edge.dataset.from);
    const to = positionById.get(edge.dataset.to);
    const fromNode = nodeById.get(edge.dataset.from);
    const toNode = nodeById.get(edge.dataset.to);
    if (!from || !to || !fromNode || !toNode) {
      continue;
    }
    const endpoints = edgeEndpoints(from, to, fromNode, toNode);
    edge.setAttribute("x1", endpoints.x1);
    edge.setAttribute("y1", endpoints.y1);
    edge.setAttribute("x2", endpoints.x2);
    edge.setAttribute("y2", endpoints.y2);
  }
}

function edgeEndpoints(from, to, fromNode, toNode) {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const distance = Math.max(1, Math.hypot(dx, dy));
  const fromPad = Math.min(fromNode.width, fromNode.height) / 2;
  const toPad = Math.min(toNode.width, toNode.height) / 2;
  return {
    x1: from.x + (dx / distance) * fromPad,
    y1: from.y + (dy / distance) * fromPad,
    x2: to.x - (dx / distance) * toPad,
    y2: to.y - (dy / distance) * toPad,
  };
}

function renderNetworkDetail(model, node) {
  if (!node) {
    els.networkDetail.innerHTML = '<div class="detail-empty">Select a role, agent, concern, or task node.</div>';
    return;
  }
  if (node.type === "agent" || node.type === "orchestrator") {
    const agent = node.data;
    const task = model.taskById.get(agent.current_task);
    els.networkDetail.innerHTML = `
      <div class="detail-title">${escapeHtml(agent.display_name || agent.id)}</div>
      <div class="detail-meta">${escapeHtml(agent.role)} / ${escapeHtml(agent.status)}</div>
      <dl class="detail-grid">
        <dt>Agent</dt><dd>${escapeHtml(agent.id)}</dd>
        <dt>Task</dt><dd>${escapeHtml(agent.current_task || "none")}</dd>
        <dt>Concern</dt><dd>${escapeHtml(task ? taskConcern(task) : "none")}</dd>
      </dl>
    `;
    return;
  }
  if (node.type === "role") {
    const agents = model.agentsByRole.get(node.data.role) || [];
    els.networkDetail.innerHTML = `
      <div class="detail-title">${escapeHtml(roleLabel(node.data.role))}</div>
      <div class="detail-meta">${agents.length} agent${agents.length === 1 ? "" : "s"}</div>
      <div class="territory-task-list">${agents.map((agent) => `<span class="task-chip"><span>${escapeHtml(agent.display_name || agent.id)}</span><small>${escapeHtml(agent.status)}</small></span>`).join("")}</div>
    `;
    return;
  }
  if (node.type === "concern") {
    const concern = node.data;
    els.networkDetail.innerHTML = `
      <div class="detail-title">${escapeHtml(concern.label)}</div>
      <div class="detail-meta">${escapeHtml(concern.territory.display_name)} / ${concern.tasks.length} task${concern.tasks.length === 1 ? "" : "s"}</div>
      <div class="territory-task-list">${concern.tasks.map((task) => taskChip(task, model.criticalIds.has(task.id))).join("")}</div>
    `;
    wireTaskChips(els.networkDetail);
    return;
  }
  if (node.type === "task") {
    const task = node.data;
    const docs = connectedDocs(task);
    els.networkDetail.innerHTML = `
      <div class="detail-title">${escapeHtml(task.title)}</div>
      <div class="detail-meta">${escapeHtml(task.id)} / ${docs.length} connected doc${docs.length === 1 ? "" : "s"}</div>
      <dl class="detail-grid">
        <dt>Status</dt><dd>${escapeHtml(task.state)}</dd>
        <dt>Concern</dt><dd>${escapeHtml(taskConcern(task))}</dd>
        <dt>Agent</dt><dd>${escapeHtml(task.assigned_to || "unassigned")}</dd>
        <dt>Tags</dt><dd>${escapeHtml(taskTags(task).join(", ") || "none")}</dd>
        <dt>Docs</dt><dd>${escapeHtml(docs.map((doc) => doc.label || doc.path).join(", ") || "none")}</dd>
      </dl>
    `;
  }
}

function svgEl(name, attributes = {}) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) {
    el.setAttribute(key, value);
  }
  return el;
}

function svgPoint(svg, clientX, clientY) {
  const point = svg.createSVGPoint();
  point.x = clientX;
  point.y = clientY;
  return point.matrixTransform(svg.getScreenCTM().inverse());
}

function renderGantt(tasks, criticalPath) {
  const criticalIds = new Set(criticalPath.map((task) => task.id));
  els.criticalCount.textContent = criticalIds.size;
  els.gantt.replaceChildren(...tasks.map((task, index) => {
    const row = document.createElement("div");
    row.className = "gantt-row";
    const left = 8 + ((index % 4) * 12);
    const width = task.state === "done" ? 76 : task.state === "in_progress" ? 58 : 42;
    const deps = task.dependencies || [];
    row.innerHTML = `
      <div>
        <div class="gantt-label">${escapeHtml(task.id)}</div>
        <div class="gantt-deps">${deps.length ? `deps: ${escapeHtml(deps.join(", "))}` : "deps: none"}</div>
      </div>
      <div class="gantt-track">
        <div class="gantt-bar ${escapeHtml(task.state)} ${criticalIds.has(task.id) ? "critical" : ""}" style="left:${left}%;width:${width}%;"></div>
      </div>
    `;
    return row;
  }));
}

function renderAgents(agents) {
  els.agentCount.textContent = agents.length;
  els.agents.replaceChildren(...agents.map((agent) => {
    const card = document.createElement("article");
    card.className = "agent-card";
    card.innerHTML = `
      <div class="agent-header">
        <div class="agent-id">${escapeHtml(agent.id)}</div>
        <span class="status ${escapeHtml(agent.status)}">${escapeHtml(agent.status)}</span>
      </div>
      <div class="agent-meta">${escapeHtml(agent.role)} / ${escapeHtml(agent.current_task || "no task")}</div>
    `;
    return card;
  }));
}

function renderTasks(tasks) {
  els.taskCount.textContent = tasks.length;
  els.tasks.replaceChildren(...tasks.map((task) => {
    const row = document.createElement("button");
    row.type = "button";
    row.className = `task-row ${task.id === state.selectedTaskId ? "selected" : ""}`;
    row.dataset.taskId = task.id;
    row.addEventListener("click", () => showTask(task.id, true));
    row.innerHTML = `
      <div class="task-main">
        <div class="task-id">${escapeHtml(task.id)}</div>
        <span class="state ${escapeHtml(task.state)}">${escapeHtml(task.state)}</span>
      </div>
      <div class="task-meta">${escapeHtml(task.priority)} / ${escapeHtml(task.assigned_to || "unassigned")} / ${escapeHtml(taskConcern(task))} / ${connectedDocs(task).length} docs</div>
    `;
    return row;
  }));
}

function renderMessages(messages) {
  els.messageCount.textContent = messages.length;
  if (messages.length === 0) {
    els.messages.innerHTML = '<div class="detail-empty">No messages yet.</div>';
    return;
  }
  els.messages.replaceChildren(...messages.map((message) => {
    const row = document.createElement("article");
    row.className = "message-row";
    row.innerHTML = `
      <div class="message-main">
        <div class="message-subject">${escapeHtml(message.subject)}</div>
        <span class="pill">${escapeHtml(message.priority)}</span>
      </div>
      <div class="message-meta">${escapeHtml(message.from_agent)} &rarr; ${escapeHtml(message.to_agent || "broadcast")} / ${formatTime(message.created_at)}</div>
    `;
    return row;
  }));
}

async function showTask(taskId, updateSelection) {
  if (updateSelection) {
    state.selectedTaskId = taskId;
    document.querySelectorAll(".task-row").forEach((row) => row.classList.remove("selected"));
    document.querySelectorAll(`.task-row[data-task-id="${CSS.escape(taskId)}"]`).forEach((row) => row.classList.add("selected"));
  }
  const task = await api(`/tasks/${encodeURIComponent(taskId)}`);
  const docs = await loadDocPreviews(connectedDocs(task));
  renderTaskDetail(task, docs);
}

function renderTaskDetail(task, docs) {
  const summary = task.evidence?.summary || docs.find((doc) => doc.preview?.excerpt)?.preview?.excerpt || task.title;
  const headings = task.evidence?.headings || docs.flatMap((doc) => doc.preview?.headings || []).slice(0, 8);
  els.taskDetail.innerHTML = `
    <div class="detail-title">${escapeHtml(task.title)}</div>
    <div class="detail-meta">${escapeHtml(task.id)} / ${docs.length} connected doc${docs.length === 1 ? "" : "s"}</div>
    <p class="task-summary">${escapeHtml(summary || "No summary available.")}</p>
    <dl class="detail-grid">
      <dt>State</dt><dd>${escapeHtml(task.state)}</dd>
      <dt>Priority</dt><dd>${escapeHtml(task.priority)}</dd>
      <dt>Assigned</dt><dd>${escapeHtml(task.assigned_to || "unassigned")}</dd>
      <dt>Concern</dt><dd>${escapeHtml(taskConcern(task))}</dd>
      <dt>Territory</dt><dd>${escapeHtml(task.territory_id || "none")}</dd>
      <dt>Tags</dt><dd>${escapeHtml(taskTags(task).join(", ") || "none")}</dd>
      <dt>Deps</dt><dd>${escapeHtml(task.dependencies.length ? task.dependencies.join(", ") : "none")}</dd>
      <dt>Outline</dt><dd>${escapeHtml(headings.length ? headings.join(" / ") : "none")}</dd>
    </dl>
    <div class="doc-section">
      <div class="section-label">Connected Docs</div>
      ${renderDocCards(docs)}
    </div>
    <details class="evidence-details">
      <summary>Evidence JSON</summary>
      <code>${escapeHtml(JSON.stringify(task.evidence, null, 2))}</code>
    </details>
  `;
}

async function loadDocPreviews(docs) {
  return Promise.all(docs.map(async (doc) => {
    if (!doc.path) {
      return { ...doc, preview: null };
    }
    if (state.docPreviewCache.has(doc.path)) {
      return { ...doc, preview: state.docPreviewCache.get(doc.path) };
    }
    try {
      const preview = await api(`/docs/preview?path=${encodeURIComponent(doc.path)}`);
      state.docPreviewCache.set(doc.path, preview);
      return { ...doc, preview };
    } catch (error) {
      return { ...doc, preview: { path: doc.path, exists: false, title: null, headings: [], excerpt: error.message } };
    }
  }));
}

function renderDocCards(docs) {
  if (!docs.length) {
    return '<div class="detail-empty">No connected documents recorded for this task yet.</div>';
  }
  return `
    <div class="doc-list">
      ${docs.map((doc) => {
        const preview = doc.preview || {};
        const title = doc.label || preview.title || doc.path;
        const headings = preview.headings?.length ? preview.headings.slice(0, 4).join(" / ") : "";
        const excerpt = preview.exists === false
          ? "Document path is recorded but the file is not present in this checkout."
          : preview.excerpt || "No preview text available.";
        return `
          <article class="doc-card ${preview.exists === false ? "missing" : ""}">
            <div class="doc-card-header">
              <span>${escapeHtml(title)}</span>
              <small>${escapeHtml(doc.kind || "doc")}</small>
            </div>
            <div class="doc-path">${escapeHtml(doc.path || "no path")}</div>
            ${headings ? `<div class="doc-headings">${escapeHtml(headings)}</div>` : ""}
            <p class="doc-excerpt">${escapeHtml(excerpt)}</p>
          </article>
        `;
      }).join("")}
    </div>
  `;
}

function groupTasksByTerritory(tasks) {
  const grouped = new Map();
  for (const task of tasks) {
    if (!task.territory_id) {
      continue;
    }
    if (!grouped.has(task.territory_id)) {
      grouped.set(task.territory_id, []);
    }
    grouped.get(task.territory_id).push(task);
  }
  return grouped;
}

function mapViewBox() {
  if (!state.selectedTerritoryId) {
    return window.ITALY_VIEWBOX || "0 0 760 940";
  }
  const bounds = window.TERRITORY_BOUNDS?.[state.selectedTerritoryId];
  if (!bounds) {
    return window.ITALY_VIEWBOX || "0 0 760 940";
  }
  const [minX, minY, maxX, maxY] = bounds;
  const pad = 42;
  return `${Math.max(0, minX - pad)} ${Math.max(0, minY - pad)} ${maxX - minX + pad * 2} ${maxY - minY + pad * 2}`;
}

function mapCentroid(territoryId, territory) {
  return window.TERRITORY_CENTROIDS?.[territoryId] || (
    territory?.centroid_x != null && territory?.centroid_y != null
      ? [territory.centroid_x, territory.centroid_y]
      : null
  );
}

function taskMapPoint(task, model) {
  if (!task.territory_id) {
    return null;
  }
  const territory = model.territoryById.get(task.territory_id);
  const base = mapCentroid(task.territory_id, territory);
  if (!base) {
    return null;
  }
  const tasks = model.tasksByTerritory.get(task.territory_id) || [];
  const index = Math.max(0, tasks.findIndex((item) => item.id === task.id));
  const provinces = window.TERRITORY_PROVINCES?.[task.territory_id] || [];
  const province = provinces.length ? provinces[hashString(task.id) % provinces.length] : null;
  const anchor = province?.centroid || base;
  const dense = state.selectedTerritoryId === task.territory_id;
  const angle = (hashString(`${task.id}:angle`) % 360) * Math.PI / 180;
  const ring = dense ? 8 + (index % 4) * 5 : 7 + (index % 3) * 4;
  return [
    Number(anchor[0]) + Math.cos(angle) * ring,
    Number(anchor[1]) + Math.sin(angle) * ring,
  ];
}

function concernState(tasks) {
  const stateOrder = ["needs_remediation", "blocked", "in_progress", "todo", "done"];
  return stateOrder.find((stateName) => tasks.some((task) => task.state === stateName)) || "todo";
}

function roleLabel(role) {
  return role
    .split(/[_-]/)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function distribute(count, min, max) {
  if (count <= 1) {
    return [(min + max) / 2];
  }
  const step = (max - min) / (count - 1);
  return Array.from({ length: count }, (_, index) => min + index * step);
}

function hashString(value) {
  let hash = 2166136261;
  for (let index = 0; index < value.length; index += 1) {
    hash ^= value.charCodeAt(index);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function compactLabel(value, maxLength) {
  const text = String(value);
  if (text.length <= maxLength) {
    return text;
  }
  return `${text.slice(0, Math.max(1, maxLength - 3))}...`;
}

function connectedDocs(task) {
  const docs = [];
  if (task.brief_path) {
    docs.push({ kind: "brief", label: "Task brief", path: task.brief_path });
  }
  const evidenceDocs = Array.isArray(task.evidence?.docs) ? task.evidence.docs : [];
  for (const doc of evidenceDocs) {
    const normalized = normalizeDocRef(doc);
    if (normalized.path) {
      docs.push(normalized);
    }
  }
  const seen = new Set();
  return docs.filter((doc) => {
    const key = doc.path;
    if (seen.has(key)) {
      return false;
    }
    seen.add(key);
    return true;
  });
}

function normalizeDocRef(doc) {
  if (typeof doc === "string") {
    return { kind: "doc", label: doc.split("/").at(-1), path: doc };
  }
  return {
    kind: doc?.kind || "doc",
    label: doc?.label || doc?.title || doc?.path?.split("/").at(-1) || "Document",
    path: doc?.path || "",
  };
}

function taskTags(task) {
  return Array.isArray(task.evidence?.tags) ? task.evidence.tags : [];
}

function taskConcern(task) {
  return task.evidence?.concern || task.territory_id || "no concern";
}

function taskChip(task, critical = false) {
  return `
    <span class="task-chip ${critical ? "critical" : ""}" data-task-id="${escapeHtml(task.id)}" role="button" tabindex="0" title="${escapeHtml(task.title)}">
      <span>${escapeHtml(task.id)}</span>
      <small>${escapeHtml(task.state)} / ${connectedDocs(task).length} docs</small>
    </span>
  `;
}

function wireTaskChips(root) {
  root.querySelectorAll(".task-chip[data-task-id]").forEach((chip) => {
    if (chip.dataset.wired === "true") {
      return;
    }
    chip.dataset.wired = "true";
    const open = (event) => {
      event.stopPropagation();
      showTask(chip.dataset.taskId, true);
    };
    chip.addEventListener("click", open);
    chip.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open(event);
      }
    });
  });
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function formatTime(epochMs) {
  return new Date(epochMs).toLocaleTimeString();
}

refresh();
connectEvents();

function connectEvents() {
  if (state.socket) {
    state.socket.close();
  }
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  state.socket = new WebSocket(`${protocol}//${window.location.host}/events`);
  state.socket.addEventListener("open", () => {
    els.lastUpdated.textContent = "Live";
  });
  state.socket.addEventListener("message", () => {
    refresh();
  });
  state.socket.addEventListener("close", () => {
    window.clearTimeout(state.reconnectTimer);
    state.reconnectTimer = window.setTimeout(connectEvents, 2000);
  });
  state.socket.addEventListener("error", () => {
    state.socket.close();
  });
}
