"use strict";

const api = "/api/v1/incidents";
const pageSize = 12;
const get = (id) => document.getElementById(id);
const filters = [...document.querySelectorAll("[data-state]")];
const mobile = window.matchMedia("(max-width: 46rem)");
const dateFormat = new Intl.DateTimeFormat(undefined, {
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit", second: "2-digit", timeZoneName: "short",
});
let state = "";
let offset = 0;
let selectedId = currentIncident();
let listRequest;
let detailRequest;

function currentIncident() {
    return new URLSearchParams(window.location.search).get("incident") || "";
}

function incidentUrl(id) {
    const url = new URL(window.location.href);
    if (id) url.searchParams.set("incident", id);
    else url.searchParams.delete("incident");
    url.hash = "";
    return url;
}

function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function dateTime(stamp, className) {
    const time = element("time", dateFormat.format(new Date(stamp)), className);
    time.dateTime = stamp;
    return time;
}

function chip(label, tone = "") {
    const badge = element("span", label, "chip");
    if (tone) badge.classList.add(tone);
    return badge;
}

function statusChip(status) {
    return status === "OPEN" ? chip("Open", "open") : chip("Resolved", "resolved");
}

function severityChip(severity) {
    const level = severity.toLowerCase();
    const tone = ["critical", "warning"].includes(level) ? level : "";
    return chip(severity.charAt(0).toUpperCase() + severity.slice(1), tone);
}

function message(id, text, retry) {
    const node = get(id);
    node.replaceChildren(text);
    node.hidden = !text;
    if (retry) {
        const button = element("button", "Try again", "control");
        button.type = "button";
        button.addEventListener("click", retry);
        node.append(button);
    }
}

async function read(url, signal) {
    const response = await fetch(url, { signal, cache: "no-store" });
    if (!response.ok) {
        const error = new Error("Incident records are unavailable");
        error.status = response.status;
        throw error;
    }
    return response.json();
}

function markSelection() {
    for (const link of get("incidents").querySelectorAll("a")) {
        if (link.dataset.incident === selectedId) link.setAttribute("aria-current", "true");
        else link.removeAttribute("aria-current");
    }
}

function selectIncident(id, historyMethod = "pushState", focus = false) {
    if (id !== currentIncident()) history[historyMethod](null, "", incidentUrl(id));
    selectedId = id;
    markSelection();
    loadDetail(focus);
}

function incidentRow(incident) {
    const row = element("li");
    const link = element("a", null, "incident-link");
    link.href = incidentUrl(incident.incident_id);
    link.dataset.incident = incident.incident_id;
    link.addEventListener("click", (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        selectIncident(incident.incident_id, "pushState", true);
    });
    const line = element("span", null, "incident-line");
    line.append(element("span", incident.service, "incident-service"), statusChip(incident.status));
    link.append(line, element("span", incident.title, "incident-title"), dateTime(incident.detected_at, "incident-time"));
    row.append(link);
    return row;
}

async function loadList() {
    listRequest?.abort();
    const request = new AbortController();
    listRequest = request;
    const params = new URLSearchParams({ limit: pageSize, offset });
    if (state) params.set("state", state);
    const list = get("incident-list");
    list.setAttribute("aria-busy", "true");
    get("incidents").replaceChildren();
    get("pagination").hidden = true;
    message("list-message", "Loading incidents…");

    try {
        const page = await read(`${api}?${params}`, request.signal);
        if (request.signal.aborted) return;
        get("incidents").replaceChildren(...page.incidents.map(incidentRow));
        message("list-message", page.incidents.length ? "" : "No incidents match this view.");
        get("pagination").hidden = offset === 0 && !page.has_more;
        get("previous").disabled = offset === 0;
        get("next").disabled = !page.has_more;
        get("page-number").textContent = `Page ${offset / pageSize + 1}`;
        if (!selectedId && page.incidents.length) selectIncident(page.incidents[0].incident_id, "replaceState");
        else markSelection();
    } catch (error) {
        if (!request.signal.aborted) message("list-message", "Could not load incidents.", loadList);
    } finally {
        if (!request.signal.aborted) list.removeAttribute("aria-busy");
    }
}

function evidenceId(id) {
    return `evidence-${id}`;
}

function evidenceLink(id, label = id) {
    const link = element("a", label);
    const target = evidenceId(id);
    link.href = `#${encodeURIComponent(target)}`;
    link.addEventListener("click", (event) => {
        const record = get(target);
        if (!record || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        record.open = true;
        record.querySelector("summary").focus({ preventScroll: true });
        record.scrollIntoView({ block: "nearest" });
    });
    return link;
}

function section(title, className) {
    const node = element("section", null, className);
    node.append(element("h3", title));
    return node;
}

function bulletList(items) {
    const list = element("ul");
    for (const item of items) list.append(element("li", item));
    return list;
}

function diagnosisSection(diagnosis) {
    const node = section("Diagnosis", "outcome");
    const investigation = diagnosis.investigation;
    if (!investigation) {
        const label = diagnosis.status === "unsubstantiated" ? "Unsubstantiated" : "Not recorded";
        node.append(chip(label), element("p", diagnosis.reason, "muted"));
        return node;
    }
    const badges = element("div", null, "chips");
    if (diagnosis.status === "inconclusive") badges.append(chip("Inconclusive", "inconclusive"));
    const confidence = investigation.confidence.toLowerCase();
    badges.append(chip(`${confidence[0].toUpperCase()}${confidence.slice(1)} confidence`));
    node.append(badges);
    if (diagnosis.status === "reported") node.append(element("p", investigation.summary));
    if (investigation.confidence_justification) node.append(element("p", investigation.confidence_justification, "muted"));
    if (investigation.evidence_ids.length) {
        const links = element("div", null, "citations");
        links.append(...investigation.evidence_ids.map((id) => evidenceLink(id)));
        node.append(element("h4", "Cited evidence"), links);
    }
    if (investigation.alternative_hypotheses.length) {
        node.append(element("h4", "Alternative explanations"), bulletList(investigation.alternative_hypotheses));
    }
    if (investigation.missing_evidence.length) {
        node.append(element("h4", "Missing evidence"), bulletList(investigation.missing_evidence));
    }
    if (investigation.recommended_next_action) {
        node.append(element("h4", "Suggested follow-up"), element("p", investigation.recommended_next_action));
    }
    return node;
}

function recoverySection(incident) {
    const node = section("Recovery", "outcome");
    const recovery = incident.recovery;
    if (recovery.status === "verified") {
        node.append(chip("Verified", "verified"), bulletList(recovery.checks));
        const link = element("p");
        link.append(evidenceLink(recovery.evidence_id, "View recovery evidence"));
        node.append(link);
    } else if (incident.status === "OPEN") {
        node.append(chip("Incident open"), element("p", "Recovery has yet to be verified.", "muted"));
    } else {
        node.append(chip("Not recorded"), element("p", "No recovery check was saved.", "muted"));
    }
    return node;
}

function formatDuration(seconds) {
    const total = Math.floor(seconds);
    if (seconds > 0 && total === 0) return "<1 s";
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor(total % 3600 / 60);
    const parts = [];
    if (hours) parts.push(`${hours} h`);
    if (minutes) parts.push(`${minutes} min`);
    if (total % 60 || !parts.length) parts.push(`${total % 60} s`);
    return parts.join(" ");
}

function impactSection(incident) {
    const node = section("Impact", "outcome");
    const { duration_seconds, metrics } = incident.impact;
    const facts = element("dl", null, "facts impact-facts");
    const duration = duration_seconds != null
        ? formatDuration(duration_seconds)
        : incident.status === "OPEN" ? "Ongoing" : "Not recorded";
    const fields = [
        ["Incident duration", duration],
        ["Affected requests or jobs (incident total)", "Not measured"],
    ];
    for (const [label, value] of fields) {
        const field = element("div");
        field.append(element("dt", label), element("dd", value));
        facts.append(field);
    }
    node.append(facts, element("p", "Duration runs from detection to resolution.", "impact-note muted"));
    if (!metrics.length) {
        node.append(element("p", "No service impact metrics are defined for this service.", "muted"));
        return node;
    }

    node.append(element("h4", "Highest saved samples"));
    const list = element("ul", null, "impact-metrics");
    const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });
    for (const metric of metrics) {
        const row = element("li");
        const value = metric.value == null ? "Not measured" : `${number.format(metric.value)} ${metric.unit}`;
        row.append(element("strong", metric.label), element("span", value, "impact-value"));
        const context = element("div", null, "impact-note muted");
        if (metric.window_seconds) context.append(`Trailing ${metric.window_seconds / 60} min`);
        if (metric.timestamp) {
            if (metric.window_seconds) context.append(" · ");
            context.append(dateTime(metric.timestamp));
        }
        if (metric.evidence_id) {
            context.append(" · ", evidenceLink(metric.evidence_id, "View evidence"));
        }
        if (context.hasChildNodes()) row.append(context);
        list.append(row);
    }
    node.append(list);
    return node;
}

const checkTools = {
    query_prometheus_metric: "Prometheus metric",
    check_service_health: "Service health",
    check_service_alerts: "Service alerts",
};

const checkStatuses = {
    observed: ["Observation recorded", ""],
    inconclusive: ["Inconclusive", "inconclusive"],
    failed: ["Check failed", "critical"],
    blocked: ["Blocked", "warning"],
};

function investigationChecksSection(checks, evidence) {
    const node = section("Investigation checks");
    if (!checks?.length) {
        const text = checks == null
            ? "No investigation checks were saved for this incident."
            : "The saved investigation used existing evidence without running additional checks.";
        node.append(element("p", text, "muted"));
        return node;
    }

    const list = element("ol", null, "investigation-checks");
    const evidenceById = new Map(evidence.map((item) => [item.evidence_id, item]));
    for (const check of checks) {
        const entry = element("li", null, "investigation-check");
        const heading = element("div", null, "check-heading");
        const title = checkTools[check.tool_name] || "Diagnostic check";
        heading.append(element("h4", title), chip(...checkStatuses[check.status]));
        entry.append(heading);
        if (check.timestamp) entry.append(dateTime(check.timestamp, "check-time"));
        const record = evidenceById.get(check.evidence_id);
        if (record) entry.append(element("code", record.name, "check-target"));
        entry.append(element("p", check.summary));
        if (record) {
            const link = element("p", null, "check-link");
            link.append(evidenceLink(record.evidence_id, "View check evidence"));
            entry.append(link);
        }
        list.append(entry);
    }
    node.append(list);
    return node;
}

function timelineSection(events) {
    const node = section("Timeline");
    const list = element("ol", null, "timeline");
    for (const event of events) {
        const item = element("li");
        item.dataset.kind = event.kind;
        item.append(dateTime(event.timestamp));
        if (event.evidence_id) item.append(evidenceLink(event.evidence_id, event.summary));
        else item.append(document.createTextNode(event.summary));
        list.append(item);
    }
    node.append(list);
    return node;
}

function evidenceSection(records) {
    const node = section("Evidence");
    if (!records.length) {
        node.append(element("p", "No evidence was saved.", "muted"));
        return node;
    }
    const list = element("div", null, "evidence-list");
    for (const record of records) {
        const details = element("details", null, "evidence-record");
        details.id = evidenceId(record.evidence_id);
        const meta = element("div", null, "record-meta");
        meta.append(`${record.evidence_id} · ${record.source} · `, dateTime(record.timestamp));
        const value = typeof record.value === "string" ? record.value : JSON.stringify(record.value, null, 2);
        details.append(element("summary", record.name), meta, element("pre", value));
        list.append(details);
    }
    node.append(list);
    return node;
}

function detailHeader(incident) {
    const header = element("header", null, "detail-header");
    const back = element("a", "Back to incident list", "back-link");
    back.href = "#incident-list";
    const badges = element("div", null, "chips");
    badges.append(statusChip(incident.status), severityChip(incident.severity));
    const title = element("h2", incident.title);
    title.tabIndex = -1;
    header.append(back, badges, title, element("p", incident.incident_id, "incident-id muted"));
    if (incident.description) header.append(element("p", incident.description));
    const facts = element("dl", null, "facts");
    const fields = [
        ["Service", incident.service], ["Alert", incident.alert_name],
        ["Detected", dateTime(incident.detected_at)], ["Occurrences", String(incident.occurrences)],
    ];
    if (incident.resolved_at) fields.push(["Resolved", dateTime(incident.resolved_at)]);
    for (const [label, value] of fields) {
        const field = element("div");
        const data = element("dd");
        data.append(value);
        field.append(element("dt", label), data);
        facts.append(field);
    }
    header.append(facts);
    return header;
}

function renderDetail(incident) {
    const outcomes = element("div", null, "outcomes");
    outcomes.append(diagnosisSection(incident.diagnosis), recoverySection(incident));
    const body = element("div", null, "detail-body");
    body.append(
        ...(incident.impact ? [impactSection(incident)] : []),
        outcomes,
        investigationChecksSection(incident.investigation_checks, incident.evidence),
        timelineSection(incident.timeline),
        evidenceSection(incident.evidence),
    );
    get("detail").replaceChildren(detailHeader(incident), body);
}

async function loadDetail(focus = false) {
    detailRequest?.abort();
    const detail = get("detail");
    const region = get("incident-detail");
    detail.hidden = true;
    if (!selectedId) {
        region.removeAttribute("aria-busy");
        message("detail-message", "Select an incident to see its details.");
        return;
    }
    const request = new AbortController();
    detailRequest = request;
    region.setAttribute("aria-busy", "true");
    message("detail-message", "Loading incident…");
    try {
        const incident = await read(`${api}/${encodeURIComponent(selectedId)}`, request.signal);
        if (request.signal.aborted) return;
        renderDetail(incident);
        detail.hidden = false;
        message("detail-message", "");
        if (focus) {
            const title = detail.querySelector("h2");
            title.focus({ preventScroll: true });
            if (mobile.matches) region.scrollIntoView({ block: "start" });
            else detail.querySelector("header").scrollIntoView({ block: "nearest" });
        }
    } catch (error) {
        if (request.signal.aborted) return;
        if (error.status === 404) message("detail-message", "This incident could not be found.");
        else message("detail-message", "Could not load the incident.", loadDetail);
    } finally {
        if (!request.signal.aborted) region.removeAttribute("aria-busy");
    }
}

for (const filter of filters) {
    filter.addEventListener("click", () => {
        if (state === filter.dataset.state) return;
        state = filter.dataset.state;
        offset = 0;
        for (const button of filters) button.setAttribute("aria-pressed", String(button === filter));
        selectIncident("", "replaceState");
        loadList();
    });
}

for (const [id, shift] of [["previous", -pageSize], ["next", pageSize]]) {
    get(id).addEventListener("click", () => {
        offset += shift;
        selectIncident("", "replaceState");
        loadList();
    });
}

get("refresh").addEventListener("click", () => {
    loadList();
    loadDetail();
});

window.addEventListener("popstate", () => {
    const id = currentIncident();
    if (id === selectedId) return;
    selectedId = id;
    markSelection();
    loadDetail();
});

loadList();
if (selectedId) loadDetail();
