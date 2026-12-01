"use strict";

const benchmarkApi = "/api/v1/benchmarks";
const get = (id) => document.getElementById(id);
const reportPicker = get("benchmark-run");
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const dateOnlyFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });
const modes = {
    mock: ["Mock benchmark", "Deterministic provider and telemetry fixtures."],
    benchmark: ["Live model benchmark", "Gemini with seeded telemetry and live diagnostic queries."],
    smoke_suite: ["Live service run", "Gemini with telemetry from faults injected into the isolated services."],
};
const grades = {
    CORRECT: ["Correct", "verified"],
    PARTIAL: ["Partial", "warning"],
    INCORRECT: ["Incorrect", "critical"],
    INCONCLUSIVE: ["Inconclusive", "inconclusive"],
};
const failureStages = {
    FAULT_INJECTION_FAILURE: "Fault injection failed",
    INCIDENT_GENERATION_FAILURE: "Incident detection failed",
    TELEMETRY_COLLECTION_FAILURE: "Evidence collection failed",
    GEMINI_API_FAILURE: "Model provider request failed",
    AGENT_DIAGNOSIS_FAILURE: "Investigation failed",
    EVALUATOR_FAILURE: "Evaluation failed",
    setup: "Scenario setup failed",
    fault: "Fault injection failed",
    detection: "Incident detection failed",
    evidence: "Evidence collection failed",
    investigation: "Investigation failed",
    recovery: "Recovery verification failed",
    postmortem: "Postmortem verification failed",
};
let pendingRequest;

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function sourceFor(run) {
    return modes[run.mode === "mock" ? "mock" : run.source];
}

function runLabel(run) {
    const date = run.timestamp
        ? (run.date_only ? dateOnlyFormat : dateFormat).format(new Date(run.timestamp))
        : run.run_id;
    return `${sourceFor(run)[0]} · ${date} · ${run.total_scenarios} scenarios`;
}

function showMessage(text) {
    get("benchmark-message").textContent = text;
    get("benchmark-message").hidden = !text;
}

function chip(label, tone) {
    return element("span", label, tone ? `chip ${tone}` : "chip");
}

function scenarioRow(result) {
    const row = element("tr");
    const scenario = element("th", result.name);
    scenario.scope = "row";
    scenario.append(element("span", result.service, "muted"));

    const diagnosis = element("td");
    diagnosis.append(chip(...(grades[result.correctness] || ["Not evaluated", ""])));
    if (result.failure_stage) {
        diagnosis.append(element("p", failureStages[result.failure_stage] || "Scenario run failed", "muted"));
    }
    if (result.diagnosis) diagnosis.append(element("p", result.diagnosis));

    const confidence = result.confidence?.toLowerCase();
    const confidenceText = confidence ? confidence.charAt(0).toUpperCase() + confidence.slice(1) : "Not recorded";
    const validation = element("td");
    if (result.validation_passed == null) validation.textContent = "Not recorded";
    else validation.append(result.validation_passed ? chip("Passed", "verified") : chip("Failed", "critical"));
    row.append(scenario, diagnosis, element("td", confidenceText), validation, element("td", result.tool_calls_count ?? "Not recorded"));
    return row;
}

function renderReport(report) {
    const [source, method] = sourceFor(report);
    get("run-mode").textContent = report.mode === "mock" ? "Mock" : "Live";
    get("run-source").textContent = source;
    get("run-method").textContent = method;

    const counts = {};
    let failures = 0;
    let validationRecorded = 0;
    let validationPassed = 0;
    for (const result of report.scenarios) {
        const grade = result.correctness || "not_evaluated";
        counts[grade] = (counts[grade] || 0) + 1;
        if (result.failure_stage) failures += 1;
        if (result.validation_passed != null) validationRecorded += 1;
        if (result.validation_passed === true) validationPassed += 1;
    }
    const stats = [["Correct", `${counts.CORRECT || 0} / ${report.total_scenarios}`], ["Partial", counts.PARTIAL || 0],
        ["Incorrect", counts.INCORRECT || 0], ["Inconclusive", counts.INCONCLUSIVE || 0],
        ["Not evaluated", counts.not_evaluated || 0], ["Run failures", failures]];
    get("benchmark-counts").replaceChildren(...stats.map(([label, value]) => {
        const counter = element("div");
        counter.append(element("dt", label), element("dd", value));
        return counter;
    }));
    get("benchmark-validation").textContent = validationRecorded
        ? `Evidence validation passed for ${validationPassed} of ${validationRecorded} scenarios with a recorded validation result.`
        : "Evidence validation results were not recorded for this run.";
    get("benchmark-scenarios").replaceChildren(...report.scenarios.map(scenarioRow));
    get("benchmark-report").hidden = false;
}

async function read(url, signal) {
    const response = await fetch(url, { cache: "no-store", signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
}

async function updateBenchmarks(refreshIndex) {
    pendingRequest?.abort();
    const request = new AbortController();
    pendingRequest = request;
    get("benchmark-report").hidden = true;
    showMessage(refreshIndex ? "Loading benchmark runs…" : "Loading benchmark results…");

    try {
        if (refreshIndex) {
            const index = await read(benchmarkApi, request.signal);
            if (request.signal.aborted) return;
            const warning = get("benchmark-warning");
            warning.hidden = index.unreadable_count === 0;
            warning.textContent = `Could not read ${index.unreadable_count} saved ${index.unreadable_count === 1 ? "report" : "reports"}.`;
            reportPicker.replaceChildren(...index.runs.map((run) => {
                const option = element("option", runLabel(run));
                option.value = run.run_id;
                return option;
            }));
            get("run-toolbar").hidden = index.runs.length === 0;
            if (!index.runs.length) {
                showMessage("No saved benchmark runs are available.");
                return;
            }
            const requested = new URLSearchParams(window.location.search).get("run");
            if (index.runs.some((run) => run.run_id === requested)) reportPicker.value = requested;
        }
        const runId = reportPicker.value;
        const report = await read(`${benchmarkApi}/${encodeURIComponent(runId)}`, request.signal);
        if (request.signal.aborted) return;
        const url = new URL(window.location.href);
        url.searchParams.set("run", runId);
        history.replaceState(null, "", url);
        renderReport(report);
        showMessage("");
    } catch (error) {
        if (!request.signal.aborted) showMessage("Could not load benchmark results. Use Refresh to try again.");
    }
}

reportPicker.addEventListener("change", () => updateBenchmarks(false));
get("refresh-runs").addEventListener("click", () => updateBenchmarks(true));
updateBenchmarks(true);
