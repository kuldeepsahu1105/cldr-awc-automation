"use strict";

const token = location.hash.slice(1) || sessionStorage.getItem("operations-token") || "";
if (token) sessionStorage.setItem("operations-token", token);
history.replaceState(null, "", location.pathname);
const elements = Object.fromEntries([
  "operations", "filter", "operation-title", "operation-description", "operation-kind",
  "operation-form", "input-fields", "config-field", "vars-field", "method-field", "config", "vars", "method",
  "confirmation-field", "confirmation", "run-button", "form-error", "record-name", "record-status", "output"
].map(id => [id, document.getElementById(id)]));
let operations = [];
let selected = null;
let running = false;
let pollTimer = null;

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {"X-Operations-Token": token, ...(options.headers || {})},
    cache: "no-store"
  });
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "The local interface returned an error.");
  return body;
}

function renderIndex() {
  elements.operations.replaceChildren();
  const query = elements.filter.value.trim().toLowerCase();
  for (const group of ["CCF", "AWC"]) {
    const list = operations.filter(item => item.group === group && item.label.toLowerCase().includes(query));
    if (!list.length) continue;
    const heading = document.createElement("h2");
    heading.textContent = group;
    elements.operations.append(heading);
    for (const operation of list) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "operation";
      button.textContent = operation.label;
      button.setAttribute("aria-pressed", String(selected?.id === operation.id));
      button.addEventListener("click", () => select(operation));
      elements.operations.append(button);
    }
  }
  if (!elements.operations.childElementCount) {
    const empty = document.createElement("p");
    empty.textContent = "No matching operations.";
    elements.operations.append(empty);
  }
}

function select(operation) {
  selected = operation;
  elements["operation-title"].textContent = operation.label;
  elements["operation-description"].textContent = operation.modifies
    ? "Review the input and confirm before making changes."
    : "This operation reads the selected environment.";
  elements["operation-kind"].textContent = operation.modifies ? "CHANGE" : "READ ONLY";
  elements["input-fields"].disabled = running;
  elements["config-field"].hidden = !["config", "env", "env-vars"].includes(operation.input);
  elements["vars-field"].hidden = !["vars", "env-vars", "method"].includes(operation.input);
  elements["method-field"].hidden = operation.input !== "method";
  elements["confirmation-field"].hidden = !operation.modifies;
  elements.confirmation.checked = false;
  elements["form-error"].textContent = "";
  renderIndex();
}

function renderJob(job) {
  running = job?.status === "running";
  elements["input-fields"].disabled = !selected || running;
  if (!job) return;
  elements["record-name"].textContent = operations.find(item => item.id === job.operation)?.label || job.operation;
  elements["record-status"].textContent = running ? "RUNNING" : job.exit_code === 0 ? "COMPLETE" : "FAILED";
  elements["record-status"].dataset.state = running ? "running" : job.exit_code === 0 ? "complete" : "failed";
  elements.output.textContent = job.error || job.output || (running ? "Waiting for output…" : "No output.");
}

async function refreshJob() {
  try {
    const result = await request("/api/run");
    renderJob(result.job);
    if (running) pollTimer = window.setTimeout(refreshJob, 1200);
  } catch (error) {
    elements["form-error"].textContent = error.message;
  }
}

elements.filter.addEventListener("input", renderIndex);
elements["operation-form"].addEventListener("submit", async event => {
  event.preventDefault();
  if (!selected || running) return;
  if (selected.modifies && !elements.confirmation.checked) {
    elements["form-error"].textContent = "Confirm the infrastructure change before running it.";
    return;
  }
  elements["form-error"].textContent = "";
  const body = JSON.stringify({
    operation: selected.id, config: elements.config.value,
    vars: elements.vars.value.split("\n").map(value => value.trim()).filter(Boolean),
    method: elements.method.value, confirmed: elements.confirmation.checked
  });
  elements.confirmation.checked = false;
  running = true;
  elements["input-fields"].disabled = true;
  if (pollTimer) window.clearTimeout(pollTimer);
  try {
    await request("/api/run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body
    });
    await refreshJob();
  } catch (error) {
    running = false;
    elements["input-fields"].disabled = false;
    elements["form-error"].textContent = `${error.message} Check the execution record and target before retrying.`;
  }
});

async function start() {
  if (!token) throw new Error("Open the private URL printed by the local interface command.");
  const data = await request("/api/operations");
  operations = data.operations;
  renderIndex();
  await refreshJob();
}
start().catch(error => {
  elements.operations.replaceChildren();
  const message = document.createElement("p");
  message.textContent = error.message;
  elements.operations.append(message);
});
