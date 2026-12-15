"use strict";

const topics = document.querySelector("#topics");
const modes = document.querySelector(".segments");
const results = document.querySelector("#results");
const repoList = document.querySelector("#repo-list");
const boardState = document.querySelector("#board-state");
const stateTitle = document.querySelector("#state-title");
const stateNote = document.querySelector("#state-note");
const retryButton = document.querySelector("#retry");
const loadButton = document.querySelector("#load-more");
const pagination = document.querySelector("#pagination");
const pageError = document.querySelector("#page-error");
const countLabel = document.querySelector("#results-count");
const announcement = document.querySelector("#announcement");
const numberFormat = new Intl.NumberFormat("en-US");
const decimalFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const scoreFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const dateFormat = new Intl.DateTimeFormat("en-US", { dateStyle: "medium", timeZone: "UTC" });
const languageColors = {
  C: "#a7abbb",
  CSS: "#aa89e8",
  Go: "#65cbdf",
  Java: "#e9a16b",
  JavaScript: "#e8ce6c",
  Python: "#7cb2df",
  Ruby: "#eb8b88",
  Rust: "#e9b38d",
  TypeScript: "#75a6de",
};

let topic = "all";
let discoveryTopic = "all";
let mode = "discovery";
let cursor = null;
let controller;
let readiness = null;

function dateLabel(value) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : dateFormat.format(date);
}

// Repository descriptions and names are external data. Render them as text nodes.
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function readFilters() {
  const params = new URLSearchParams(location.search);
  const requested = params.get("mode");
  // Older publications have only the Discovery and Historical modes.
  const weeklyAvailable = Boolean(readiness?.provenance?.weekly?.scored);
  mode = requested === "historical" || requested === "discovery" ? requested
    : weeklyAvailable ? "weekly" : "discovery";
  if (mode !== "historical") {
    const requestedTopic = params.get("topic");
    discoveryTopic = [...topics.querySelectorAll("button")].some((button) => button.dataset.topic === requestedTopic)
      ? requestedTopic
      : "all";
  }
  topic = mode === "historical" ? "all" : discoveryTopic;
}

function saveFilters() {
  const url = new URL(location.href);
  if (topic === "all") url.searchParams.delete("topic");
  else url.searchParams.set("topic", topic);
  url.searchParams.set("mode", mode);
  history.pushState(null, "", url);
}

function setSelection() {
  for (const button of topics.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.topic === topic));
    if (button.dataset.topic === topic) {
      document.querySelector("#results-title").textContent = button.textContent;
    }
  }
  for (const button of modes.querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
  }
  const historical = mode === "historical";
  topics.hidden = historical;
  const weekly = mode === "weekly";
  document.querySelector("#weekly-banner").hidden = !weekly;
  document.querySelector("#historical-banner").hidden = !historical;
  document.querySelector("#historical-title").textContent = "Historical WatchEvents";
  document.querySelector("#board-description").textContent = historical
    ? "Explore activity recorded in the GitHub public events archive."
    : weekly ? "Compare recent star counts across the sampled repositories."
    : "Explore tracked GitHub repositories using saved activity and star observations.";
  document.querySelector("#metric-heading").textContent = historical ? "Relative activity" : weekly ? "Retained stars" : "Discovery score";
}

function showBoardState(state, title, note) {
  boardState.dataset.state = state;
  boardState.hidden = false;
  stateTitle.textContent = title;
  stateNote.textContent = note;
  retryButton.hidden = state !== "error";
  repoList.hidden = true;
}

async function fetchJSON(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const error = new Error("Request failed");
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function loadStatus() {
  const indexState = document.querySelector("#index-state");
  const indexLabel = document.querySelector("#index-label");
  try {
    readiness = await fetchJSON("/api/status");
    document.querySelector('[data-mode="weekly"]').hidden = !readiness.provenance?.weekly?.scored;
    const refreshed = dateLabel(readiness.generated_at);
    indexState.dataset.state = readiness.ready ? "ready" : "empty";
    indexLabel.textContent = readiness.ready ? (refreshed ? "Indexed " + refreshed : "Index ready") : "Awaiting data";
  } catch {
    indexState.dataset.state = "error";
    indexLabel.textContent = "Index unavailable";
  }
}

function githubURL(value) {
  try {
    const url = new URL(value);
    // A public metadata URL becomes clickable only after validating the destination.
    if (url.protocol === "https:" && url.host === "github.com" && !url.username && !url.password) {
      return url.href;
    }
  } catch {
    return null;
  }
  return null;
}

function addLanguage(meta, language) {
  const node = element("span", null);
  const dot = element("i", "language-dot");
  dot.setAttribute("aria-hidden", "true");
  if (Object.hasOwn(languageColors, language)) dot.style.setProperty("--language-color", languageColors[language]);
  node.append(dot, language);
  meta.append(node);
}

function signedNumber(value) {
  return (value > 0 ? "+" : "") + numberFormat.format(value);
}

function appendRepository(row, rank) {
  const item = element("li", "repository");
  const rankTag = element("span", "repo-rank", String(rank).padStart(2, "0"));
  rankTag.setAttribute("aria-hidden", "true");
  const content = element("div", "repo-content");
  const name = String(row.full_name || "");
  const url = githubURL(row.url);
  const nameNode = element(url ? "a" : "span", "repo-name");
  if (url) {
    nameNode.href = url;
    nameNode.target = "_blank";
    nameNode.rel = "noopener noreferrer";
  }
  const delimiter = name.indexOf("/");
  if (delimiter !== -1) {
    nameNode.append(element("span", null, name.slice(0, delimiter + 1)), name.slice(delimiter + 1));
  } else {
    nameNode.textContent = name;
  }
  content.append(nameNode);
  const archivePlaceholder = "Historical public-event activity; repository may have moved or been removed.";
  if (row.description && row.description !== archivePlaceholder) {
    content.append(element("p", "repo-description", row.description));
  }

  const meta = element("div", "repo-meta");
  if (row.language) addLanguage(meta, row.language);
  if (Number.isFinite(row.stars)) meta.append(element("span", null, numberFormat.format(row.stars) + " stars"));

  const signals = row.signals || {};
  if (mode === "historical" && Number.isFinite(signals.target_events)) {
    const plural = signals.target_events === 1 ? " WatchEvent" : " WatchEvents";
    meta.append(element("span", null, numberFormat.format(signals.target_events) + plural));
  }
  if (mode === "discovery" && Number.isFinite(signals.net_stars) && Number.isFinite(signals.observed_days)) {
    const days = decimalFormat.format(signals.observed_days);
    const unit = Number(days) === 1 ? " day" : " days";
    meta.append(element("span", null, signedNumber(signals.net_stars) + " net stars over " + days + unit));
  }
  if (Array.isArray(row.topics)) {
    for (const tag of row.topics.slice(0, 3)) meta.append(element("span", "topic-tag", tag));
  }
  if (meta.childElementCount) content.append(meta);

  const signal = element("div", "repo-signal");
  if (Number.isFinite(row.score)) {
    const value = scoreFormat.format(row.score);
    if (mode === "historical") {
      signal.append(element("span", "signal-value", value + "×"));
      signal.append(element("span", "signal-label", "Adjusted baseline"));
    } else {
      signal.append(element("span", "signal-value", value));
      signal.append(element("span", "signal-label", mode === "weekly" ? "Retained stars" : "Out of 100"));
    }
  } else {
    const state = row.score_label || (mode === "discovery" ? "Awaiting baseline" : "Unavailable");
    signal.append(element("span", "signal-value cold-start", state));
    if (mode === "discovery" && state !== "Snapshot incomplete") {
      signal.append(element("span", "signal-label", "Collecting history"));
    }
  }

  item.append(rankTag, content, signal);
  repoList.append(item);
}

function describeHistoricalDate(data) {
  const date = dateLabel(
    data.provenance?.historical?.target_date ||
    data.items[0]?.observed_at ||
    (readiness?.version === data.version ? readiness.provenance?.historical?.target_date : null)
  );
  if (date) document.querySelector("#historical-title").textContent = "WatchEvents observed on " + date;
}

async function loadPage(append = false) {
  if (controller) controller.abort();
  // Each topic or mode change supersedes the prior fetch. A late response must never
  // append the previous board’s rows under the new filter heading.
  const request = new AbortController();
  controller = request;
  if (!append) setSelection();
  pageError.hidden = true;
  results.setAttribute("aria-busy", "true");

  const query = new URLSearchParams({ topic, mode, limit: "20" });
  if (append) {
    query.set("cursor", cursor);
    loadButton.disabled = true;
    loadButton.textContent = "Loading…";
  } else {
    cursor = null;
    repoList.replaceChildren();
    countLabel.textContent = "";
    pagination.hidden = true;
    announcement.textContent = "";
    showBoardState("loading", "Loading repositories", "Reading the published index.");
  }

  try {
    const data = await fetchJSON("/api/boards?" + query, { signal: request.signal });
    if (request.signal.aborted) return;
    // Read provenance from the page so a pinned continuation keeps its own publication date.
    if (mode === "historical") describeHistoricalDate(data);
    if (mode === "weekly" && data.provenance?.weekly) {
      const p = data.provenance.weekly;
      document.querySelector("#weekly-title").textContent = "GitHub week beginning " + dateLabel(p.provider_week * 1000);
      document.querySelector("#weekly-coverage").textContent =
        p.scored + " scored across all topics from " + p.selected + " sampled out of " + p.cohort +
        " tracked repositories. Checked " + dateLabel(p.observed_at) + ".";
    }
    if (!append && !data.items.length) {
      const title = data.version ? "No repositories on this board" : "Waiting for the first index";
      const note = data.version
        ? "Choose another topic or board mode to explore available repositories."
        : "Repositories will appear here after the first successful data collection.";
      showBoardState("empty", title, note);
      announcement.textContent = title + ". " + note;
      return;
    }

    const firstRank = repoList.children.length + 1;
    data.items.forEach((row, index) => appendRepository(row, firstRank + index));
    cursor = data.next_cursor;
    boardState.hidden = true;
    repoList.hidden = false;
    pagination.hidden = !cursor;
    // Keep focus on the results when the last page hides the Load more button.
    if (append && !cursor) {
      const nextRepository = repoList.children[firstRank - 1];
      if (nextRepository) {
        const target = nextRepository.querySelector("a") || nextRepository;
        if (target === nextRepository) target.tabIndex = -1;
        target.focus();
      }
    }
    const count = repoList.children.length;
    countLabel.textContent = numberFormat.format(count) + (cursor ? " shown" : "");
    announcement.textContent = numberFormat.format(count) + (count === 1 ? " repository shown." : " repositories shown.");
  } catch (error) {
    if (request.signal.aborted) return;
    // The version named by this cursor expired. Restart with page one of the current index.
    if (append && error.status === 409) {
      await loadPage();
    } else if (append) {
      pageError.textContent = "More repositories could not be loaded. Try again.";
      pageError.hidden = false;
    } else {
      showBoardState("error", "Could not load repositories", "The index may be temporarily unavailable.");
      announcement.textContent = "Could not load repositories.";
    }
  } finally {
    // A superseded request must leave the newer request in control of the loading state.
    if (controller === request) {
      results.removeAttribute("aria-busy");
      loadButton.disabled = false;
      loadButton.textContent = "Load more repositories";
    }
  }
}

topics.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-topic]");
  if (!button || mode === "historical" || topic === button.dataset.topic) return;
  topic = button.dataset.topic;
  discoveryTopic = topic;
  saveFilters();
  loadPage();
});
modes.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-mode]");
  if (!button || mode === button.dataset.mode) return;
  mode = button.dataset.mode;
  topic = mode === "historical" ? "all" : discoveryTopic;
  saveFilters();
  loadPage();
});
window.addEventListener("popstate", () => {
  readFilters();
  loadPage();
});
retryButton.addEventListener("click", () => {
  loadStatus();
  loadPage();
});
loadButton.addEventListener("click", () => {
  if (cursor) loadPage(true);
});

loadStatus().then(() => {
  readFilters();
  loadPage();
});
