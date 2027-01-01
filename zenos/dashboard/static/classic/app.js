(function () {
  "use strict";

  function el(tag, attrs, text) {
    var e = document.createElement(tag);
    if (attrs) for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    return e;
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

  function fetchJSON(url, opts) {
    return fetch(url, withPerson(opts)).then(function (r) { return r.json(); });
  }

  function svgEl(attrs) {
    // document.createElement("svg") makes an HTML element named "svg", not a real SVG-namespaced
    // node - graph.js's own svgEl.innerHTML = "<circle>...</circle>" then gets parsed as plain
    // text, not SVG, so the graph never renders. createElementNS is required here specifically.
    var e = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    if (attrs) for (var k in attrs) e.setAttribute(k, attrs[k]);
    return e;
  }

  var currentRun = null;
  var currentRunKind = "graph";

  // ---------------------------------------------------------------- main view tabs
  document.querySelectorAll("#main-tabs button").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll("#main-tabs button").forEach(function (b) { b.classList.remove("active"); });
      document.querySelectorAll("[data-view]").forEach(function (p) { p.classList.remove("visible"); });
      btn.classList.add("active");
      document.getElementById("view-" + btn.dataset.view).classList.add("visible");
    });
  });

  // ---------------------------------------------------------------- secondary tabs
  document.querySelectorAll("#more-tabs button").forEach(function (btn) {
    btn.addEventListener("click", function () {
      document.querySelectorAll("#more-tabs button").forEach(function (b) { b.classList.remove("active"); });
      document.querySelectorAll("[data-panel]").forEach(function (p) { p.classList.remove("visible"); });
      btn.classList.add("active");
      document.getElementById("panel-" + btn.dataset.tab).classList.add("visible");
    });
  });

  // ---------------------------------------------------------------- run picker
  function loadRuns() {
    return fetchJSON("/api/runs").then(function (data) {
      var pick = document.getElementById("run-pick");
      pick.innerHTML = "";
      (data.runs || []).forEach(function (run) {
        pick.appendChild(el("option", { value: run.id }, run.label + " (" + run.kind + ")"));
      });
      if (data.runs && data.runs.length) {
        currentRun = data.runs[0].id;
        currentRunKind = data.runs[0].kind;
      }
      pick.addEventListener("change", function () {
        var run = (data.runs || []).find(function (r) { return r.id === pick.value; });
        currentRun = pick.value;
        currentRunKind = run ? run.kind : "graph";
        hideDrilldown();
        loadManagerView(); loadCodersView(); loadManagerSavings(); resetRdView();
      });
    });
  }

  // ---------------------------------------------------------------- drill-down: focus + context
  function hideDrilldown() {
    document.getElementById("drilldown-panel").hidden = true;
  }

  document.getElementById("drilldown-close").addEventListener("click", hideDrilldown);

  document.getElementById("open-graph-btn").addEventListener("click", function () {
    openFocus("run:overview");
  });

  function openFocus(nodeId) {
    if (!currentRun || currentRunKind !== "graph") return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/graph/focus?node=" + encodeURIComponent(nodeId))
      .then(function (data) {
        if (data.error) return;
        var content = document.getElementById("drilldown-content");
        content.innerHTML = "";
        content.appendChild(el("h3", null, "Focus: " + data.focus.type + " - " + data.focus.label));
        var legend = el("div", { class: "legend", id: "dd-graph-legend" });
        var svg = svgEl({ id: "dd-graph-svg" });
        content.appendChild(legend);
        content.appendChild(svg);
        document.getElementById("drilldown-panel").hidden = false;
        if (window.zenosGraph) {
          window.zenosGraph.renderFocus(svg, legend, data, openFocus);
        }
        if (data.focus.type === "Session") {
          appendSessionDetail(content, data.focus.id.split(":", 2)[1]);
        }
        document.getElementById("drilldown-panel").scrollIntoView({ behavior: "smooth", block: "start" });
      });
  }

  function appendSessionDetail(content, sessionId) {
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/session/" + encodeURIComponent(sessionId))
      .then(function (d) {
        if (d.error) return;
        content.appendChild(el("h4", null, "Session detail: " + sessionId));
        content.appendChild(el("p", { class: "small" },
          (d.dev ? "dev " + d.dev : "") + (d.task ? "  · task " + d.task : "") +
          (d.cost_usd != null ? "  · cost $" + d.cost_usd.toFixed(4) : "") +
          (d.turns != null ? "  · " + d.turns + " turns" : "")));

        var grid = el("div", { class: "grid2" });
        var left = el("div");
        left.appendChild(el("h4", null, "What it received (recommended context)"));
        if (d.recommended_context_total > d.recommended_context.length) {
          left.appendChild(el("p", { class: "hint" },
            "showing top " + d.recommended_context.length + " of " + d.recommended_context_total));
        }
        (d.recommended_context || []).forEach(function (r) {
          var div = el("div", { class: "reco" });
          if (r.score != null) div.appendChild(el("span", { class: "score" }, r.score.toFixed ? r.score.toFixed(3) : String(r.score)));
          div.appendChild(document.createTextNode((r.type || "") + " " + r.title));
          if (r.why) div.appendChild(el("div", { class: "small" }, r.why));
          left.appendChild(div);
        });
        if (!d.recommended_context || !d.recommended_context.length) left.appendChild(el("p", { class: "hint" }, "(nothing recommended)"));

        var right = el("div");
        right.appendChild(el("h4", null, "What it did"));
        right.appendChild(el("p", { class: "small" }, "Files touched: " + ((d.files_touched || []).join(", ") || "(none)")));
        right.appendChild(el("h4", null, "Checkpoints"));
        (d.checkpoints || []).forEach(function (cp) {
          var body = cp.body || {};
          right.appendChild(el("div", { class: "small" }, (body.where_text || cp.title) + (body.open_text ? " - " + body.open_text : "")));
        });
        right.appendChild(el("p", { class: "small" },
          d.finished === true ? "Outcome: finished (hidden tests)" :
          d.finished === false ? "Outcome: not finished (hidden tests)" : "Outcome: not scored for this run"));

        grid.appendChild(left); grid.appendChild(right);
        content.appendChild(grid);
      });
  }

  // ---------------------------------------------------------------- Manager view
  function loadManagerView() {
    if (!currentRun) return;
    // KPIs belong to a company's server (Mo, 2027-01-01): the KPI card shows only there.
    fetchJSON("/api/goals").then(function (data) {
      document.getElementById("mgr-kpi-card").hidden = !(data && data.company);
    });
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/manager").then(function (data) {
      var tree = document.getElementById("mgr-kpi-tree");
      tree.innerHTML = "";
      (data.kpi_tree || []).forEach(function (kpi) {
        var card = el("div", { class: "kpi-card" });
        card.style.cursor = "pointer";
        card.addEventListener("click", function () { openFocus(kpi.id); });
        card.appendChild(el("div", { class: "head" }, kpi.type + ": " + kpi.title));
        card.appendChild(el("div", { class: "small" }, kpi.text || ""));
        var reach = el("div");
        (kpi.reach_summary || []).forEach(function (line) {
          reach.appendChild(el("div", { class: "small" }, line));
        });
        var badges = el("div");
        (kpi.reach || []).forEach(function (r) {
          badges.appendChild(el("span", { class: "reach-badge " + r.status },
            r.dev + " (" + (r.task || r.session_id.slice(0, 8)) + "): " + r.status.replace("_", " ")));
        });
        if (!kpi.reach || !kpi.reach.length) reach.appendChild(el("span", { class: "small" }, "not reached yet"));
        card.appendChild(reach);
        card.appendChild(badges);
        (kpi.conflicts || []).forEach(function (c) {
          card.appendChild(el("div", { class: "conflict" }, (c.dev || "?") + ": " + (c.reason || "")));
        });
        if (kpi.conflicts && kpi.conflicts.length) {
          card.appendChild(el("div", { class: "small" }, kpi.conflicts.length + " conflict(s) flagged"));
        }
        tree.appendChild(card);
      });
      if (!data.kpi_tree || !data.kpi_tree.length) tree.appendChild(el("p", { class: "hint" }, "(no KPIs/Objectives yet)"));

      var agentsBody = document.querySelector("#mgr-agents-table tbody");
      agentsBody.innerHTML = "";
      (data.agents || []).forEach(function (a) {
        var tr = el("tr");
        tr.appendChild(el("td", null, a.dev));
        tr.appendChild(el("td", null, a.tool + (a.model ? "/" + a.model : "")));
        tr.appendChild(el("td", null, String(a.sessions)));
        tr.appendChild(el("td", null, a.tasks.join(", ")));
        tr.appendChild(el("td", null, "$" + a.cost_usd.toFixed(4)));
        tr.appendChild(el("td", null, String(a.finished_count)));
        agentsBody.appendChild(tr);
      });

      var covBody = document.querySelector("#mgr-coverage-table tbody");
      covBody.innerHTML = "";
      (data.coverage_map || []).forEach(function (c) {
        var tr = el("tr");
        tr.appendChild(el("td", null, c.repo));
        tr.appendChild(el("td", null, c.covered + " / " + c.total));
        covBody.appendChild(tr);
      });

      var orphaned = document.getElementById("mgr-orphaned-list");
      orphaned.innerHTML = "";
      (data.orphaned || []).forEach(function (o) {
        orphaned.appendChild(el("p", { class: "small" },
          o.src_title + " (" + o.src + ") → " + o.dst + " [" + o.type + "] - target node not found"));
      });
      if (!data.orphaned || !data.orphaned.length) orphaned.appendChild(el("p", { class: "hint" }, "(none)"));
    });
  }

  document.getElementById("mgr-draft-btn").addEventListener("click", function () {
    var text = document.getElementById("mgr-goal-text").value.trim();
    if (!text) return;
    fetchJSON("/api/kpi/draft", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: text, kind: "KPI" }),
    }).then(function (draft) {
      var result = document.getElementById("mgr-draft-result");
      result.innerHTML = "";
      result.appendChild(el("p", { class: "small" }, "Draft: " + draft.kind + " " + draft.id + " - " + draft.title));
      var confirmBtn = el("button", { type: "button" }, "Confirm and add");
      confirmBtn.addEventListener("click", function () {
        fetchJSON("/api/kpi", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind: draft.kind, id: draft.id, title: draft.title, text: draft.text }),
        }).then(function (r) {
          result.appendChild(el("p", { class: "small" }, r.error ? "Error: " + r.error : "Added: " + r.id));
          if (!r.error) {
            document.getElementById("mgr-goal-text").value = "";
            loadManagerView(); loadAudit();
            startAttachFlow(r.id, draft.text, result);
          }
        });
      });
      result.appendChild(confirmBtn);
    });
  });

  // A new KPI/Objective has no applies_to edges yet (nothing reaches it) - find candidates
  // (free), propose with Haiku (paid, capped by that route's own estimate), confirm (writes the
  // edges). Same flow v2 already had for attaching an existing KPI, now chained right after a
  // goal is drafted through the chat (Mo, 2026-12-03).
  function startAttachFlow(kpiId, text, container) {
    var attachState = { kpiId: kpiId, text: text, picks: [] };
    container.appendChild(el("h4", null, "Attach to code"));
    var box = el("div");
    container.appendChild(box);
    fetchJSON("/api/kpi/candidates", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text }),
    }).then(function (r) {
      box.appendChild(el("p", { class: "small" }, r.candidates.length + " candidates - estimated Haiku cost $" + r.estimate_usd.toFixed(6)));
      if (!r.candidates.length) return;
      var proposeBtn = el("button", { type: "button" }, "Propose (paid, one Haiku call)");
      proposeBtn.addEventListener("click", function () {
        fetchJSON("/api/kpi/propose", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text }),
        }).then(function (pr) {
          attachState.picks = pr.picks || [];
          box.innerHTML = "";
          box.appendChild(el("p", { class: "small" }, "Haiku picked " + attachState.picks.length + " - cost $" + pr.cost_usd.toFixed(6)));
          var list = el("div");
          attachState.picks.forEach(function (pick, i) {
            var label = el("label");
            var cb = el("input", { type: "checkbox", checked: "checked" });
            cb.dataset.index = i;
            label.appendChild(cb);
            label.appendChild(document.createTextNode(" " + pick.id + " - " + pick.reason));
            list.appendChild(label); list.appendChild(el("br"));
          });
          box.appendChild(list);
          var confirmAttachBtn = el("button", { type: "button" }, "Confirm attachment");
          confirmAttachBtn.addEventListener("click", function () {
            var checked = Array.prototype.slice.call(list.querySelectorAll("input:checked"))
              .map(function (cb) { return attachState.picks[parseInt(cb.dataset.index, 10)]; });
            fetchJSON("/api/kpi/confirm", {
              method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ kpi_id: attachState.kpiId, picks: checked }),
            }).then(function (cr) {
              box.appendChild(el("p", { class: "small" }, "Confirmed: " + cr.edges_used + " edge(s)."));
              loadManagerView(); loadAudit();
            });
          });
          box.appendChild(confirmAttachBtn);
        });
      });
      box.appendChild(proposeBtn);
    });
  }

  // ---------------------------------------------------------------- Coders view
  function loadCodersView() {
    if (!currentRun) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/coders").then(function (data) {
      var lanes = document.getElementById("coders-lanes");
      lanes.innerHTML = "";
      (data.lanes || []).forEach(function (lane) {
        var card = el("div", { class: "lane" });
        card.appendChild(el("div", { class: "head" },
          lane.dev + " · " + lane.tool + (lane.model ? "/" + lane.model : "") + " · " + (lane.current_task || "no task")));
        if (lane.last_breakpoint) {
          var body = lane.last_breakpoint.body || {};
          card.appendChild(el("div", { class: "small" }, "last breakpoint: " + (body.where_text || lane.last_breakpoint.title)));
        }
        card.appendChild(el("div", { class: "files" }, "files in work: " + (lane.files_in_work.join(", ") || "(none)")));
        card.appendChild(el("div", { class: "small" }, "context received: " + lane.context_received.length + " item(s) · " +
          (lane.cost_usd != null ? "cost $" + lane.cost_usd.toFixed(4) + " total" : "no cost data")));
        var costList = el("div", { class: "small" });
        (lane.session_costs || []).forEach(function (sc) {
          costList.appendChild(el("div", null, "  " + (sc.task || sc.session_id.slice(0, 8)) + ": $" +
            (sc.cost_usd != null ? sc.cost_usd.toFixed(4) : "-") + (sc.turns != null ? " (" + sc.turns + " turns)" : "")));
        });
        card.appendChild(costList);
        card.addEventListener("click", function () { openFocus("agent:" + lane.dev); });
        lanes.appendChild(card);
      });
      if (!data.lanes || !data.lanes.length) lanes.appendChild(el("p", { class: "hint" }, "(no agents yet)"));

      var overlaps = document.getElementById("coders-overlaps");
      overlaps.innerHTML = "";
      (data.overlaps || []).forEach(function (o) {
        var text = o.touches.map(function (t) { return t.dev + (t.task ? " in " + t.task : ""); }).join(", ");
        overlaps.appendChild(el("p", { class: "small" }, o.file + ": " + text));
      });
      if (!data.overlaps || !data.overlaps.length) overlaps.appendChild(el("p", { class: "hint" }, "(none)"));

      var handoffs = document.getElementById("coders-handoffs");
      handoffs.innerHTML = "";
      (data.handoffs || []).forEach(function (h) {
        handoffs.appendChild(el("p", { class: "small" }, h.task + ": " + h.from_dev + " → " + h.to_dev));
      });
      if (!data.handoffs || !data.handoffs.length) handoffs.appendChild(el("p", { class: "hint" }, "(none)"));
    });
  }

  // ---------------------------------------------------------------- R&D view: C1 patterns (Mo, 2026-12-17)
  var rdActiveFacet = null;
  var rdActiveFilterValue = null;  // {facet, value} once "Apply" is clicked - task_type/goal
                                   // flow through to same_approach/related_fields as a pre-
                                   // filter (Mo, 2026-12-17, coverage fix); change_kind doesn't
                                   // apply to problem_kind matching, so it's never forwarded.

  function rdFilterQueryString() {
    if (!rdActiveFilterValue) return "";
    if (rdActiveFilterValue.facet !== "task_type" && rdActiveFilterValue.facet !== "goal") return "";
    return "?" + rdActiveFilterValue.facet + "=" + encodeURIComponent(rdActiveFilterValue.value);
  }

  function renderPatternCards(wrap, patterns, idKey, emptyText) {
    wrap.innerHTML = "";
    if (!patterns || !patterns.length) {
      wrap.appendChild(el("p", { class: "hint" }, emptyText || "(none yet)"));
      return;
    }
    patterns.forEach(function (p) {
      var pid = p[idKey || "id"];
      var card = el("div", { class: "pattern-card" });
      card.appendChild(el("div", { class: "meta" },
        (p.source_kind || "") + (p.outcome ? "  ·  " + p.outcome : "")));
      if (p.mechanism) card.appendChild(el("div", { class: "mechanism" }, p.mechanism));
      if (p.origin) card.appendChild(el("div", { class: "origin" }, p.origin));
      var actions = el("div", { class: "actions" });
      var acceptBtn = el("button", { type: "button" }, "Accept");
      var rejectBtn = el("button", { type: "button" }, "Reject");
      acceptBtn.addEventListener("click", function () {
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/accept", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pattern: { id: pid, score: p.score || 1.0, reason: p.origin || "" } }),
        }).then(function () { card.className = "pattern-card status-accepted"; loadAudit(); });
      });
      rejectBtn.addEventListener("click", function () {
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/reject", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pattern_id: pid }),
        }).then(function () { card.className = "pattern-card status-rejected"; loadAudit(); });
      });
      actions.appendChild(acceptBtn); actions.appendChild(rejectBtn);
      card.appendChild(actions);
      wrap.appendChild(card);
    });
  }

  // Mo, 2026-12-17 (coverage fix): "similar problem" matching can genuinely find nothing above
  // the real floor - the honest result is this message, not a blank panel.
  var RD_NO_MATCH_TEXT = "no close match in the public graph yet";

  function loadSameApproach() {
    if (!currentRun) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/same_approach" + rdFilterQueryString())
      .then(function (data) {
        renderPatternCards(document.getElementById("rd-same-approach-list"), data.patterns, null, RD_NO_MATCH_TEXT);
      });
  }

  function loadRelatedFields() {
    if (!currentRun) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/related_fields" + rdFilterQueryString())
      .then(function (data) {
        renderPatternCards(document.getElementById("rd-related-fields-list"), data.patterns, null, RD_NO_MATCH_TEXT);
      });
  }

  function loadPatternClusters() {
    if (!currentRun) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/pattern_clusters").then(function (data) {
      var wrap = document.getElementById("rd-pattern-clusters-list");
      wrap.innerHTML = "";
      (data.themes || []).forEach(function (theme) {
        wrap.appendChild(el("div", { class: "pattern-card" }, theme.summary));
      });
      if (!data.themes || !data.themes.length) {
        wrap.appendChild(el("p", { class: "hint" }, "(no accepted public patterns mirrored yet)"));
      }
    });
  }

  document.querySelectorAll("#rd-filter-chips .chip").forEach(function (chip) {
    chip.addEventListener("click", function () {
      document.querySelectorAll("#rd-filter-chips .chip").forEach(function (c) { c.classList.remove("active"); });
      chip.classList.add("active");
      rdActiveFacet = chip.getAttribute("data-facet");
      document.getElementById("rd-filter-value-row").hidden = false;
    });
  });
  document.getElementById("rd-filter-apply").addEventListener("click", function () {
    if (!currentRun || !rdActiveFacet) return;
    var value = document.getElementById("rd-filter-value").value.trim();
    if (!value) return;
    rdActiveFilterValue = { facet: rdActiveFacet, value: value };  // Mo, 2026-12-17: task_type/
    // goal now also pre-filter "Same approach elsewhere"/"Related approaches in other fields",
    // not just this chip's own exact-match list below.
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/filter?facet=" +
              encodeURIComponent(rdActiveFacet) + "&value=" + encodeURIComponent(value)).then(function (data) {
      var wrap = document.getElementById("rd-filter-results");
      wrap.innerHTML = "";
      (data.pattern_ids || []).forEach(function (pid) {
        wrap.appendChild(el("div", { class: "pattern-card" }, pid));
      });
      if (!data.pattern_ids || !data.pattern_ids.length) {
        wrap.appendChild(el("p", { class: "hint" }, "(no matches)"));
      }
    });
    loadSameApproach();
    loadRelatedFields();
  });
  document.getElementById("rd-filter-clear").addEventListener("click", function () {
    document.querySelectorAll("#rd-filter-chips .chip").forEach(function (c) { c.classList.remove("active"); });
    rdActiveFacet = null;
    rdActiveFilterValue = null;
    document.getElementById("rd-filter-value-row").hidden = true;
    document.getElementById("rd-filter-value").value = "";
    document.getElementById("rd-filter-results").innerHTML = "";
    loadSameApproach();
    loadRelatedFields();
  });

  document.getElementById("rd-search-btn").addEventListener("click", function () {
    if (!currentRun) return;
    var q = document.getElementById("rd-search-box").value.trim();
    if (!q) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/search?q=" + encodeURIComponent(q))
      .then(function (data) {
        renderPatternCards(document.getElementById("rd-search-results"), data.patterns);
      });
  });

  // ---------------------------------------------------------------- R&D view (experiments)
  var rdExperiments = [];
  var rdShowHistory = false;

  function resetRdView() {
    rdExperiments = [];
    rdShowHistory = false;
    document.getElementById("rd-refresh-estimate").textContent = "";
    loadRdExperiments();
    loadSameApproach();
    loadRelatedFields();
    loadPatternClusters();
  }

  function loadRdExperiments() {
    if (!currentRun) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments").then(function (data) {
      rdExperiments = data.experiments || [];
      renderRdExperiments();
    });
  }

  function renderEvidenceItems(wrap, items) {
    wrap.innerHTML = "";
    items.forEach(function (e) {
      wrap.appendChild(el("div", { class: "evidence-item" },
        e.title + "  (score " + e.score.toFixed(3) + ")  ·  " + e.why));
    });
  }

  function renderEvidence(wrap, preview, total, expId) {
    renderEvidenceItems(wrap, preview || []);
    if (total > (preview || []).length) {
      var more = el("button", { type: "button", class: "show-all" }, "Show all " + total);
      more.addEventListener("click", function () {
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments/" +
                  encodeURIComponent(expId) + "/evidence").then(function (data) {
          renderEvidenceItems(wrap, data.evidence || []);
        });
      });
      wrap.appendChild(more);
    }
  }

  function renderAreasFiles(wrap, areas) {
    wrap.innerHTML = "";
    var shown = areas.slice(0, 3);
    shown.forEach(function (a) {
      wrap.appendChild(el("div", { class: "area-item" }, a.file + "  ·  " + a.reason));
    });
    if (areas.length > shown.length) {
      var more = el("button", { type: "button", class: "show-all" }, "More (" + (areas.length - shown.length) + ")");
      more.addEventListener("click", function () {
        wrap.innerHTML = "";
        areas.forEach(function (a) {
          wrap.appendChild(el("div", { class: "area-item" }, a.file + "  ·  " + a.reason));
        });
      });
      wrap.appendChild(more);
    }
  }

  function renderRdExperiments() {
    var list = document.getElementById("rd-experiments-list");
    list.innerHTML = "";
    var visible = rdExperiments.filter(function (exp) { return rdShowHistory || exp.status !== "superseded"; });
    var historyCount = rdExperiments.length - rdExperiments.filter(function (exp) {
      return exp.status !== "superseded";
    }).length;
    var historyBtn = el("button", { type: "button", id: "rd-history-toggle" },
      rdShowHistory ? "Hide history" : "Show history (" + historyCount + " superseded)");
    historyBtn.hidden = historyCount === 0;
    historyBtn.addEventListener("click", function () {
      rdShowHistory = !rdShowHistory;
      renderRdExperiments();
    });
    list.appendChild(historyBtn);
    if (!visible.length) {
      list.appendChild(el("p", { class: "hint" }, "(no experiments yet - click Refresh to generate some)"));
      return;
    }
    visible.forEach(function (exp) {
      var card = el("div", { class: "experiment-card status-" + exp.status });
      var head = el("div", { class: "head", style: "cursor:pointer" },
        exp.name + "  (" + exp.status + ")");
      var body = el("div", { class: "exp-body" });
      body.hidden = true;
      head.addEventListener("click", function () { body.hidden = !body.hidden; });
      card.appendChild(head);

      body.appendChild(el("div", null, exp.idea));
      body.appendChild(el("div", { class: "small" },
        exp.public_cases + " public case(s), " + exp.with_path_count + " with a solved Path, " +
        exp.with_test_count + " with a test pattern"));
      if (exp.areas_files && exp.areas_files.length) {
        body.appendChild(el("div", { class: "small" }, "Areas/files:"));
        var areasWrap = el("div", { class: "areas" });
        renderAreasFiles(areasWrap, exp.areas_files);
        body.appendChild(areasWrap);
      }
      body.appendChild(el("div", { class: "small" }, "How to test: " + exp.how_to_test));
      body.appendChild(el("div", { class: "small" }, "Risk: " + exp.risk));

      var evidenceWrap = el("div", { class: "evidence" });
      renderEvidence(evidenceWrap, exp.evidence_preview, exp.evidence_total, exp.id);
      body.appendChild(evidenceWrap);

      var noteWrap = el("div", { class: "prepare-note" });
      body.appendChild(noteWrap);

      var actions = el("div", { class: "actions" });
      var prepareBtn = el("button", { type: "button" }, "Prepare experiment (free)");
      var acceptBtn = el("button", { type: "button" }, "Accept");
      var rejectBtn = el("button", { type: "button" }, "Reject");
      prepareBtn.addEventListener("click", function () {
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments/" +
                  encodeURIComponent(exp.id) + "/prepare", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
        }).then(function (result) {
          if (result.error) return;
          noteWrap.innerHTML = "";
          noteWrap.appendChild(el("div", { class: "small" },
            "Prepared: " + result.graph_copy_path + "  ·  objective " + result.objective_id));
          noteWrap.appendChild(el("pre", { class: "agent-prompt" }, result.agent_prompt));
        });
      });
      acceptBtn.addEventListener("click", function () {
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments/" +
                  encodeURIComponent(exp.id) + "/accept", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
        }).then(function () {
          card.className = "experiment-card status-accepted";
          head.textContent = exp.name + "  (accepted)";
          loadAudit();
        });
      });
      rejectBtn.addEventListener("click", function () {
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments/" +
                  encodeURIComponent(exp.id) + "/reject", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
        }).then(function () {
          card.className = "experiment-card status-rejected";
          head.textContent = exp.name + "  (rejected)";
          loadAudit();
        });
      });
      actions.appendChild(prepareBtn); actions.appendChild(acceptBtn); actions.appendChild(rejectBtn);
      body.appendChild(actions);

      card.appendChild(body);
      list.appendChild(card);
    });
  }

  document.getElementById("rd-refresh-btn").addEventListener("click", function () {
    if (!currentRun) return;
    var estimateBox = document.getElementById("rd-refresh-estimate");
    estimateBox.innerHTML = "";
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments/refresh/estimate", {
      method: "POST",
    }).then(function (estimate) {
      estimateBox.textContent = "Estimated cost for " + estimate.themes + " theme(s): $" +
        estimate.total_cost_usd.toFixed(6) + " - confirm to generate";
      var goBtn = el("button", { type: "button" }, "Generate (confirm)");
      goBtn.addEventListener("click", function () {
        goBtn.disabled = true;
        fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/rd/experiments/refresh", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}),
        }).then(function (result) {
          estimateBox.textContent = "Generated " + result.calls_made + " card(s), cost $" +
            result.cost_usd.toFixed(6) +
            (result.skipped.length ? " (" + result.skipped.length + " skipped, over cap)" : "");
          loadRdExperiments();
        });
      });
      estimateBox.appendChild(goBtn);
    });
  });

  // ---------------------------------------------------------------- progress chat (Manager view)
  document.getElementById("chat-estimate-btn").addEventListener("click", function () {
    var question = document.getElementById("chat-question").value.trim();
    if (!question || !currentRun) return;
    fetchJSON("/api/chat/estimate", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: currentRun, question: question }),
    }).then(function (result) {
      document.getElementById("chat-estimate").textContent = "Estimated cost: $" + result.cost_usd.toFixed(6) +
        (result.cost_usd > 0.01 ? " - over the $0.01 cap, the question will be refused" : "");
      document.getElementById("chat-ask-btn").disabled = false;
    });
  });

  document.getElementById("chat-ask-btn").addEventListener("click", function () {
    var question = document.getElementById("chat-question").value.trim();
    if (!question || !currentRun) return;
    document.getElementById("chat-ask-btn").disabled = true;
    fetchJSON("/api/chat/ask", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: currentRun, question: question }),
    }).then(function (result) {
      var log = document.getElementById("chat-log");
      var msg = el("div", { class: "msg" });
      msg.appendChild(el("div", { class: "q" }, question));
      if (result.error) {
        msg.appendChild(el("div", null, "Refused: " + result.error));
      } else {
        msg.appendChild(el("div", null, result.answer));
        msg.appendChild(el("div", { class: "citations" },
          "cost $" + result.cost_usd.toFixed(6) + (result.citations.length ? "  · cites: " + result.citations.join(", ") : "")));
      }
      log.appendChild(msg);
      document.getElementById("chat-question").value = "";
      document.getElementById("chat-estimate").textContent = "";
    });
  });

  // ---------------------------------------------------------------- savings (Manager view only) / audit / experiments
  function loadManagerSavings() {
    if (!currentRun) return;
    fetchJSON("/api/runs/" + encodeURIComponent(currentRun) + "/savings").then(function (data) {
      var container = document.getElementById("mgr-savings-content");
      container.innerHTML = "";
      var table = el("table", { class: "data" });
      var thead = el("thead");
      var headRow = el("tr");
      ["session", "after ($) - this session's own real cost"].forEach(function (h) { headRow.appendChild(el("th", null, h)); });
      thead.appendChild(headRow);
      table.appendChild(thead);
      var tbody = el("tbody");
      (data.sessions || []).forEach(function (row) {
        var tr = el("tr");
        tr.appendChild(el("td", null, row.session_id));
        tr.appendChild(el("td", null, row.after_usd.toFixed(4)));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      container.appendChild(table);
      var totals = data.totals || {};
      var text = "Total after (this run): $" + totals.after_usd.toFixed(4) +
        (totals.before_usd != null ? "  ·  before (one base-repeat sprint, whole run): $" + totals.before_usd.toFixed(4) : "");
      if (totals.baseline_range_usd) {
        text += "  ·  before (full repeat range): $" + totals.baseline_range_usd[0].toFixed(4) +
          " - $" + totals.baseline_range_usd[1].toFixed(4);
      }
      if (totals.before_usd != null || totals.baseline_range_usd) {
        text += "  ·  one run each, not a measured saving";
      }
      container.appendChild(el("p", { class: "small" }, text));
    });
  }

  function loadAudit() {
    fetchJSON("/api/audit").then(function (data) {
      var tbody = document.querySelector("#audit-table tbody");
      tbody.innerHTML = "";
      (data.entries || []).forEach(function (e) {
        var tr = el("tr");
        [e.created_at || "", e.actor || "", e.action || "", e.target || "", e.details || ""].forEach(function (v) {
          tr.appendChild(el("td", null, v));
        });
        tbody.appendChild(tr);
      });
    });
  }

  function loadExperiments() {
    fetchJSON("/api/experiments").then(function (data) {
      var ul = document.getElementById("experiments-list");
      ul.innerHTML = "";
      (data.experiments || []).forEach(function (name) { ul.appendChild(el("li", null, name)); });
      if (!data.experiments || !data.experiments.length) ul.appendChild(el("li", null, "(no graph copies yet)"));
    });
  }

  // ---------------------------------------------------------------- Explorer view (public graph)
  function renderClusterList(container, clusters) {
    container.innerHTML = "";
    var ul = el("ul", { class: "tree" });
    clusters.forEach(function (c) {
      var li = el("li", null, c.area + " (" + c.count + ")");
      var sub = el("ul");
      (c.examples || []).forEach(function (ex) { sub.appendChild(el("li", { class: "small" }, ex.text)); });
      li.appendChild(sub);
      ul.appendChild(li);
    });
    container.appendChild(ul);
  }

  function renderPatternList(container, patterns) {
    // C1 (Mo, 2026-12-15, final): each accepted pattern, with "N related approaches" when it
    // has any "related" edges (RELATED_SIMILARITY_FLOOR..NEAR_DUPLICATE_SIMILARITY, same
    // outcome, never a merge) - the whole point of counting this is to show it, not leave it a
    // backend-only field nobody reads.
    container.innerHTML = "";
    var ul = el("ul", { class: "tree" });
    (patterns || []).forEach(function (p) {
      var label = p.problem_kind || p.id;
      if (p.related_count > 0) {
        label += " - " + p.related_count + " related approach" + (p.related_count === 1 ? "" : "es");
      }
      ul.appendChild(el("li", { class: "small" }, label));
    });
    container.appendChild(ul);
  }

  function loadExplorerView(query) {
    var url = "/api/public/explorer" + (query ? "?query=" + encodeURIComponent(query) : "");
    fetchJSON(url).then(function (data) {
      var countsEl = document.getElementById("explorer-counts");
      countsEl.innerHTML = "";
      var parts = [];
      ["PR", "Path", "CodeEntity", "Patent"].forEach(function (t) {
        if (data.counts && data.counts[t] != null) parts.push(data.counts[t].toLocaleString() + " " + t);
      });
      countsEl.appendChild(el("p", { class: "small" }, parts.join(" · ") + " (this session, real counts in the public graph)"));

      var openedEl = document.getElementById("explorer-opened");
      openedEl.innerHTML = "";
      if (data.opened) {
        openedEl.appendChild(el("h4", null, "Cluster: " + data.opened.area + " (" + data.opened.count + ")"));
        var ul = el("ul", { class: "tree" });
        data.opened.examples.forEach(function (ex) { ul.appendChild(el("li", null, ex.text)); });
        openedEl.appendChild(ul);
      }

      renderClusterList(document.getElementById("explorer-clusters"), data.clusters || []);
      renderPatternList(document.getElementById("explorer-patterns"), data.patterns || []);
    });
  }

  document.getElementById("explorer-search-btn").addEventListener("click", function () {
    loadExplorerView(document.getElementById("explorer-query").value);
  });

  loadRuns().then(function () {
    loadManagerView(); loadCodersView(); loadManagerSavings(); resetRdView();
  });
  loadAudit();
  loadExperiments();
  loadExplorerView();
})();
