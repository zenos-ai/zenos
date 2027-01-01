(function () {
  "use strict";

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  // The person's key, when the dashboard was opened with `zenos dashboard`: it comes after "#" (never
  // sent to the server in the address), is kept for this tab only and sent with each request.
  (function () {
    var hash = window.location.hash || "";
    var m = /(?:^#|&)person=([^&]+)/.exec(hash);
    if (m) sessionStorage.setItem("zenosPerson", decodeURIComponent(m[1]));
    // a company server's member key (zenos.connect.members), the same way
    var t = /(?:^#|&)member=([^&]+)/.exec(hash);
    if (t) sessionStorage.setItem("zenosMember", decodeURIComponent(t[1]));
    if (m || t) history.replaceState(null, "", window.location.pathname + window.location.search);
  })();
  function withPerson(options) {
    options = Object.assign({}, options || {});
    var key = sessionStorage.getItem("zenosPerson");
    if (key) options.headers = Object.assign({}, options.headers || {}, { "X-Zenos-Person": key });
    var member = sessionStorage.getItem("zenosMember");
    if (member) options.headers = Object.assign({}, options.headers || {}, { "Authorization": "Bearer " + member });
    return options;
  }

  function fetchJSON(url, options) {
    options = withPerson(Object.assign({ cache: "no-store" }, options || {}));
    return fetch(url, options).then(function (response) {
      return response.json().then(function (body) {
        if (!response.ok && !body.error) body.error = "Request failed (" + response.status + ")";
        return body;
      });
    });
  }

  function requestJSON(url, body) {
    return fetchJSON(url, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  }

  var currentRun = null;
  var currentRunKind = "graph";
  var estimatedQuestion = null;
  var graphController = null;

  function runUrl(suffix) {
    return "/api/runs/" + encodeURIComponent(currentRun) + suffix;
  }

  function setEmpty(container, message) {
    container.innerHTML = "";
    container.appendChild(el("p", { class: "empty-state" }, message));
  }

  function renderMarkdown(container, source) {
    function escape(value) {
      return String(value).replace(/&/g, "&amp;").replace(/</g, "&lt;")
        .replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }
    function inline(value) {
      return escape(value).replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>")
        .replace(/\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g,
          '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    }
    container.innerHTML = "";
    var blocks = String(source || "").trim().split(/\n\s*\n/).filter(Boolean);
    blocks.forEach(function (block) {
      var lines = block.split("\n");
      var match = lines[0].match(/^(#{1,4})\s+(.+)$/);
      if (match && lines.length === 1) {
        container.appendChild(el("h" + (match[1].length + 2), null, match[2]));
      } else if (lines.every(function (line) { return /^\s*[-*+]\s+/.test(line); })) {
        var list = el("ul");
        lines.forEach(function (line) {
          var item = el("li"); item.innerHTML = inline(line.replace(/^\s*[-*+]\s+/, "")); list.appendChild(item);
        });
        container.appendChild(list);
      } else if (lines.every(function (line) { return /^\s*\d+\.\s+/.test(line); })) {
        var ordered = el("ol");
        lines.forEach(function (line) {
          var item = el("li"); item.innerHTML = inline(line.replace(/^\s*\d+\.\s+/, "")); ordered.appendChild(item);
        });
        container.appendChild(ordered);
      } else if (lines[0].startsWith("```")) {
        var code = el("pre"); code.textContent = lines.slice(1).join("\n").replace(/\n?```\s*$/, "");
        container.appendChild(code);
      } else if (lines.every(function (line) { return /^\s*>/.test(line); })) {
        var quote = el("blockquote");
        quote.innerHTML = lines.map(function (line) { return inline(line.replace(/^\s*>\s?/, "")); }).join("<br>");
        container.appendChild(quote);
      } else {
        var paragraph = el("p");
        paragraph.innerHTML = lines.map(inline).join("<br>");
        container.appendChild(paragraph);
      }
    });
  }

  // Knowledge and the work done: sessions, checkpoints, changed files.
  function loadKnowledgeGraph() {
    if (!currentRun) return;
    var svg = document.getElementById("graph-svg");
    document.getElementById("graph-home-btn").textContent = "Full graph";
    if (currentRunKind !== "graph") {
      svg.innerHTML = "";
      document.getElementById("graph-legend").innerHTML = "";
      document.getElementById("graph-overlays").innerHTML = "";
      document.getElementById("graph-node-detail").textContent = "This workspace has no knowledge graph.";
      document.getElementById("graph-focus-label").textContent = "No knowledge graph for this workspace.";
      return;
    }
    svg.classList.add("is-loading");
    fetchJSON(runUrl("/graph/knowledge")).then(function (data) {
      svg.classList.remove("is-loading");
      if (data.error) {
        document.getElementById("graph-focus-label").textContent = data.error;
        return;
      }
      document.getElementById("graph-focus-label").textContent =
        (data.nodes || []).length + " node(s) · select a node to inspect it";
      graphController = window.zenosGraph.renderKnowledge(
        svg, document.getElementById("graph-legend"),
        document.getElementById("graph-overlays"), document.getElementById("graph-node-detail"), data
      );
    }).catch(function (error) {
      svg.classList.remove("is-loading");
      document.getElementById("graph-focus-label").textContent =
        "Graph could not be loaded" + (error && error.message ? ": " + error.message : ".");
    });
  }

  document.getElementById("graph-home-btn").addEventListener("click", function () {
    loadKnowledgeGraph();
  });

  // One latest breakpoint per agent, ordered by the checkpoint timestamp.
  function loadBreakpoints() {
    var wrap = document.getElementById("latest-breakpoints");
    if (!currentRun || currentRunKind !== "graph") {
      document.getElementById("breakpoint-count").textContent = "0";
      setEmpty(wrap, "Breakpoints are available for graph-backed runs.");
      return;
    }
    fetchJSON(runUrl("/coders")).then(function (data) {
      var points = (data.lanes || []).filter(function (lane) { return lane.last_breakpoint; })
        .map(function (lane) {
          var cp = lane.last_breakpoint;
          return { lane: lane, checkpoint: cp, body: cp.body || {} };
        }).sort(function (a, b) {
          return String(b.checkpoint.created_at || "").localeCompare(String(a.checkpoint.created_at || ""));
        });
      wrap.innerHTML = "";
      document.getElementById("breakpoint-count").textContent = String(points.length);
      if (!points.length) {
        setEmpty(wrap, "No saved breakpoints yet. They will appear here as agents checkpoint their work.");
        return;
      }
      points.forEach(function (point) {
        var body = point.body;
        var card = el("article", { class: "breakpoint-card" });
        var top = el("div", { class: "breakpoint-top" });
        top.appendChild(el("span", { class: "agent-avatar" }, (point.lane.dev || "?").slice(0, 1).toUpperCase()));
        var identity = el("div", { class: "breakpoint-identity" });
        identity.appendChild(el("strong", null, point.lane.dev || "Agent"));
        identity.appendChild(el("span", { class: "breakpoint-task" },
          [point.lane.current_task, point.lane.tool].filter(Boolean).join(" · ") || "Working session"));
        top.appendChild(identity);
        card.appendChild(top);
        card.appendChild(el("p", { class: "breakpoint-where" }, body.where_text || point.checkpoint.title || "Progress saved"));
        if (body.open_text) card.appendChild(el("p", { class: "breakpoint-open" }, body.open_text));
        if (body.next_text) {
          var next = el("p", { class: "breakpoint-next" });
          next.appendChild(el("span", { class: "next-label" }, "NEXT"));
          next.appendChild(document.createTextNode(body.next_text));
          card.appendChild(next);
        }
        var files = body.files || point.lane.files_in_work || [];
        if (files.length) card.appendChild(el("div", { class: "breakpoint-files" }, files.slice(0, 3).join(" · ")));
        card.addEventListener("click", function () {
          if (graphController) graphController.selectAgent(point.lane.dev);
        });
        card.setAttribute("role", "button");
        card.setAttribute("tabindex", "0");
        card.addEventListener("keydown", function (event) {
          if (event.key === "Enter" || event.key === " ") {
            if (graphController) graphController.selectAgent(point.lane.dev);
          }
        });
        wrap.appendChild(card);
      });
    }).catch(function () {
      document.getElementById("breakpoint-count").textContent = "—";
      setEmpty(wrap, "Could not load agent breakpoints.");
    });
  }

  // Recent sessions open inline. Detailed context is fetched only when a user expands one.
  function renderCheckpointDetails(container, checkpoints) {
    if (!checkpoints || !checkpoints.length) {
      container.appendChild(el("p", { class: "hint" }, "No checkpoint was saved for this session."));
      return;
    }
    checkpoints.forEach(function (checkpoint) {
      var body = checkpoint.body || {};
      var item = el("div", { class: "session-checkpoint" });
      item.appendChild(el("strong", null, body.where_text || checkpoint.title || "Checkpoint"));
      if (body.changed) item.appendChild(el("p", null, body.changed));
      if (body.open_text) item.appendChild(el("p", null, "Open: " + body.open_text));
      if (body.next_text) item.appendChild(el("p", null, "Next: " + body.next_text));
      if (body.files && body.files.length) item.appendChild(el("p", { class: "small" }, "Files: " + body.files.join(", ")));
      container.appendChild(item);
    });
  }

  function loadSessionDetail(session, container) {
    if (session._detailLoaded) return;
    session._detailLoaded = true;
    container.innerHTML = "";
    if (currentRunKind !== "graph") {
      renderCheckpointDetails(container, session.checkpoints);
      return;
    }
    fetchJSON(runUrl("/session/" + encodeURIComponent(session.session_id))).then(function (detail) {
      if (detail.error) {
        container.appendChild(el("p", { class: "hint" }, detail.error));
        return;
      }
      var stats = el("div", { class: "session-detail-stats" });
      stats.appendChild(el("span", null, detail.tool + (detail.model ? " · " + detail.model : "")));
      if (detail.turns != null) stats.appendChild(el("span", null, detail.turns + " turns"));
      if (detail.cost_usd != null) stats.appendChild(el("span", null, "$" + detail.cost_usd.toFixed(4)));
      stats.appendChild(el("span", null, detail.finished === true ? "Finished" : detail.finished === false ? "Not finished" : "Not scored"));
      container.appendChild(stats);
      var files = detail.files_touched || [];
      if (files.length) container.appendChild(el("p", { class: "small" }, "Files touched: " + files.join(", ")));
      renderCheckpointDetails(container, detail.checkpoints || session.checkpoints);
      var received = detail.recommended_context || [];
      if (received.length) {
        var context = el("details", { class: "received-context" });
        context.appendChild(el("summary", null, "Context received · " + received.length + " graph items"));
        received.slice(0, 12).forEach(function (item) {
          context.appendChild(el("p", { class: "small" }, (item.type || "Graph item") + " · " + item.title + (item.why ? " — " + item.why : "")));
        });
        container.appendChild(context);
      }
    }).catch(function () {
      container.appendChild(el("p", { class: "hint" }, "Session detail could not be loaded."));
    });
  }

  function loadSessions() {
    var wrap = document.getElementById("latest-sessions");
    if (!currentRun) return;
    fetchJSON(runUrl("/agents")).then(function (data) {
      var sessions = (data.sessions || []).slice().sort(function (a, b) {
        return String(b.created_at || "").localeCompare(String(a.created_at || ""));
      });
      var shown = sessions.slice(0, 12);
      document.getElementById("session-count").textContent = String(sessions.length);
      wrap.innerHTML = "";
      if (!shown.length) {
        setEmpty(wrap, "No agent sessions have been recorded in this run yet.");
        return;
      }
      shown.forEach(function (session) {
        var details = el("details", { class: "session-item" });
        var summary = el("summary", { class: "session-summary" });
        var identity = el("div", { class: "session-identity" });
        identity.appendChild(el("span", { class: "agent-avatar session-avatar" }, (session.dev || "?").slice(0, 1).toUpperCase()));
        var title = el("span", { class: "session-title" });
        title.appendChild(el("strong", null, session.title || session.task || "Session without a prompt yet"));
        title.appendChild(el("span", null, [session.dev || "Agent", session.tool || "Agent", session.task].filter(Boolean).join(" · ")));
        identity.appendChild(title);
        summary.appendChild(identity);
        var meta = el("span", { class: "session-meta" });
        if (session.created_at) meta.appendChild(el("span", null, new Date(session.created_at).toLocaleString()));
        if (session.turns != null) meta.appendChild(el("span", null, session.turns + " turns"));
        meta.appendChild(el("span", { class: "session-chevron", "aria-hidden": "true" }, "⌄"));
        summary.appendChild(meta);
        details.appendChild(summary);
        var content = el("div", { class: "session-expanded" });
        content.appendChild(el("p", { class: "hint" }, "Expand to load session detail."));
        details.appendChild(content);
        details.addEventListener("toggle", function () {
          if (details.open) loadSessionDetail(session, content);
        });
        wrap.appendChild(details);
      });
      if (sessions.length > shown.length) {
        wrap.appendChild(el("p", { class: "small session-more" }, "Showing the latest 12 of " + sessions.length + " sessions."));
      }
    }).catch(function () {
      setEmpty(wrap, "Could not load recent sessions.");
    });
  }

  function shorten(text, n) {
    text = String(text || "");
    return text.length > n ? text.slice(0, n - 1).replace(/\s+\S*$/, "") + "…" : text;
  }

  function patternCard(pattern, category) {
    var card = el("article", { class: "suggestion-card" });
    // Laid out as the questions R&D asks (Mo, 2026-12-27): which of our work it helps, how well it
    // matches, what they did, where it comes from, and what Accept adds.
    var accepted = pattern.if_accepted || {};
    var files = accepted.files || [];
    card.appendChild(el("h4", null, pattern.helps_with ? "Could help with: " + shorten(pattern.helps_with, 140)
                                                       : (pattern.problem_kind || "Public solution pattern")));
    var meta = el("div", { class: "suggestion-meta" });
    meta.appendChild(el("span", { class: "suggestion-category" }, category));
    if (pattern.score != null) meta.appendChild(el("span", null, "Match " + Math.round(pattern.score * 100) + "%"));
    if (pattern.weak) meta.appendChild(el("span", { class: "outcome outcome-unresolved" }, "weak"));
    if ((pattern.shared || []).length) meta.appendChild(el("span", null, "shared: " + pattern.shared.join(", ")));
    card.appendChild(meta);
    if (pattern.weak && pattern.why_weak) card.appendChild(el("p", { class: "hint" }, "Weak: " + pattern.why_weak + "."));
    function section(title, lines) {
      card.appendChild(el("h5", { class: "suggestion-section" }, title));
      lines.filter(Boolean).forEach(function (line) { card.appendChild(el("p", { class: "suggestion-mechanism" }, line)); });
    }
    // Verification-aware adoption (Mo, 2027-01-01): what zenos recommends and why, how well the result
    // is verified, its limits and whether it fits this company's code. The person still decides.
    var advice = pattern.recommendation;
    if (advice) {
      var labels = { accept: "Accept directly", experiment: "Experiment locally", reject: "Reject" };
      var box = el("div", { class: "rd-advice rd-advice-" + advice.decision });
      box.appendChild(el("strong", null, "Zenos recommends: " + labels[advice.decision]));
      box.appendChild(el("p", null, advice.why));
      card.appendChild(box);
    }
    if (pattern.verification || pattern.compatibility || pattern.limitations) {
      section("Evidence", [pattern.verification && pattern.verification.text,
                           pattern.compatibility && "Fits your code? " + pattern.compatibility.text,
                           pattern.limitations ? "Not when: " + pattern.limitations : ""]);
    }
    if (pattern.situation) section("Their situation", [pattern.situation]);
    section("What they did", [pattern.mechanism || pattern.approach, pattern.principle ? "Principle: " + pattern.principle : ""]);
    section("Where it comes from", pattern.source || [pattern.origin]);
    if (accepted.text) {
      var by = learnBy.value.trim() || "you";
      section("If you accept", [files.length ? "Agents working on " + byRepo(files) + " will be told:"
                                            : "No file of yours fits it yet: Accept will ask for the files."]);
      card.appendChild(el("blockquote", { class: "skill-quote" }, accepted.text.replace("<you>", by)));
    }
    var actions = el("div", { class: "suggestion-actions" });
    var status = el("p", { class: "hint", "aria-live": "polite" });
    var first = advice ? advice.decision : "accept";
    var buttons = [["accept", "Accept"], ["experiment", "Try in an experiment"], ["reject", "Reject"]].map(function (spec) {
      var button = el("button", { type: "button", class: "button button-small " +
                                  (spec[0] === first ? "button-primary" : "button-quiet") }, spec[1]);
      button.addEventListener("click", function () { decide(spec[0]); });
      actions.appendChild(button);
      return button;
    });
    function decide(answer) {
      var by = learnBy.value.trim();
      if (!by) { status.textContent = "Fill in your name (top right) first."; learnBy.focus(); return; }
      buttons.forEach(function (b) { b.disabled = true; });
      status.textContent = answer === "experiment" ? "Making the temporary graph…" : "Saving…";
      requestJSON(runUrl("/rd/decide"), {
        pattern: { id: pattern.id, score: pattern.score || 0, origin: pattern.origin || category,
                   matched_text: pattern.helps_with || "" },
        answer: answer, by: by, files: answer === "reject" ? undefined : files,
      }).then(function (result) {
        if (result.error) throw new Error(result.error);
        card.classList.add(answer === "reject" ? "suggestion-dismissed" : "suggestion-added");
        status.textContent = answer === "accept" ? "Accepted: your agents working on its files get it, marked with its source."
          : answer === "reject" ? "Rejected: it is not suggested again."
          : "Being tried: see below, under Being tried in an experiment.";
        if (answer === "experiment") loadTrying();
      }).catch(function (error) {
        buttons.forEach(function (b) { b.disabled = false; });
        status.textContent = error.message || "Could not save.";
      });
    }
    card.appendChild(actions);
    card.appendChild(status);
    return card;
  }

  function tryingCard(experiment) {
    var card = el("article", { class: "suggestion-card" });
    card.appendChild(el("h4", null, experiment.name));
    card.appendChild(el("p", { class: "hint" }, "Temporary graph: " + experiment.graph_copy_path));
    card.appendChild(el("p", { class: "hint" }, "Files it is tried on: " + ((experiment.files || []).join(", ") || "none")));
    var prompt = el("pre", { class: "suggestion-approach" });
    prompt.textContent = experiment.agent_prompt || "";
    card.appendChild(prompt);
    card.appendChild(el("p", { class: "hint" }, "Running agents in the temporary graph is a paid step: zenos shows its cost first."));
    var status = el("p", { class: "hint", "aria-live": "polite" });
    var actions = el("div", { class: "suggestion-actions" });
    var accept = el("button", { type: "button", class: "button button-primary button-small" }, "Accept");
    var reject = el("button", { type: "button", class: "button button-quiet button-small" }, "Reject");
    function finish(answer) {
      var by = learnBy.value.trim();
      if (!by) { status.textContent = "Fill in your name (top right) first."; learnBy.focus(); return; }
      accept.disabled = reject.disabled = true;
      requestJSON(runUrl("/rd/experiments/" + encodeURIComponent(experiment.id) + "/finish"),
                  { answer: answer, by: by }).then(function (result) {
        if (result.error) throw new Error(result.error);
        card.classList.add(answer === "accept" ? "suggestion-added" : "suggestion-dismissed");
        status.textContent = answer === "accept"
          ? "Accepted: " + result.merged + " thing(s) the experiment added came into this graph; your agents get the skill."
          : "Rejected: the temporary graph is deleted; this graph is unchanged.";
      }).catch(function (error) {
        accept.disabled = reject.disabled = false;
        status.textContent = error.message || "Could not save.";
      });
    }
    accept.addEventListener("click", function () { finish("accept"); });
    reject.addEventListener("click", function () { finish("reject"); });
    actions.appendChild(accept);
    actions.appendChild(reject);
    card.appendChild(actions);
    card.appendChild(status);
    return card;
  }

  function loadTrying() {
    var wrap = document.getElementById("rd-trying-list");
    if (!currentRun || currentRunKind !== "graph") { setEmpty(wrap, "None."); return; }
    fetchJSON(runUrl("/rd/trying")).then(function (data) {
      wrap.innerHTML = "";
      var found = data.experiments || [];
      if (!found.length) { setEmpty(wrap, "None."); return; }
      found.forEach(function (experiment) { wrap.appendChild(tryingCard(experiment)); });
    }).catch(function () { setEmpty(wrap, "Could not load the experiments."); });
  }

  var rdCounts = {};

  function loadSuggestionList(endpoint, targetId, label) {
    var wrap = document.getElementById(targetId);
    if (!currentRun || currentRunKind !== "graph") {
      setEmpty(wrap, "Public pattern matches need a graph-backed workspace.");
      return;
    }
    fetchJSON(runUrl(endpoint)).then(function (data) {
      wrap.innerHTML = "";
      var patterns = data.patterns || [];
      if (!patterns.length) {
        setEmpty(wrap, "No close public-graph match for the current work yet.");
        return;
      }
      // A match sharing no distinctive word with the work is kept out of the list, one line opens them
      var shown = patterns.filter(function (p) { return !p.hidden; });
      var hidden = patterns.filter(function (p) { return p.hidden; });
      shown.forEach(function (pattern) { wrap.appendChild(patternCard(pattern, label)); });
      if (!shown.length) setEmpty(wrap, "No close public-graph match for the current work yet.");
      if (hidden.length) {
        var fold = el("details", { class: "fold rd-hidden" });
        fold.appendChild(el("summary", null, hidden.length + " weak match" + (hidden.length === 1 ? "" : "es") +
                            " hidden: no distinctive word in common with your work"));
        hidden.forEach(function (pattern) { fold.appendChild(patternCard(pattern, label)); });
        wrap.appendChild(fold);
      }
      rdCounts[targetId] = shown.length;
      var total = Object.keys(rdCounts).reduce(function (n, k) { return n + rdCounts[k]; }, 0);
      document.getElementById("tab-count-rd").textContent = total || "";
    }).catch(function () {
      setEmpty(wrap, "Could not load public-graph suggestions.");
    });
  }

  function loadSuggestions() {
    loadSuggestionList("/rd/same_approach", "rd-same-approach-list", "Similar problem");
    loadSuggestionList("/rd/related_fields", "rd-related-fields-list", "Related field");
    loadTrying();
  }

  document.getElementById("rd-refresh-suggestions").addEventListener("click", loadSuggestions);

  // Searching the public graph (Mo, 2027-01-01): on its own, only when a person searches, or never.
  var SEARCH_MODE_TEXT = { auto: "searches on its own for each new task", manual: "searches only when you do", off: "never searches" };
  function loadSearchSetting() {
    var status = document.getElementById("rd-search-status");
    return fetchJSON("/api/public-search").then(function (state) {
      if (state.error) throw new Error(state.error);
      document.querySelectorAll('input[name="rd-search-mode"]').forEach(function (radio) { radio.checked = radio.value === state.mode; });
      document.getElementById("rd-search-form").hidden = state.mode === "off";
      status.textContent = "This graph " + SEARCH_MODE_TEXT[state.mode] + "; " + state.kept + " public pattern" +
        (state.kept === 1 ? "" : "s") + " kept from searches.";
    }).catch(function () { status.textContent = "Could not read the search setting."; });
  }
  document.querySelectorAll('input[name="rd-search-mode"]').forEach(function (radio) {
    radio.addEventListener("change", function () {
      var status = document.getElementById("rd-search-status");
      var by = learnBy.value.trim();
      if (!by) { status.textContent = "Fill in your name (top right) first."; learnBy.focus(); loadSearchSetting(); return; }
      requestJSON("/api/public-search/setting", { mode: radio.value, by: by }).then(function (result) {
        if (result.error) throw new Error(result.error);
        loadSearchSetting();
      }).catch(function (error) { status.textContent = error.message || "Could not save."; });
    });
  });
  document.getElementById("rd-search-form").addEventListener("submit", function (event) {
    event.preventDefault();
    var text = document.getElementById("rd-search-text").value.trim();
    var status = document.getElementById("rd-search-status");
    if (!text) return;
    status.textContent = "Searching the public graph…";
    requestJSON("/api/public-search/find", { q: text }).then(function (result) {
      if (result.error) throw new Error(result.error);
      status.textContent = result.found ? "Found " + result.found + "; they are in the suggestions below." : "No match in the public graph.";
      loadSuggestions();
      loadSearchSetting();
    }).catch(function (error) { status.textContent = error.message || "The search failed."; });
  });
  loadSearchSetting();

  // Graph-grounded chat keeps the existing estimate-before-call and $0.01 server cap.
  document.getElementById("chat-estimate-btn").addEventListener("click", function () {
    var question = document.getElementById("chat-question").value.trim();
    if (!question || !currentRun) return;
    var estimate = document.getElementById("chat-estimate");
    estimate.textContent = "Estimating…";
    document.getElementById("chat-ask-btn").disabled = true;
    requestJSON("/api/chat/estimate", { run_id: currentRun, question: question }).then(function (result) {
      if (document.getElementById("chat-question").value.trim() !== question) return;
      if (result.error) {
        estimate.textContent = result.error;
        estimatedQuestion = null;
        return;
      }
      var cost = Number(result.cost_usd || 0);
      estimate.textContent = "Estimated $" + cost.toFixed(6) + (cost > 0.01 ? " · over the $0.01 limit" : "");
      estimatedQuestion = cost <= 0.01 ? question : null;
      document.getElementById("chat-ask-btn").disabled = !estimatedQuestion;
    }).catch(function () {
      estimatedQuestion = null;
      estimate.textContent = "Could not estimate this question.";
    });
  });

  function askGraph() {
    var input = document.getElementById("chat-question");
    var question = input.value.trim();
    if (!question || !currentRun || question !== estimatedQuestion || document.getElementById("chat-ask-btn").disabled) return;
    var askButton = document.getElementById("chat-ask-btn");
    askButton.disabled = true;
    estimatedQuestion = null;
    askButton.textContent = "Thinking…";
    requestJSON("/api/chat/ask", { run_id: currentRun, question: question }).then(function (result) {
      var log = document.getElementById("chat-log");
      var message = el("article", { class: "chat-message" });
      message.appendChild(el("div", { class: "chat-question" }, question));
      if (result.error) {
        message.appendChild(el("p", { class: "chat-answer chat-error" }, "Could not answer: " + result.error));
      } else {
        message.appendChild(el("p", { class: "chat-answer" }, result.answer || "No answer was returned."));
        var meta = "Cost $" + Number(result.cost_usd || 0).toFixed(6);
        if (result.citations && result.citations.length) meta += " · Sources: " + result.citations.join(", ");
        message.appendChild(el("p", { class: "chat-citations" }, meta));
      }
      log.appendChild(message);
      log.scrollTop = log.scrollHeight;
      input.value = "";
      document.getElementById("chat-estimate").textContent = "";
    }).catch(function () {
      document.getElementById("chat-estimate").textContent = "Chat is temporarily unavailable.";
    }).finally(function () {
      askButton.disabled = true;
      askButton.innerHTML = 'Ask graph <span aria-hidden="true">↗</span>';
    });
  }

  document.getElementById("chat-ask-btn").addEventListener("click", askGraph);
  document.getElementById("chat-question").addEventListener("input", function () {
    if (this.value.trim() !== estimatedQuestion) {
      estimatedQuestion = null;
      document.getElementById("chat-ask-btn").disabled = true;
      document.getElementById("chat-estimate").textContent = "";
    }
  });
  document.getElementById("chat-question").addEventListener("keydown", function (event) {
    if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      document.getElementById("chat-estimate-btn").click();
    }
  });

  // Local sketchpad workflow. The server keeps all drafts private and performs the public merge
  // only after the owner clicks Approve; these controls never expose API/admin credentials.
  var selectedSketchpad = null;
  function loadSketchpads(selectId) {
    var list = document.getElementById("sketchpad-list");
    fetchJSON("/api/sketchpads").then(function (data) {
      list.innerHTML = "";
      var pads = data.sketchpads || [];
      if (!pads.length) setEmpty(list, "No sketchpads yet. Create a private sketchpad to get started.");
      pads.forEach(function (pad) {
        var button = el("button", { type: "button", class: "sketchpad-list-item" });
        button.appendChild(el("strong", null, pad.title));
        button.appendChild(el("span", null, (pad.status || "active") + " · " + pad.visibility));
        button.addEventListener("click", function () { loadSketchpad(pad.id); });
        list.appendChild(button);
      });
      var wanted = selectId || selectedSketchpad || (pads[0] && pads[0].id);
      if (wanted) loadSketchpad(wanted);
    }).catch(function () { setEmpty(list, "Could not load local sketchpads."); });
  }

  function loadSketchpad(id) {
    fetchJSON("/api/sketchpads/" + encodeURIComponent(id)).then(function (pad) {
      var detail = document.getElementById("sketchpad-detail");
      detail.innerHTML = "";
      if (pad.error) { setEmpty(detail, pad.error); return; }
      selectedSketchpad = id;
      detail.appendChild(el("h3", null, pad.title));
      detail.appendChild(el("p", { class: "sketchpad-goal" }, pad.goal));
      var criteria = el("ul", { class: "sketchpad-criteria" });
      (pad.acceptance_criteria || []).forEach(function (item) { criteria.appendChild(el("li", null, item)); });
      detail.appendChild(criteria);
      detail.appendChild(el("h4", null, "Agent proposals"));
      var proposals = pad.proposals || [];
      if (!proposals.length) detail.appendChild(el("p", { class: "empty-state" }, "No proposals yet."));
      proposals.forEach(function (proposal) {
        var card = el("article", { class: "sketchpad-proposal" });
        var title = el("div", { class: "pr-title" });
        title.appendChild(el("span", { class: "pr-status" }, proposal.status === "pending" ? "Open" : proposal.status));
        title.appendChild(el("h3", null, proposal.summary));
        card.appendChild(title);
        card.appendChild(el("p", { class: "hint" }, "Proposed by " + proposal.author + " · " +
          ((proposal.revisions || []).length || 1) + " revision(s)"));
        var body = el("div", { class: "pr-markdown" });
        renderMarkdown(body, proposal.body_markdown || ("## " + proposal.summary));
        card.appendChild(body);
        var patternDetails = el("details", { class: "pr-pattern-details" });
        patternDetails.appendChild(el("summary", null, "Proposed public graph contribution"));
        var pre = el("pre", { class: "sketchpad-pattern" });
        pre.textContent = JSON.stringify(proposal.pattern, null, 2);
        patternDetails.appendChild(pre);
        card.appendChild(patternDetails);
        if (proposal.public_pattern_id) card.appendChild(el("p", { class: "hint" }, "Public graph pattern: " + proposal.public_pattern_id));
        var discussion = el("div", { class: "pr-discussion" });
        discussion.appendChild(el("h4", null, "Discussion"));
        (proposal.discussion || []).forEach(function (comment) {
          var message = el("article", { class: "pr-comment " + (comment.role === "user" ? "is-user" : "is-agent") });
          var heading = el("div", { class: "pr-comment-heading" });
          heading.appendChild(el("strong", null, comment.author));
          heading.appendChild(el("span", null, comment.role === "user" ? "Team member" : "Agent"));
          message.appendChild(heading);
          var messageBody = el("div", { class: "pr-markdown" });
          renderMarkdown(messageBody, comment.body_markdown);
          message.appendChild(messageBody);
          discussion.appendChild(message);
        });
        if (!proposal.discussion || !proposal.discussion.length) {
          discussion.appendChild(el("p", { class: "hint" }, "No discussion yet. Add context or ask for a revision; the agent can respond in this thread."));
        }
        if (proposal.status === "pending") {
          var commentForm = el("form", { class: "pr-comment-form" });
          var commentInput = el("textarea", { name: "comment", rows: "3", required: "required",
            placeholder: "Add context, ask a question, or request a change…" });
          var commentSubmit = el("button", { type: "submit", class: "button button-quiet" }, "Add to discussion");
          commentForm.appendChild(commentInput); commentForm.appendChild(commentSubmit);
          commentForm.addEventListener("submit", function (event) {
            event.preventDefault(); commentSubmit.disabled = true;
            requestJSON("/api/sketchpads/" + encodeURIComponent(id) + "/proposals/" +
              encodeURIComponent(proposal.id) + "/comments", { author: pad.owner, body_markdown: commentInput.value })
              .then(function (result) {
                if (result.error) { window.alert(result.error); commentSubmit.disabled = false; return; }
                loadSketchpad(id);
              }).catch(function () { commentSubmit.disabled = false; window.alert("Could not reach the local Zenos server."); });
          });
          discussion.appendChild(commentForm);
        }
        card.appendChild(discussion);
        if (proposal.status === "pending") {
          var actions = el("div", { class: "sketchpad-actions" });
          var approve = el("button", { type: "button", class: "button button-primary" }, "Accept proposal and merge");
          approve.addEventListener("click", function () {
            approve.disabled = true;
            requestJSON("/api/sketchpads/" + encodeURIComponent(id) + "/proposals/" +
              encodeURIComponent(proposal.id) + "/approve", { actor: pad.owner }).then(function (result) {
              if (result.error) window.alert(result.error);
              loadSketchpad(id);
            }).catch(function () { approve.disabled = false; window.alert("Could not reach the local Zenos server."); });
          });
          var reject = el("button", { type: "button", class: "button button-quiet" }, "Reject");
          reject.addEventListener("click", function () {
            var note = window.prompt("Reason (optional):", "");
            if (note === null) return;
            reject.disabled = true;
            requestJSON("/api/sketchpads/" + encodeURIComponent(id) + "/proposals/" +
              encodeURIComponent(proposal.id) + "/reject", { actor: pad.owner, note: note }).then(function (result) {
              if (result.error) window.alert(result.error);
              loadSketchpad(id);
            }).catch(function () { reject.disabled = false; window.alert("Could not reach the local Zenos server."); });
          });
          actions.appendChild(approve); actions.appendChild(reject); card.appendChild(actions);
        }
        detail.appendChild(card);
      });
      var form = el("form", { class: "sketchpad-proposal-form" });
      form.appendChild(el("h4", null, "Open a private pull request"));
      var summary = el("input", { name: "summary", required: "required", maxlength: "240", placeholder: "Short summary" });
      var author = el("input", { name: "author", value: "agent", required: "required", maxlength: "80" });
      var description = el("textarea", { name: "body_markdown", rows: "8", required: "required",
        placeholder: "Describe the proposal in Markdown, including rationale, evidence, and open questions." });
      description.value = "## Summary\n\n## Rationale\n\n## Evidence and checks\n\n## Open questions\n";
      var pattern = el("textarea", { name: "pattern", rows: "7", required: "required" });
      pattern.value = JSON.stringify({ problem_kind: "bug: graph sync", approach: "read -> edit -> run_tests",
        checks: "2 test runs", areas: ["database"], outcome: "finished" }, null, 2);
      form.appendChild(el("label", null, "Summary")); form.lastChild.appendChild(summary);
      form.appendChild(el("label", null, "Agent name")); form.lastChild.appendChild(author);
      form.appendChild(el("label", null, "Pull request description (Markdown)")); form.lastChild.appendChild(description);
      form.appendChild(el("label", null, "Generic pattern JSON")); form.lastChild.appendChild(pattern);
      form.appendChild(el("p", { class: "hint" }, "Use generic reasoning and test evidence. The server blocks paths, secrets, URLs, e-mails, and known private identifiers before publishing."));
      var submit = el("button", { type: "submit", class: "button button-quiet" }, "Save private proposal");
      form.appendChild(submit);
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var parsed;
        try { parsed = JSON.parse(pattern.value); } catch (_) { window.alert("Pattern must be valid JSON."); return; }
        submit.disabled = true;
        requestJSON("/api/sketchpads/" + encodeURIComponent(id) + "/proposals", {
          author: author.value, summary: summary.value, body_markdown: description.value, pattern: parsed,
        }).then(function (result) {
          if (result.error) { window.alert(result.error); submit.disabled = false; return; }
          loadSketchpad(id);
        }).catch(function () { submit.disabled = false; window.alert("Could not reach the local Zenos server."); });
      });
      detail.appendChild(form);
    }).catch(function () { setEmpty(document.getElementById("sketchpad-detail"), "Could not load this sketchpad."); });
  }

  document.getElementById("sketchpad-refresh").addEventListener("click", function () { loadSketchpads(); });
  document.getElementById("sketchpad-create-form").addEventListener("submit", function (event) {
    event.preventDefault();
    var form = event.currentTarget;
    var status = document.getElementById("sketchpad-create-status");
    var values = new FormData(form);
    var criteria = String(values.get("criteria") || "").split("\n").map(function (s) { return s.trim(); }).filter(Boolean);
    status.textContent = "Creating private sketchpad…";
    requestJSON("/api/sketchpads", { title: values.get("title"), goal: values.get("goal"),
      acceptance_criteria: criteria, owner: values.get("owner"), visibility: "private" }).then(function (result) {
      if (result.error) { status.textContent = result.error; return; }
      form.reset(); form.elements.owner.value = "owner";
      status.textContent = "Private sketchpad created.";
      loadSketchpads(result.id);
    }).catch(function () { status.textContent = "Could not reach the local Zenos server."; });
  });
  loadSketchpads();

  var importForm = document.getElementById("document-import-form");
  importForm.addEventListener("submit", function (event) {
    event.preventDefault();
    var fileInput = document.getElementById("document-import-file");
    var status = document.getElementById("document-import-status");
    var submit = document.getElementById("document-import-submit");
    var file = fileInput.files && fileInput.files[0];
    if (!file) { status.textContent = "Choose a Markdown or text file first."; return; }
    submit.disabled = true;
    if (file.size > 5 * 1024 * 1024) { status.textContent = "Document exceeds the 5 MB upload limit."; submit.disabled = false; return; }
    status.textContent = "Reading the document…";
    var reader = new FileReader();
    reader.onload = function () {
      var encoded = String(reader.result || "").split(",", 2)[1] || "";
      var provider = document.getElementById("document-import-provider").value;
      var request = { filename: file.name, content_base64: encoded, provider: provider, source_ref: "upload:" + file.name };
      var wanted = [file.name, file.size, file.lastModified, provider].join("|");
      if (provider !== "none" && importForm.dataset.accepted !== wanted) {
        // Nothing is sent to a model until the estimate has been seen and the button pressed again.
        requestJSON("/import_doc", Object.assign({ estimate_only: true }, request)).then(function (estimate) {
          if (estimate.error) { status.textContent = estimate.error; return; }
          status.textContent = estimate.text + " Press the button again to start.";
          importForm.dataset.accepted = wanted;
          submit.textContent = "Accept estimate and import";
        }).catch(function () { status.textContent = "Could not reach the private Zenos server."; })
          .finally(function () { submit.disabled = false; });
        return;
      }
      delete importForm.dataset.accepted;
      submit.textContent = "Import and build graph";
      request.api_key = document.getElementById("document-import-key").value;
      requestJSON("/import_doc", request)
        .then(function (result) {
          if (result.error) { status.textContent = result.error; return; }
          document.getElementById("document-import-key").value = "";
          if (provider === "none") {
            status.textContent = "Stored " + result.documents + " sections, without AI.";
            loadKnowledgeGraph();
            return;
          }
          status.textContent = "Private graph created: " + result.nodes + " reasoning nodes, " +
            result.edges + " relationships, from " + result.documents + " source sections.";
          loadKnowledgeGraph();
        }).catch(function () { status.textContent = "Could not reach the private Zenos server."; })
        .finally(function () { submit.disabled = false; });
    };
    reader.onerror = function () { status.textContent = "Could not read this document."; submit.disabled = false; };
    reader.readAsDataURL(file);
  });
  fetchJSON("/api/import/settings").then(function (settings) {
    document.getElementById("document-import-status").textContent = settings.configured
      ? "Server AI helper: " + settings.provider + (settings.model ? " · " + settings.model : "") +
        ". Or choose Anthropic, OpenAI, or OpenRouter and enter a key for this import only."
      : "Choose Anthropic, OpenAI, or OpenRouter and enter your API key for this import, or configure an AI provider on the private server.";
  }).catch(function () {
    document.getElementById("document-import-status").textContent = "Could not read the private server import configuration.";
  });

  fetchJSON("/api/project").then(function (project) {
    // One short line; the repos are listed on hover (Mo, 2026-12-27: the whole list filled the top bar).
    var shown = document.getElementById("project-name");
    var files = project.repos.reduce(function (n, r) { return n + (r.files || 0); }, 0);
    shown.textContent = project.org + " · " + (project.repos.length
      ? (project.repos.length === 1 ? project.repos[0].name : project.repos.length + " repos") + " · " + files + " files"
      : "no project indexed");
    shown.parentNode.title = project.repos.map(function (r) { return r.name + ": " + r.files + " files"; }).join("\n");
  }).catch(function () {});

  function loadRuns() {
    return fetchJSON("/api/runs").then(function (data) {
      var pick = document.getElementById("run-pick");
      var runs = data.runs || [];
      pick.innerHTML = "";
      runs.forEach(function (run) { pick.appendChild(el("option", { value: run.id }, run.label)); });
      if (!runs.length) {
        setEmpty(document.getElementById("latest-breakpoints"), "No graph run is available.");
        return;
      }
      function selectRun(id) {
        var run = runs.find(function (entry) { return entry.id === id; }) || runs[0];
        currentRun = run.id;
        currentRunKind = run.kind;
        estimatedQuestion = null;
        pick.value = run.id;
        document.getElementById("chat-ask-btn").disabled = true;
        document.getElementById("chat-estimate").textContent = "";
        document.getElementById("chat-log").innerHTML = "";
        document.getElementById("chat-log").appendChild(el("div", { class: "chat-welcome" },
          "Ask a question about the work in this graph."));
        loadKnowledgeGraph();
        loadBreakpoints();
        loadSessions();
        loadSuggestions();
      }
      pick.addEventListener("change", function () { selectRun(pick.value); });
      selectRun(runs[0].id);
    }).catch(function () {
      document.getElementById("graph-focus-label").textContent = "Zenos could not load its workspaces.";
      setEmpty(document.getElementById("latest-breakpoints"), "The dashboard API is unavailable.");
    });
  }

  // Objectives for the whole project, and which sessions have received them (Mo, 2027-01-01): on a
  // person's own server only objectives, and the word KPI is not shown; on a company's server its
  // managers add KPIs and every objective serves one of them.
  var shownGoals = null;
  var goalsCompany = false;
  function setGoalMode(company, manager) {
    goalsCompany = company;
    var name = company ? "Objectives & KPIs" : "Objectives";
    document.getElementById("goals-tab-name").textContent = name;
    document.getElementById("goals-title").textContent = company ? "Objectives and KPIs" : "Objectives";
    document.getElementById("classic-link").textContent = company ? "KPIs, savings and audit" : "Savings and audit";
    var kind = document.getElementById("goal-kind");
    document.getElementById("goal-kind-label").hidden = !(company && manager);
    if (company && manager && !kind.querySelector("option[value=KPI]")) {
      kind.appendChild(el("option", { value: "KPI" }, "KPI"));
    }
    document.getElementById("goal-parent-label").hidden = !company || kind.value !== "Objective";
  }
  function renderGoals(goals) {
    var list = document.getElementById("goal-list");
    var parent = document.getElementById("goal-parent");
    var chosen = parent.value;
    document.getElementById("goal-count").textContent = goals.length;
    parent.innerHTML = "";
    var kpis = goals.filter(function (goal) { return goal.type === "KPI"; });
    if (!kpis.length) parent.appendChild(el("option", { value: "" }, "No KPI yet: a manager adds one"));
    kpis.forEach(function (goal) { parent.appendChild(el("option", { value: goal.id }, goal.title)); });
    if (kpis.some(function (goal) { return goal.id === chosen; })) parent.value = chosen;
    if (!goals.length) { setEmpty(list, goalsCompany ? "No KPIs or objectives yet." : "No objectives yet."); return; }
    list.innerHTML = "";
    goals.forEach(function (goal) {
      var card = el("article", { class: "goal-card" });
      var head = el("div", { class: "goal-head" });
      var above = goals.find(function (other) { return other.id === goal.parent; });
      head.appendChild(el("span", { class: "goal-kind" }, goalsCompany
        ? goal.type + (above ? " · serves " + above.title : "") : "Objective"));
      var withdraw = el("button", { type: "button", class: "button button-quiet button-small" }, "Withdraw");
      withdraw.addEventListener("click", function () {
        if (!withdraw.dataset.sure) {
          withdraw.dataset.sure = "1";
          withdraw.textContent = "Click again to withdraw";
          return;
        }
        withdraw.disabled = true;
        requestJSON("/api/goals/withdraw", { id: goal.id }).then(function (result) {
          document.getElementById("goal-status").textContent = result.error ||
            "Withdrawn. Agents that had received it are told at their next step.";
          loadGoals();
          loadKnowledgeGraph();
        });
      });
      head.appendChild(withdraw);
      card.appendChild(head);
      card.appendChild(el("p", { class: "goal-body" }, goal.text));
      var got = goal.sessions.filter(function (s) { return s.received_at; }).length;
      var serving = goals.filter(function (other) { return other.parent === goal.id; }).length;
      card.appendChild(el("p", { class: "hint" }, goal.type === "KPI"
        ? (serving ? serving + " objective(s) serve it. Agents get those objectives." : "No objective serves it yet.")
        : goal.sessions.length
        ? "Received by " + got + " of " + goal.sessions.length + " session(s)"
        : "No agent is running. The next session starts with it."));
      var rows = el("ul", { class: "goal-sessions" });
      goal.sessions.slice(0, 12).forEach(function (s) {
        var row = el("li", { class: s.received_at ? "goal-received" : "goal-waiting" });
        row.appendChild(el("span", null, s.tool + " · " + s.title));
        row.appendChild(el("span", null, s.received_at ? "Received" + (s.open ? "" : " · ended") : "Waiting for its next step"));
        rows.appendChild(row);
      });
      card.appendChild(rows);
      list.appendChild(card);
    });
  }

  function loadGoals() {
    return fetchJSON("/api/goals").then(function (data) {
      if (data.error) throw new Error(data.error);
      setGoalMode(!!data.company, !!data.manager);
      var text = JSON.stringify(data.goals);
      if (text === shownGoals) return;  // keeps a half-confirmed Withdraw click across refreshes
      shownGoals = text;
      renderGoals(data.goals);
    }).catch(function () {
      shownGoals = null;
      setEmpty(document.getElementById("goal-list"), "Could not load the objectives.");
    });
  }

  document.getElementById("goal-kind").addEventListener("change", function () {
    document.getElementById("goal-parent-label").hidden = !goalsCompany || this.value !== "Objective";
  });
  document.getElementById("goal-form").addEventListener("submit", function (event) {
    event.preventDefault();
    var kind = document.getElementById("goal-kind").value;
    var text = document.getElementById("goal-text");
    var submit = document.getElementById("goal-submit");
    submit.disabled = true;
    requestJSON("/api/goals", { kind: kind, text: text.value,
      parent: goalsCompany && kind === "Objective" ? document.getElementById("goal-parent").value || null : null,
    }).then(function (result) {
      document.getElementById("goal-status").textContent = result.error ||
        "Saved. Running agents get it at their next step.";
      if (result.error) return;
      text.value = "";
      loadGoals();
      loadKnowledgeGraph();
    }).catch(function () {
      document.getElementById("goal-status").textContent = "Could not save. Is the server running?";
    }).finally(function () { submit.disabled = false; });
  });
  loadGoals();
  setInterval(function () { if (!document.hidden) loadGoals(); }, 5000);

  // Skills from notes (PLAN.md section 17, step 7): a person approves or drops each candidate.
  var learnBy = document.getElementById("learn-by");
  learnBy.value = localStorage.getItem("zenos-learn-by") || "";
  learnBy.addEventListener("change", function () { localStorage.setItem("zenos-learn-by", learnBy.value.trim()); });

  // A skill candidate as a person reads it (Mo, 2026-12-27: no text boxes, no test commands or
  // local paths): which task, what agents would be told and on which files, what confirmed it.
  function byRepo(files) {  // "api: views/collections.py, plugins/__init__.py; client: …"
    var groups = {}, order = [];
    files.forEach(function (file) {
      var parts = String(file).replace(":", "/").split("/");
      var repo = parts.length > 1 ? parts[0] : "";
      if (!groups[repo]) { groups[repo] = []; order.push(repo); }
      groups[repo].push(parts.slice(1).slice(-2).join("/") || parts[0]);
    });
    return order.map(function (repo) { return (repo ? repo + ": " : "") + listed(groups[repo], 3); }).join("; ");
  }

  function listed(items, shown) {
    if (items.length <= shown) return items.join(", ");
    return items.slice(0, shown).join(", ") + " and " + (items.length - shown) + " more";
  }

  var learnAuto = true;

  function learnCard(candidate) {
    var card = el("article", { class: "skill-card" });
    var head = el("div", { class: "skill-head" });
    head.appendChild(el("span", { class: "skill-kind skill-kind-" + candidate.kind.toLowerCase() }, candidate.kind));
    head.appendChild(el("span", { class: candidate.confirmed ? "skill-state confirmed" : "skill-state" },
                        candidate.confirmed ? "✓ confirmed by tests"
                          : learnAuto ? "waiting for tests: added on its own once they pass" : "not confirmed yet"));
    card.appendChild(head);
    card.appendChild(el("h4", null, candidate.task || candidate.title.replace(/^How it was done: /, "")));
    var files = candidate.files || [];
    var target = el("p", { class: "skill-target" }, files.length
      ? "Agents working on " + byRepo(files) + " will be told:" : "Agents will be told:");
    target.title = files.join("\n");
    card.appendChild(target);
    var said = el("blockquote", { class: "skill-quote" }, candidate.text);
    card.appendChild(said);
    var proof = [];
    if ((candidate.tests || []).length) proof.push("tests passed: " + listed(candidate.tests, 2));
    if (candidate.said) proof.push("the agent noted “" + candidate.said + "”");
    if (!proof.length) proof.push(candidate.why);
    card.appendChild(el("p", { class: "skill-proof" }, proof.join(" · ")));
    var status = el("p", { class: "hint", "aria-live": "polite" });
    var approve = el("button", { type: "button", class: "button button-primary button-small" },
                     learnAuto ? "Add now" : "Approve for all agents");
    var edit = el("button", { type: "button", class: "button button-quiet button-small" }, "Edit wording");
    var drop = el("button", { type: "button", class: "button button-quiet button-small" }, "Drop");
    edit.addEventListener("click", function () {
      var editing = said.getAttribute("contenteditable") === "true";
      said.setAttribute("contenteditable", editing ? "false" : "true");
      edit.textContent = editing ? "Edit wording" : "Done editing";
      if (!editing) { said.focus(); }
    });
    function decide(url, body, done) {
      var by = learnBy.value.trim();
      if (!by) { status.textContent = "Fill in your name (top right) first."; learnBy.focus(); return; }
      approve.disabled = edit.disabled = drop.disabled = true;
      said.setAttribute("contenteditable", "false");
      requestJSON(url, Object.assign({ id: candidate.id, by: by }, body)).then(function (result) {
        if (result.error) throw new Error(result.error);
        status.textContent = done;
        card.classList.add("suggestion-added");
      }).catch(function (error) {
        approve.disabled = edit.disabled = drop.disabled = false;
        status.textContent = error.message || "Could not save.";
      });
    }
    approve.addEventListener("click", function () {
      decide("/api/learn/approve", { text: said.textContent.trim() }, "Added. Agents working on these files get it.");
      loadSkills();
    });
    drop.addEventListener("click", function () { decide("/api/learn/drop", {}, "Dropped. It is not proposed again."); });
    var actions = el("div", { class: "suggestion-actions" });
    [approve, edit, drop].forEach(function (b) { actions.appendChild(b); });
    card.appendChild(actions);
    card.appendChild(status);
    return card;
  }

  function skillCard(skill) {
    var card = el("article", { class: "skill-card" });
    var head = el("div", { class: "skill-head" });
    head.appendChild(el("span", { class: "skill-kind skill-kind-" + skill.kind.toLowerCase() }, skill.kind));
    head.appendChild(el("span", { class: skill.confirmed ? "skill-state confirmed" : "skill-state" },
                        skill.confirmed ? "✓ confirmed by tests" : "approved without tests"));
    card.appendChild(head);
    card.appendChild(el("h4", null, String(skill.title || "").replace(/^How it was done: /, "")));
    var files = skill.files || [];
    var target = el("p", { class: "skill-target" }, files.length
      ? "Agents working on " + byRepo(files) + " are told:" : "Agents are told:");
    target.title = files.join("\n");
    card.appendChild(target);
    card.appendChild(el("blockquote", { class: "skill-quote" }, skill.text || ""));
    card.appendChild(el("p", { class: "skill-added" }, (skill.automatic ? "Added on its own when tests confirmed it"
      : "Approved by " + (skill.added_by || "a person")) + " · " + String(skill.at || "").slice(0, 10)));
    var status = el("p", { class: "hint", "aria-live": "polite" });
    var remove = el("button", { type: "button", class: "button button-quiet button-small" }, "Remove from the graph");
    remove.addEventListener("click", function () {
      var by = learnBy.value.trim();
      if (!by) { status.textContent = "Fill in your name (top right) first."; learnBy.focus(); return; }
      remove.disabled = true;
      requestJSON("/api/learn/remove", { id: skill.id, by: by }).then(function (result) {
        if (result.error) throw new Error(result.error);
        status.textContent = "Removed. Agents are no longer told this, and it is not added again.";
        card.classList.add("suggestion-added");
      }).catch(function (error) {
        remove.disabled = false;
        status.textContent = error.message || "Could not remove.";
      });
    });
    var actions = el("div", { class: "suggestion-actions" });
    actions.appendChild(remove);
    card.appendChild(actions);
    card.appendChild(status);
    return card;
  }

  var skillsAll = false;
  document.getElementById("skills-more").addEventListener("click", function () { skillsAll = true; loadSkills(); });

  function loadSkills() {
    var list = document.getElementById("skills-list");
    var more = document.getElementById("skills-more");
    return fetchJSON("/api/learn/skills").then(function (data) {
      if (data.error) throw new Error(data.error);
      learnAuto = !data.setting || data.setting.auto !== false;
      document.querySelectorAll('input[name="skill-setting"]').forEach(function (r) {
        r.checked = (r.value === "auto") === learnAuto;
      });
      var found = data.skills || [];
      document.getElementById("skills-count").textContent = found.length;
      list.innerHTML = "";
      more.hidden = skillsAll || found.length <= LEARN_SHOWN;
      more.textContent = "Show " + (found.length - LEARN_SHOWN) + " more";
      if (!found.length) { setEmpty(list, "None yet."); return; }
      found.slice(0, skillsAll ? found.length : LEARN_SHOWN).forEach(function (s) { list.appendChild(skillCard(s)); });
    }).catch(function () { setEmpty(list, "Could not load the skills."); });
  }

  document.querySelectorAll('input[name="skill-setting"]').forEach(function (radio) {
    radio.addEventListener("change", function () {
      var status = document.getElementById("skill-setting-status");
      var by = learnBy.value.trim();
      if (!by) { status.textContent = "Fill in your name (top right) first."; learnBy.focus(); loadSkills(); return; }
      requestJSON("/api/learn/setting", { auto: radio.value === "auto", by: by }).then(function (result) {
        if (result.error) throw new Error(result.error);
        status.textContent = result.auto ? "Saved: tested skills are added on their own." : "Saved: you approve each one first.";
        loadSkills().then(loadLearn);
      }).catch(function (error) { status.textContent = error.message || "Could not save."; loadSkills(); });
    });
  });

  var LEARN_SHOWN = 5;
  var learnAll = false;
  document.getElementById("learn-more").addEventListener("click", function () { learnAll = true; loadLearn(); });

  function loadLearn() {
    var list = document.getElementById("learn-list");
    var more = document.getElementById("learn-more");
    fetchJSON("/api/learn/candidates").then(function (data) {
      if (data.error) throw new Error(data.error);
      var found = data.candidates || [];
      document.getElementById("learn-count").textContent = found.length;
      document.getElementById("tab-count-skills").textContent = found.length || "";
      list.innerHTML = "";
      more.hidden = learnAll || found.length <= LEARN_SHOWN;
      more.textContent = "Show " + (found.length - LEARN_SHOWN) + " more";
      if (!found.length) { setEmpty(list, "Nothing waiting. Notes appear here as agents leave them."); return; }
      found.slice(0, learnAll ? found.length : LEARN_SHOWN).forEach(function (c) { list.appendChild(learnCard(c)); });
    }).catch(function () { setEmpty(list, "Could not load candidates."); });
  }
  loadSkills().then(loadLearn);

  // To publish (PLAN.md section 17, 7b): one list of everything that may go to the public graph.
  var LESSON_FIELDS = [["problem_kind", "Situation"], ["mechanism", "What worked"], ["principle", "Principle"],
                       ["when_not", "When not"]];

  function lessonCard(item, state) {
    var card = el("article", { class: "goal-card" });
    var lesson = item.lesson;
    card.appendChild(el("p", { class: "eyebrow" }, state + " · written by " + item.written_by + ", " +
      String(item.at || "").slice(0, 10) + (item.decided_by ? " · " + state + " by " + item.decided_by : "")));
    LESSON_FIELDS.forEach(function (pair) {
      if (lesson[pair[0]]) card.appendChild(el("p", null, pair[1] + ": " + lesson[pair[0]]));
    });
    var evidence = lesson.evidence || {};
    card.appendChild(el("p", { class: "hint" }, "Evidence: " + ([evidence.tests_passed ? "tests passed" : null,
      evidence.seen ? "seen " + evidence.seen : null].filter(Boolean).join(", ") || "none") + " · outcome: " +
      (lesson.outcome || "unknown") + " · areas: " + ((lesson.areas || []).join(", ") || "none")));
    if (state === "proposed") {
      var links = item.connects_to || [];
      card.appendChild(el("p", { class: "hint" }, links.length ? "Would connect to: " + links.map(function (c) {
        return c.title + (c.far ? " (another field)" : "");
      }).join("; ") : "Would connect to no lesson in the public graph yet."));
      var status = el("p", { class: "hint", "aria-live": "polite" });
      var agree = el("button", { type: "button", class: "button button-primary button-small" }, "Agree");
      var drop = el("button", { type: "button", class: "button button-quiet button-small" }, "Drop");
      function decide(answer, done) {
        var by = learnBy.value.trim();
        if (!by) { status.textContent = "Fill in your name above (Approved by) first."; learnBy.focus(); return; }
        agree.disabled = drop.disabled = true;
        requestJSON("/api/lessons/decide", { id: item.id, answer: answer, by: by }).then(function (result) {
          if (result.error) throw new Error(result.error);
          status.textContent = done;
          card.classList.add("suggestion-added");
        }).catch(function (error) {
          agree.disabled = drop.disabled = false;
          status.textContent = error.message || "Could not save.";
        });
      }
      agree.addEventListener("click", function () { decide("agree", "Agreed. Publish it with zenos publish."); });
      drop.addEventListener("click", function () { decide("drop", "Dropped. It is not suggested again."); });
      var actions = el("div", { class: "suggestion-actions" });
      actions.appendChild(agree);
      actions.appendChild(drop);
      card.appendChild(actions);
      card.appendChild(status);
    } else if (state === "published") {
      card.appendChild(el("p", { class: "hint" }, "In the public graph as " + item.public_id + "."));
    }
    return card;
  }

  function loadPublish() {
    var list = document.getElementById("publish-list");
    fetchJSON("/api/publish/list").then(function (data) {
      if (data.error) throw new Error(data.error);
      document.getElementById("publish-count").textContent = data.proposed.length + data.agreed.length;
      document.getElementById("tab-count-publish").textContent = data.proposed.length + data.agreed.length || "";
      document.getElementById("publish-summary").textContent = data.waiting.length + " learned here with no lesson yet" +
        (data.waiting.length ? " (ask your AI in the chat to write the lessons)" : "") + " · " + data.proposed.length +
        " waiting for you · " + data.agreed.length + " agreed · " + data.published.length + " published · " +
        data.dropped.length + " dropped";
      list.innerHTML = "";
      var shown = 0;
      ["proposed", "agreed", "published"].forEach(function (state) {
        data[state].forEach(function (item) { list.appendChild(lessonCard(item, state)); shown += 1; });
      });
      if (!shown) setEmpty(list, "Nothing to publish yet. Approved skills and notes confirmed by tests become lessons once your AI writes them.");
    }).catch(function () { setEmpty(list, "Could not load the list."); });
  }
  loadPublish();

  loadRuns();
})();
