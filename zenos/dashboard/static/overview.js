/* zenos dashboard - the friendly overview (Mo, 2026-12-23): four tabs.
   Objectives & KPIs: each goal with the agents and sessions that have it.
   Agents: each agent with its latest sessions, starting from what it was asked and is doing.
   Live now: the sessions working right now and their latest actions.
   Full graph: the reasoning graph as before.
   What zenos keeps to improve the reasoning (steps, step words, hints, checkpoints) stays one
   click away under "How it worked" on each session, never removed. */
(function () {
  "use strict";

  var TOOL_NAMES = { claude_code: "Claude Code", codex: "Codex" };
  var STATUS = {
    working: { label: "Working now", cls: "st-working" },
    open: { label: "Open, quiet", cls: "st-open" },
    finished: { label: "Finished", cls: "st-finished" },
  };
  var data = null;
  var HINT_WORDS = { used: "Used", ignored: "Not used", "no sign": "No sign", watching: "Watching" };
  function hintSummary(c) {
    c = c || {};
    if (!c.given) return "none given";
    var parts = [c.given + " given", (c.used || 0) + " used", (c.ignored || 0) + " not used"];
    if (c["no sign"]) parts.push(c["no sign"] + " no sign");
    if (c.watching) parts.push(c.watching + " still watched");
    return parts.join(" · ");
  }
  function hintTotals(sessions) {
    var t = {};
    sessions.forEach(function (s) {
      var c = (s.details && s.details.hint_counts) || {};
      Object.keys(c).forEach(function (k) { t[k] = (t[k] || 0) + c[k]; });
    });
    return t;
  }
  var shownTab = null;

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function toolName(tool) { return TOOL_NAMES[tool] || tool || "Agent"; }

  function ago(iso, nowIso) {
    if (!iso) return "";
    var now = nowIso ? Date.parse(nowIso + "Z") : Date.now();
    var secs = Math.max(0, Math.round((now - Date.parse(iso + "Z")) / 1000));
    if (secs < 60) return "just now";
    if (secs < 3600) return Math.round(secs / 60) + " min ago";
    if (secs < 86400) return Math.round(secs / 3600) + " h ago";
    return Math.round(secs / 86400) + " d ago";
  }

  function shortFile(path) { return String(path || "").split("/").pop(); }

  // plain words for a card: no markdown marks, one line, cut at a word
  function plain(text, max) {
    var s = String(text || "").replace(/\*\*|__|`/g, "").replace(/\s+/g, " ").trim();
    if (s.length <= max) return s;
    var cut = s.slice(0, max);
    var space = cut.lastIndexOf(" ");
    return (space > max * 0.6 ? cut.slice(0, space) : cut) + "…";
  }

  function statusPill(status) {
    var s = STATUS[status] || STATUS.open;
    return el("span", { class: "status-pill " + s.cls }, s.label);
  }

  function sessionById(id) {
    return (data.sessions || []).find(function (s) { return s.id === id; });
  }

  function currentRun() {
    var pick = document.getElementById("run-pick");
    return pick && pick.value;
  }

  // ---- tabs ----------------------------------------------------------------------------
  function showTab(name, remember) {
    shownTab = name;
    document.querySelectorAll(".tab").forEach(function (button) {
      var on = button.getAttribute("data-tab") === name;
      button.setAttribute("aria-selected", on ? "true" : "false");
      button.tabIndex = on ? 0 : -1;
    });
    document.querySelectorAll(".tab-panel").forEach(function (panel) {
      panel.hidden = panel.id !== "tab-" + name;
    });
    if (remember) history.replaceState(null, "", "#" + name);
    if (name === "graph") window.dispatchEvent(new Event("resize"));
    if (data && VIEWS[name]) renderGraphs();  // drawn to the width it has once shown
  }

  document.querySelectorAll(".tab").forEach(function (button, i, all) {
    button.addEventListener("click", function () { showTab(button.getAttribute("data-tab"), true); });
    button.addEventListener("keydown", function (event) {
      var step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
      if (!step) return;
      var next = all[(i + step + all.length) % all.length];
      next.focus();
      showTab(next.getAttribute("data-tab"), true);
    });
  });

  // ---- one session ---------------------------------------------------------------------
  function sessionCard(s, options) {
    options = options || {};
    var card = el("article", { class: "ov-session " + (STATUS[s.status] || STATUS.open).cls });
    var head = el("div", { class: "ov-session-head" });
    head.appendChild(statusPill(s.status));
    if (options.showTool) head.appendChild(el("span", { class: "ov-tool" }, toolName(s.tool)));
    head.appendChild(el("span", { class: "ov-when" }, ago(s.last_at, data.now)));
    card.appendChild(head);
    card.appendChild(el("h4", { class: "ov-title" }, s.title));

    var facts = el("dl", { class: "ov-facts" });
    function fact(label, value, cls) {
      if (!value) return;
      facts.appendChild(el("dt", null, label));
      facts.appendChild(el("dd", cls ? { class: cls } : null, value));
    }
    if (s.status === "working" && s.doing && !/^Result\b/.test(s.doing)) fact("Doing", plain(s.doing, 120));
    if (s.outcome) fact(s.status === "working" ? "Latest result" : "Result", plain(s.outcome, 180));
    if (s.files_changed.length) {
      var names = s.files_changed.map(shortFile);
      fact("Changed", names.slice(0, 5).join(", ") + (names.length > 5 ? " and " + (names.length - 5) + " more" : ""));
    }
    if (s.test) fact("Tests", plain(s.test.command, 60) + (s.test.ok === true ? " · passed" : s.test.ok === false ? " · failed" : ""),
      s.test.ok === false ? "bad" : s.test.ok === true ? "good" : null);
    if (s.goals.length) fact("Follows", s.goals.length + (s.goals.length === 1 ? " objective or KPI" : " objectives or KPIs"));
    card.appendChild(facts);
    card.appendChild(howItWorked(s));
    return card;
  }

  // The details zenos keeps to improve the reasoning, folded.
  function howItWorked(s) {
    var d = s.details || {};
    var fold = el("details", { class: "fold fold-small" });
    fold.appendChild(el("summary", null, "How it worked"));
    var body = el("div", { class: "fold-body" });
    if (d.steps && d.steps.length) {
      body.appendChild(el("p", { class: "fold-label" }, "Steps (" + d.steps.length + ")"));
      var ol = el("ol", { class: "ov-steps" });
      d.steps.forEach(function (step) {
        var li = el("li", { class: step.ok === false ? "bad" : step.ok === true ? "good" : null });
        li.appendChild(el("span", { class: "ov-step-kind" }, step.label));
        if (step.text) li.appendChild(el("span", { class: "ov-step-text" }, step.text.length > 200 ? step.text.slice(0, 199) + "…" : step.text));
        ol.appendChild(li);
      });
      body.appendChild(ol);
    }
    if (d.how && d.how.length) {
      body.appendChild(el("p", { class: "fold-label" }, "Path for later sessions"));
      body.appendChild(el("p", { class: "mono" }, d.how.join(" → ")));
    }
    var small = el("ul", { class: "ov-small-facts" });
    function line(text) { if (text) small.appendChild(el("li", null, text)); }
    if (d.files_read && d.files_read.length) line("Read without changing: " + d.files_read.filter(Boolean).map(shortFile).join(", "));
    if (d.test_command) line("Test command learned: " + d.test_command);
    line("Context from the graph: " + (d.context_items || 0) + " item(s)");
    if (s.outcome && plain(s.outcome, 180) !== s.outcome) line("Full result: " + s.outcome);
    if (s.files_changed.length > 5) line("All changed files: " + s.files_changed.join(", "));
    if (s.test) line("Last test command: " + s.test.command);
    if (s.task) line("Task: " + s.task);
    if (s.dev) line("Developer: " + s.dev);
    line("Started " + ago(s.started, data.now) + " · session " + s.id);
    body.appendChild(small);
    if (d.hints && d.hints.length) {
      body.appendChild(el("p", { class: "fold-label" }, "\u201cBy the way\u201d hints · " + hintSummary(d.hint_counts)));
      var hl = el("ul", { class: "ov-hints" });
      d.hints.slice().reverse().forEach(function (h) {
        var li = el("li", { class: "hint-" + h.status.replace(" ", "-") });
        li.appendChild(el("span", { class: "hint-verdict" }, HINT_WORDS[h.status] || h.status));
        li.appendChild(el("span", { class: "hint-kind" }, " " + (h.kind || "earlier work")));
        var named = h.files.map(shortFile);
        var about = named.slice(0, 3).join(", ") + (named.length > 3 ? " and " + (named.length - 3) + " more" : "");
        var from = sessionById(h.from_session);
        li.appendChild(el("span", null, " about " + about + (from ? " (from " + toolName(from.tool) + ", \u201c" + plain(from.title, 50) + "\u201d)" : "") +
          (h.where === "prompt" ? ", given with the request" : ", given when it opened the file") +
          (h.test_command ? "; with the test command " + h.test_command : "")));
        if (h.signs.length) li.appendChild(el("span", { class: "hint-signs" }, h.signs.map(function (sg) { return (sg.good ? "✓ " : "✗ ") + sg.text; }).join(" · ")));
        else if (h.status !== "watching") li.appendChild(el("span", { class: "hint-signs" }, "did not go near those files or the tests in the next " + h.calls + " tool call(s)"));
        hl.appendChild(li);
      });
      body.appendChild(hl);
    }
    if (d.checkpoints && d.checkpoints.length) {
      body.appendChild(el("p", { class: "fold-label" }, "Checkpoints"));
      var cps = el("ul", { class: "ov-small-facts" });
      d.checkpoints.slice().reverse().forEach(function (cp) {
        cps.appendChild(el("li", null, ago(cp.at, data.now) + " · " + cp.where));
      });
      body.appendChild(cps);
    }
    if (!body.childNodes.length) body.appendChild(el("p", { class: "empty-state" }, "Nothing recorded yet."));
    fold.appendChild(body);
    return fold;
  }

  // ---- Objectives & KPIs ---------------------------------------------------------------
  function renderGoals() {
    var box = document.getElementById("ov-goals");
    box.innerHTML = "";
    var goals = data.goals || [];
    document.getElementById("tab-count-goals").textContent = goals.length || "";
    if (!goals.length) {
      box.appendChild(el("p", { class: "empty-state" }, "No objective or KPI yet. Add one below: every agent gets it at its next step."));
      return;
    }
    var children = {};
    goals.forEach(function (g) { if (g.parent) (children[g.parent] = children[g.parent] || []).push(g); });
    var known = {};
    goals.forEach(function (g) { known[g.id] = true; });
    goals.filter(function (g) { return !g.parent || !known[g.parent]; }).forEach(function (g) {
      box.appendChild(goalCard(g, children[g.id] || []));
    });
  }

  function goalCard(goal, subgoals) {
    var card = el("article", { class: "ov-goal" });
    var head = el("div", { class: "ov-goal-head" });
    head.appendChild(el("span", { class: "goal-kind kind-" + goal.type.toLowerCase() }, goal.type));
    head.appendChild(el("p", { class: "ov-goal-text" }, goal.text));
    card.appendChild(head);
    card.appendChild(agentChips(goal));
    if (subgoals.length) {
      var under = el("div", { class: "ov-subgoals" });
      subgoals.forEach(function (sub) {
        var row = el("div", { class: "ov-subgoal" });
        var top = el("div", { class: "ov-goal-head" });
        top.appendChild(el("span", { class: "goal-kind kind-" + sub.type.toLowerCase() }, sub.type));
        top.appendChild(el("p", { class: "ov-goal-text" }, sub.text));
        row.appendChild(top);
        row.appendChild(agentChips(sub));
        under.appendChild(row);
      });
      card.appendChild(under);
    }
    return card;
  }

  function agentChips(goal) {
    var wrap = el("div", { class: "ov-reach" });
    var byTool = {};
    goal.sessions.forEach(function (id) {
      var s = sessionById(id);
      var tool = toolName(s ? s.tool : null);
      (byTool[tool] = byTool[tool] || []).push(s || { id: id, title: id, status: "finished" });
    });
    var tools = Object.keys(byTool);
    if (!tools.length && !goal.waiting.length) {
      wrap.appendChild(el("span", { class: "hint" }, "No agent session has started since it was added."));
      return wrap;
    }
    tools.forEach(function (tool) {
      var sessions = byTool[tool];
      var working = sessions.filter(function (s) { return s.status === "working"; }).length;
      var chip = el("button", { class: "agent-chip", type: "button",
        title: sessions.map(function (s) { return s.title; }).join("\n") });
      chip.appendChild(el("strong", null, tool));
      chip.appendChild(el("span", null, sessions.length + (sessions.length === 1 ? " session" : " sessions") +
        (working ? " · " + working + " working now" : "")));
      chip.addEventListener("click", function () { showTab("agents", true); highlightAgent(tool); });
      wrap.appendChild(chip);
    });
    if (goal.waiting.length) {
      wrap.appendChild(el("span", { class: "hint" },
        goal.waiting.length + " open session(s) get it at their next step"));
    }
    return wrap;
  }

  // ---- Agents --------------------------------------------------------------------------
  function renderAgents() {
    var box = document.getElementById("ov-agents");
    box.innerHTML = "";
    var agents = data.agents || [];
    document.getElementById("tab-count-agents").textContent = agents.length || "";
    if (!agents.length) {
      box.appendChild(el("p", { class: "empty-state" }, "No agent session yet. Start Claude Code or Codex in a connected folder."));
      return;
    }
    agents.forEach(function (agent) {
      var sessions = agent.sessions.map(sessionById).filter(Boolean);
      var section = el("section", { class: "ov-agent", "data-tool": toolName(agent.tool) });
      var head = el("div", { class: "ov-agent-head" });
      head.appendChild(el("h3", null, toolName(agent.tool)));
      var working = sessions.filter(function (s) { return s.status === "working"; }).length;
      head.appendChild(el("span", { class: "hint" }, sessions.length + " recent session(s)" +
        (working ? " · " + working + " working now" : "") + " · last active " + ago(sessions[0] && sessions[0].last_at, data.now)));
      section.appendChild(head);
      var grid = el("div", { class: "ov-session-grid" });
      var shown = sessions.slice(0, 4);
      shown.forEach(function (s) { grid.appendChild(sessionCard(s)); });
      section.appendChild(grid);
      if (sessions.length > shown.length) {
        var more = el("details", { class: "fold" });
        more.appendChild(el("summary", null, "Older sessions (" + (sessions.length - shown.length) + ")"));
        var older = el("div", { class: "ov-session-grid" });
        sessions.slice(shown.length).forEach(function (s) { older.appendChild(sessionCard(s)); });
        more.appendChild(older);
        section.appendChild(more);
      }
      box.appendChild(section);
    });
  }

  function highlightAgent(tool) {
    var target = document.querySelector('.ov-agent[data-tool="' + tool.replace(/"/g, "") + '"]');
    if (!target) return;
    target.scrollIntoView({ behavior: "smooth", block: "start" });
    target.classList.add("flash");
    setTimeout(function () { target.classList.remove("flash"); }, 1600);
  }

  // ---- Live now ------------------------------------------------------------------------
  function renderLive() {
    var box = document.getElementById("ov-live");
    box.innerHTML = "";
    box.appendChild(boardList());
    var working = (data.sessions || []).filter(function (s) { return s.status === "working"; });
    document.getElementById("tab-count-live").textContent = working.length || "";
    document.getElementById("tab-btn-live").classList.toggle("is-live", working.length > 0);
    (data.overlaps || []).forEach(function (o) {
      var names = o.sessions.map(function (id) { var s = sessionById(id); return s ? toolName(s.tool) + " (" + s.title + ")" : id; });
      box.appendChild(el("p", { class: "ov-overlap" }, "Two sessions are on " + o.file + " right now: " + names.join(" and ")));
    });
    if (!working.length) {
      var quiet = el("div", { class: "ov-quiet" });
      quiet.appendChild(el("p", { class: "empty-state" }, "No agent is working right now (nothing in the last " +
        Math.round((data.live_seconds || 600) / 60) + " minutes)."));
      var last = (data.sessions || [])[0];
      if (last) {
        quiet.appendChild(el("p", { class: "fold-label" }, "Latest session"));
        quiet.appendChild(sessionCard(last, { showTool: true }));
      }
      box.appendChild(quiet);
      return;
    }
    var grid = el("div", { class: "ov-live-grid" });
    working.forEach(function (s) {
      var card = sessionCard(s, { showTool: true });
      if (s.events && s.events.length) {
        var feed = el("ol", { class: "ov-feed" });
        s.events.slice().reverse().forEach(function (e) {
          var li = el("li", { class: "feed-" + e.kind });
          li.appendChild(el("span", { class: "ov-feed-when" }, ago(e.at, data.now)));
          li.appendChild(el("span", { class: "ov-feed-text" }, e.text));
          feed.appendChild(li);
        });
        card.insertBefore(feed, card.querySelector("details"));
      } else {
        card.insertBefore(el("p", { class: "hint" }, "Its latest actions show here from the next one on."), card.querySelector("details"));
      }
      grid.appendChild(card);
    });
    box.appendChild(grid);
  }

  // ---- graphs (Mo, 2026-12-23: "we are the graph" - each tab opens on its graph; the list
  // is the other view). Lanes left to right; a click keeps the clicked node's chain of
  // connections lit (everything it reaches to its left and to its right) and opens its
  // details beside the graph.
  var COLOR = { KPI: "#c0392b", Objective: "#d68910", Session: "#2563eb", Agent: "#168b83", File: "#1f8a4c" };
  var focusOf = {};   // graph name -> focused node id, kept across refreshes
  var viewOf = {};    // tab -> "graph" | "list"

  function svgEsc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function clip(s, n) { s = String(s || ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; }

  function laneGraph(name, host, spec) {
    var old = host.querySelector(".ov-graph-frame");
    var scroll = old ? [old.scrollLeft, old.scrollTop] : null;
    host.innerHTML = "";
    if (!spec.nodes.length) {
      host.appendChild(el("p", { class: "empty-state" }, spec.empty));
      return;
    }
    var wrap = el("div", { class: "ov-graph" });
    var frame = el("div", { class: "ov-graph-frame" });
    var panel = el("aside", { class: "ov-graph-panel", "aria-live": "polite" });
    wrap.appendChild(frame);
    wrap.appendChild(panel);
    host.appendChild(wrap);

    var byId = {}, lanes = spec.lanes.map(function () { return []; });
    spec.nodes.forEach(function (n) { byId[n.id] = n; lanes[n.lane].push(n); });
    var edges = spec.edges.filter(function (e) { return byId[e.src] && byId[e.dst]; });
    // lanes fit the frame's width; the last lane keeps room for its labels
    var LEFT = 40, ROW = 58, TOP = 74, LAST = 230;
    var room = frame.clientWidth || 880;
    var LANE = Math.max(180, Math.min(320, (room - LEFT - LAST) / Math.max(1, spec.lanes.length - 1)));
    var CHARS = Math.max(20, Math.round((LANE - 40) / 7.2));
    var rows = Math.max.apply(null, lanes.map(function (l) { return l.length; }).concat([1]));
    var height = TOP + rows * ROW + 20;
    var width = Math.max(room, LEFT + (spec.lanes.length - 1) * LANE + LAST);
    // first place each lane in order, then pull "centred" lanes next to what they link to
    lanes.forEach(function (lane, li) {
      var offset = (rows - lane.length) * ROW / 2;
      lane.forEach(function (n, i) { n.x = LEFT + li * LANE + 14; n.y = TOP + offset + i * ROW + ROW / 2; });
    });
    spec.lanes.forEach(function (lane, li) {
      if (!lane.centre) return;
      lanes[li].forEach(function (n) {
        var ys = edges.filter(function (e) { return e.src === n.id || e.dst === n.id; }).map(function (e) {
          return byId[e.src === n.id ? e.dst : e.src].y;
        });
        if (ys.length) n.want = ys.reduce(function (a, b) { return a + b; }, 0) / ys.length;
      });
      var sorted = lanes[li].slice().sort(function (a, b) { return (a.want || a.y) - (b.want || b.y); });
      var last = -Infinity;
      sorted.forEach(function (n) {
        n.y = Math.max(n.want || n.y, last + ROW);
        last = n.y;
      });
      var over = last - (TOP + rows * ROW - ROW / 2);
      if (over > 0) sorted.forEach(function (n) { n.y -= over; });
    });

    function chain(id) {
      // everything reached going left only, and going right only
      var lit = {}; lit[id] = true;
      [-1, 1].forEach(function (dir) {
        var todo = [id], seen = {}; seen[id] = true;
        while (todo.length) {
          var cur = todo.pop();
          edges.forEach(function (e) {
            var other = e.src === cur ? e.dst : e.dst === cur ? e.src : null;
            if (!other || seen[other]) return;
            if ((byId[other].lane - byId[cur].lane) * dir <= 0) return;
            seen[other] = true; lit[other] = true; todo.push(other);
          });
        }
      });
      return lit;
    }

    function draw() {
      var focus = focusOf[name] && byId[focusOf[name]] ? focusOf[name] : null;
      var lit = focus ? chain(focus) : null;
      var s = "";
      spec.lanes.forEach(function (lane, li) {
        var x = LEFT + li * LANE + 14;
        s += '<line x1="' + x + '" y1="52" x2="' + x + '" y2="' + (height - 10) + '" class="ov-lane-line"/>';
        s += '<text x="' + (x - 12) + '" y="30" class="ov-lane-title">' + svgEsc(lane.title) + " · " + lanes[li].length + "</text>";
      });
      edges.forEach(function (e) {
        var a = byId[e.src], b = byId[e.dst];
        if (a.lane > b.lane) { var t = a; a = b; b = t; }
        var on = !lit || (lit[e.src] && lit[e.dst]);
        var mx = (a.x + b.x) / 2;
        s += '<path d="M' + a.x + "," + a.y + " C" + mx + "," + a.y + " " + mx + "," + b.y + " " + b.x + "," + b.y +
          '" class="ov-edge' + (on ? "" : " dim") + (e.cls ? " " + e.cls : "") + '" stroke="' + (e.color || "#9aa39e") +
          '" stroke-width="' + (e.width || 1.4) + '"><title>' + svgEsc(e.title || "") + "</title></path>";
      });
      spec.nodes.forEach(function (n) {
        var on = !lit || lit[n.id];
        var r = n.r || 8;
        s += '<g class="ov-node' + (on ? "" : " dim") + (n.id === focus ? " focus" : "") + '" data-id="' + svgEsc(n.id) +
          '" tabindex="0" role="button" aria-label="' + svgEsc(n.kind + ": " + n.label) + '">';
        if (n.pulse) s += '<circle cx="' + n.x + '" cy="' + n.y + '" r="' + (r + 4) + '" class="ov-pulse"/>';
        if (n.ring) s += '<circle cx="' + n.x + '" cy="' + n.y + '" r="' + (r + 4) + '" fill="none" stroke="' + n.ring + '" stroke-width="2.5"/>';
        s += '<circle cx="' + n.x + '" cy="' + n.y + '" r="' + r + '" fill="' + (n.color || COLOR[n.kind] || "#68746e") + '" class="ov-dot"/>';
        s += '<text x="' + (n.x + r + 8) + '" y="' + (n.y - 2) + '" class="ov-node-label">' + svgEsc(clip(n.label, n.lane === spec.lanes.length - 1 ? 30 : CHARS)) + "</text>";
        if (n.sub) s += '<text x="' + (n.x + r + 8) + '" y="' + (n.y + 13) + '" class="ov-node-sub' + (n.subCls ? " " + n.subCls : "") + '">' + svgEsc(clip(n.sub, n.lane === spec.lanes.length - 1 ? 34 : CHARS + 6)) + "</text>";
        s += "<title>" + svgEsc(n.kind + ": " + n.label + (n.sub ? "\n" + n.sub : "")) + "</title></g>";
      });
      frame.innerHTML = '<svg class="ov-svg" width="' + width + '" height="' + height + '" viewBox="0 0 ' + width + " " + height +
        '" role="img" aria-label="' + svgEsc(spec.label) + '">' + s + "</svg>";
      frame.querySelectorAll(".ov-node").forEach(function (g) {
        function pick() {
          var id = g.getAttribute("data-id");
          focusOf[name] = focusOf[name] === id ? null : id;
          draw();
        }
        g.addEventListener("click", function (ev) { ev.stopPropagation(); pick(); });
        g.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); pick(); } });
      });
      frame.querySelector("svg").addEventListener("click", function () { if (focusOf[name]) { focusOf[name] = null; draw(); } });
      panel.innerHTML = "";
      if (focus) {
        var top = el("div", { class: "ov-panel-head" });
        top.appendChild(el("span", { class: "fold-label" }, byId[focus].kind));
        var clear = el("button", { class: "button button-quiet button-small", type: "button" }, "Show all");
        clear.addEventListener("click", function () { focusOf[name] = null; draw(); });
        top.appendChild(clear);
        panel.appendChild(top);
        panel.appendChild(spec.details(byId[focus], function (id) { focusOf[name] = id; draw(); }));
      } else {
        panel.appendChild(spec.overview());
      }
    }
    draw();
    if (scroll) { frame.scrollLeft = scroll[0]; frame.scrollTop = scroll[1]; }
  }

  function linkList(items, go) {
    var ul = el("ul", { class: "ov-links" });
    items.forEach(function (item) {
      var li = el("li");
      var b = el("button", { class: "ov-link", type: "button" }, item.label);
      b.addEventListener("click", function () { go(item.id); });
      li.appendChild(b);
      if (item.note) li.appendChild(el("span", { class: "hint" }, " " + item.note));
      ul.appendChild(li);
    });
    return ul;
  }

  function goalNodeId(id) { return "g:" + id; }
  function sessionNode(s, lane) {
    return { id: "s:" + s.id, lane: lane, kind: "Session", label: s.title, sub: (STATUS[s.status] || STATUS.open).label + " · " + ago(s.last_at, data.now),
      subCls: s.status === "working" ? "good" : null, pulse: s.status === "working", r: 8, session: s };
  }
  function agentNode(tool, lane) { return { id: "a:" + tool, lane: lane, kind: "Agent", label: toolName(tool), r: 13, tool: tool }; }
  function fileNode(path, lane, extra) {
    return Object.assign({ id: "f:" + path, lane: lane, kind: "File", label: shortFile(path), sub: path.split("/").slice(0, -1).join("/"), r: 6, path: path }, extra || {});
  }

  // ---- the team's shared board (PLAN.md section 16, part 6) ---------------------------
  var NOTE = {
    OBSERVED: { label: "Observed", color: "#64748b" }, FACT: { label: "Fact", color: "#0f766e" },
    FAIL: { label: "Failed idea", color: "#b91c1c" }, CLAIM: { label: "Claim", color: "#7c3aed" },
    PATCH_SUMMARY: { label: "Finished", color: "#1f8a4c" }, QUESTION: { label: "Question", color: "#d97706" },
    REPLY: { label: "Reply", color: "#d97706" }, PART: { label: "Part", color: "#475569" },
  };
  function boardNotes() { return (data.board && data.board.notes) || []; }
  function noteById(id) { return boardNotes().find(function (n) { return n.id === id; }); }
  function inCollision(id) {
    return ((data.board && data.board.collisions) || []).some(function (c) { return c.claims.indexOf(id) !== -1; });
  }
  function noteNode(n, lane) {
    var kind = NOTE[n.kind] || NOTE.OBSERVED;
    return { id: "n:" + n.id, lane: lane, kind: "Note", label: kind.label + ": " + n.text, sub: ago(n.created_at, data.now),
      color: kind.color, ring: inCollision(n.id) ? "#c9a227" : null, r: 6, note: n };
  }
  // a session's notes worth drawing: its open claims and questions first, then its latest notes
  function notesOf(sessionId, max) {
    var own = boardNotes().filter(function (n) { return n.session_id === sessionId; });
    own.sort(function (a, b) { return (b.kind === "CLAIM" || b.kind === "QUESTION") - (a.kind === "CLAIM" || a.kind === "QUESTION"); });
    return own.slice(0, max);
  }
  function addNotes(nodes, edges, seen, sessions, noteLane, fileLane, files, perSession) {
    var ids = {};
    sessions.forEach(function (s) { ids[s.id] = true; });
    sessions.forEach(function (s) {
      var mine = notesOf(s.id, perSession);
      boardNotes().forEach(function (n) {  // questions and replies the graph routed to this session
        if ((n.to || []).indexOf(s.id) !== -1 && mine.indexOf(n) === -1) mine.push(n);
      });
      mine.forEach(function (n) {
        if (!seen[n.id]) {
          seen[n.id] = true;
          nodes.push(noteNode(n, noteLane));
          (n.files || []).slice(0, 4).forEach(function (f) {
            if (!files[f]) { files[f] = true; nodes.push(fileNode(f, fileLane)); }
            edges.push({ src: "n:" + n.id, dst: "f:" + f, color: (NOTE[n.kind] || NOTE.OBSERVED).color, cls: "read", title: "about" });
          });
          if (ids[n.session_id]) edges.push({ src: "s:" + n.session_id, dst: "n:" + n.id, color: (NOTE[n.kind] || NOTE.OBSERVED).color, title: "wrote" });
        }
        if (n.session_id !== s.id) edges.push({ src: "s:" + s.id, dst: "n:" + n.id, color: NOTE.QUESTION.color, cls: "read", title: "routed to it by the graph" });
      });
    });
  }
  function noteDetails(n, go) {
    var box = el("div");
    var kind = NOTE[n.kind] || NOTE.OBSERVED;
    box.appendChild(el("span", { class: "ov-note-kind", style: "background:" + kind.color }, kind.label));
    box.appendChild(el("h4", { class: "ov-title" }, n.text));
    var s = sessionById(n.session_id);
    box.appendChild(el("p", { class: "hint" }, (n.auto ? "Drafted by zenos for " : "By ") + (n.tool ? toolName(n.tool) : "an agent") +
      (n.title ? ", “" + n.title + "”" : "") + " · " + ago(n.created_at, data.now)));
    if (n.files && n.files.length) box.appendChild(el("p", { class: "hint" }, "About: " + n.files.join(", ")));
    if (n.detail && n.detail !== n.text) box.appendChild(el("p", { class: "ov-note-detail" }, n.detail));
    if (inCollision(n.id)) box.appendChild(el("p", { class: "ov-overlap" }, "Overlaps another open claim: both sessions were told."));
    var links = [];
    if (s) links.push({ id: "s:" + s.id, label: s.title, note: "wrote it" });
    (n.to || []).map(sessionById).filter(Boolean).forEach(function (t) { links.push({ id: "s:" + t.id, label: t.title, note: "the graph sent it here" }); });
    if (n.reply_to && noteById(n.reply_to)) links.push({ id: "n:" + n.reply_to, label: noteById(n.reply_to).text, note: "the note it answers" });
    (n.replies || []).forEach(function (r) { links.push({ id: "n:" + r.id, label: r.text, note: "reply" }); });
    if (links.length) box.appendChild(linkList(links, go));
    return box;
  }
  // The manager view of a team run (PLAN.md section 17, step 4): each part's agent, status,
  // cost so far and last test result; the parts' costs plus the turns spent on no part make the run's.
  function runParts(r) {
    var usd = function (v) { return "$" + (v || 0).toFixed(2); };
    var wrap = el("div", { class: "ov-run" });
    wrap.appendChild(el("p", { class: "ov-run-head" }, "Run " + r.run + " · " + r.agents + " agent" + (r.agents === 1 ? "" : "s") +
      " · " + usd(r.cost_usd) + " (parts " + usd(r.parts_cost_usd) + ", no part " + usd(r.other_cost_usd) + ")"));
    if (!r.parts.length) return wrap;
    var table = el("table", { class: "ov-run-parts" });
    var tr = el("tr");
    ["Part", "Agent", "Status", "Cost", "Last test"].forEach(function (h) { tr.appendChild(el("th", null, h)); });
    table.appendChild(tr);
    r.parts.forEach(function (p) {
      var row = el("tr", { class: "st-" + p.status.replace(/ /g, "-") });
      row.appendChild(el("td", { title: (p.files || []).join(", ") }, (p.text || "").slice(0, 70)));
      row.appendChild(el("td", null, p.agent || "-"));
      row.appendChild(el("td", null, p.status + (p.waits_for && p.waits_for.length ? " (after " + p.waits_for.join(", ") + ")" : "")));
      row.appendChild(el("td", null, usd(p.cost_usd)));
      row.appendChild(el("td", null, p.last_test ? (p.last_test.ok === true ? "passed" : p.last_test.ok === false ? "failed" : "unknown") +
        (p.last_test.command ? " · " + p.last_test.command.slice(0, 40) : "") : "-"));
      table.appendChild(row);
    });
    wrap.appendChild(table);
    return wrap;
  }

  function boardList() {
    var b = data.board || { notes: [], counts: {} };
    var box = el("section", { class: "ov-board" });
    var head = el("div", { class: "ov-agent-head" });
    head.appendChild(el("h3", null, "Team board"));
    head.appendChild(el("span", { class: "hint" }, "Team mode " + (b.team_mode ? "on" : "off") + " · " +
      (Object.keys(b.counts || {}).map(function (k) { return b.counts[k] + " " + (NOTE[k] || NOTE.OBSERVED).label.toLowerCase(); }).join(", ") || "no notes yet")));
    box.appendChild(head);
    (b.runs || []).forEach(function (r) { box.appendChild(runParts(r)); });
    if (!b.notes.length) {
      box.appendChild(el("p", { class: "hint" }, "Agents put claims, failed ideas, facts, questions and finished work here with board_write; " +
        "zenos passes each note to the sessions working on the same files."));
      return box;
    }
    var filter = el("div", { class: "view-switch", role: "group", "aria-label": "Kind" });
    var listEl = el("ol", { class: "ov-board-list" });
    var shown = localStorage.getItem("zenos-board-kind") || "";
    function draw() {
      listEl.innerHTML = "";
      b.notes.filter(function (n) { return !n.reply_to && (!shown || n.kind === shown); }).forEach(function (n) {
        var kind = NOTE[n.kind] || NOTE.OBSERVED;
        var li = el("li", { class: inCollision(n.id) ? "collide" : null });
        li.appendChild(el("span", { class: "ov-note-kind", style: "background:" + kind.color }, kind.label));
        li.appendChild(el("span", { class: "ov-board-text" }, n.text));
        li.appendChild(el("span", { class: "hint" }, " " + (n.tool ? toolName(n.tool) : "") + " · " + ago(n.created_at, data.now) +
          (n.files && n.files.length ? " · " + n.files.slice(0, 3).join(", ") : "")));
        (n.replies || []).forEach(function (r) {
          li.appendChild(el("div", { class: "ov-board-reply" }, "↳ " + r.text + " (" + (r.tool ? toolName(r.tool) : "") + ", " + ago(r.created_at, data.now) + ")"));
        });
        listEl.appendChild(li);
      });
    }
    [""].concat(Object.keys(NOTE).filter(function (k) { return k !== "REPLY"; })).forEach(function (k) {
      var btn = el("button", { type: "button", class: "view-btn" + (shown === k ? " on" : ""), "aria-pressed": String(shown === k) },
        k ? NOTE[k].label : "All");
      btn.addEventListener("click", function () {
        shown = k; localStorage.setItem("zenos-board-kind", k);
        Array.prototype.forEach.call(filter.children, function (c) { c.classList.remove("on"); c.setAttribute("aria-pressed", "false"); });
        btn.classList.add("on"); btn.setAttribute("aria-pressed", "true"); draw();
      });
      filter.appendChild(btn);
    });
    box.appendChild(filter);
    draw();
    box.appendChild(listEl);
    return box;
  }

  function sessionsOfAgent(tool) { return (data.sessions || []).filter(function (s) { return s.tool === tool; }); }

  // details for any node, the same in every graph
  function details(n, go) {
    var box = el("div");
    if (n.kind === "Session") {
      box.appendChild(sessionCard(n.session, { showTool: true }));
      if (n.session.events && n.session.events.length) {
        box.appendChild(el("p", { class: "fold-label" }, "Latest actions"));
        box.appendChild(feed(n.session));
      }
    } else if (n.kind === "Agent") {
      var ss = sessionsOfAgent(n.tool);
      box.appendChild(el("h4", { class: "ov-title" }, toolName(n.tool)));
      var working = ss.filter(function (s) { return s.status === "working"; }).length;
      box.appendChild(el("p", { class: "hint" }, ss.length + " recent session(s)" + (working ? ", " + working + " working now" : "")));
      box.appendChild(el("p", { class: "hint" }, "\u201cBy the way\u201d hints: " + hintSummary(hintTotals(ss))));
      box.appendChild(linkList(ss.slice(0, 12).map(function (s) {
        return { id: "s:" + s.id, label: s.title, note: (STATUS[s.status] || STATUS.open).label + " · " + ago(s.last_at, data.now) };
      }), go));
    } else if (n.kind === "KPI" || n.kind === "Objective") {
      var g = n.goal;
      box.appendChild(el("h4", { class: "ov-title" }, g.text));
      box.appendChild(el("p", { class: "hint" }, "Added " + ago(g.created_at, data.now) + " · received by " + g.sessions.length +
        " session(s)" + (g.waiting.length ? " · " + g.waiting.length + " open session(s) get it at their next step" : "")));
      box.appendChild(linkList(g.sessions.map(sessionById).filter(Boolean).map(function (s) {
        return { id: "s:" + s.id, label: s.title, note: toolName(s.tool) + " · " + (STATUS[s.status] || STATUS.open).label };
      }), go));
    } else if (n.kind === "Note") {
      return noteDetails(n.note, go);
    } else if (n.kind === "File") {
      box.appendChild(el("h4", { class: "ov-title" }, n.path));
      if (n.overlap) box.appendChild(el("p", { class: "ov-overlap" }, "More than one session is on this file right now."));
      var on = (data.sessions || []).filter(function (s) {
        return s.files_changed.indexOf(n.path) !== -1 || (s.events || []).some(function (e) { return (e.files || []).indexOf(n.path) !== -1; });
      });
      box.appendChild(el("p", { class: "hint" }, on.length + " session(s) worked on it"));
      box.appendChild(linkList(on.map(function (s) {
        return { id: "s:" + s.id, label: s.title, note: toolName(s.tool) + " · " + (s.files_changed.indexOf(n.path) !== -1 ? "changed it" : "read it") };
      }), go));
      var about = boardNotes().filter(function (x) { return (x.files || []).indexOf(n.path) !== -1; });
      if (about.length) {
        box.appendChild(el("p", { class: "fold-label" }, "Team notes on it"));
        box.appendChild(linkList(about.slice(0, 8).map(function (x) {
          return { id: "n:" + x.id, label: x.text, note: (NOTE[x.kind] || NOTE.OBSERVED).label };
        }), go));
      }
    }
    return box;
  }

  function feed(s) {
    var ol = el("ol", { class: "ov-feed" });
    s.events.slice().reverse().forEach(function (e) {
      var li = el("li", { class: "feed-" + e.kind });
      li.appendChild(el("span", { class: "ov-feed-when" }, ago(e.at, data.now)));
      li.appendChild(el("span", { class: "ov-feed-text" }, e.text));
      ol.appendChild(li);
    });
    return ol;
  }

  function hint(text) { var p = el("div"); p.appendChild(el("p", { class: "hint" }, text)); return p; }

  function goalsGraph(host) {
    var goals = data.goals || [], nodes = [], edges = [], seen = {};
    goals.forEach(function (g) {
      nodes.push({ id: goalNodeId(g.id), lane: g.type === "KPI" ? 0 : 1, kind: g.type, label: g.text, r: 12, goal: g,
        sub: g.sessions.length + " session(s)" + (g.waiting.length ? " · " + g.waiting.length + " waiting" : "") });
      if (g.parent) edges.push({ src: goalNodeId(g.parent), dst: goalNodeId(g.id), color: COLOR.Objective, title: "objective under this KPI" });
    });
    var reached = (data.sessions || []).filter(function (s) { return goals.some(function (g) { return g.sessions.indexOf(s.id) !== -1; }); }).slice(0, 30);
    reached.forEach(function (s) {
      nodes.push(sessionNode(s, 2));
      goals.forEach(function (g) {
        if (g.sessions.indexOf(s.id) === -1) return;
        // an objective's session is drawn from the objective; a KPI's from the KPI only if no objective of it reached it
        var child = goals.some(function (c) { return c.parent === g.id && c.sessions.indexOf(s.id) !== -1; });
        if (!child) edges.push({ src: goalNodeId(g.id), dst: "s:" + s.id, color: COLOR[g.type], title: "received" });
      });
      if (!seen[s.tool]) { seen[s.tool] = true; nodes.push(agentNode(s.tool, 3)); }
      edges.push({ src: "s:" + s.id, dst: "a:" + s.tool, color: COLOR.Agent, title: "run by" });
    });
    laneGraph("goals", host, {
      label: "Objectives and KPIs and the agents that have them",
      lanes: [{ title: "KPIs" }, { title: "OBJECTIVES", centre: true }, { title: "SESSIONS" }, { title: "AGENTS", centre: true }],
      nodes: nodes, edges: edges,
      empty: "No objective or KPI yet. Add one below: every agent gets it at its next step.",
      details: details,
      overview: function () { return hint("Select a KPI, objective, session or agent to follow its connections."); },
    });
  }

  function agentsGraph(host) {
    var nodes = [], edges = [], files = {}, goalSeen = {};
    (data.agents || []).forEach(function (a) {
      nodes.push(agentNode(a.tool, 0));
      a.sessions.slice(0, 6).map(sessionById).filter(Boolean).forEach(function (s) {
        nodes.push(sessionNode(s, 1));
        edges.push({ src: "a:" + a.tool, dst: "s:" + s.id, color: COLOR.Agent, title: "ran" });
        s.goals.forEach(function (gid) {
          var g = (data.goals || []).find(function (x) { return x.id === gid; });
          if (!g) return;
          if (!goalSeen[gid]) { goalSeen[gid] = true; nodes.push({ id: goalNodeId(gid), lane: 2, kind: g.type, label: g.text, r: 10, goal: g }); }
          edges.push({ src: "s:" + s.id, dst: goalNodeId(gid), color: COLOR[g.type], title: "follows" });
        });
        s.files_changed.slice(0, 8).forEach(function (f) {
          if (!files[f]) { files[f] = true; nodes.push(fileNode(f, 3)); }
          edges.push({ src: "s:" + s.id, dst: "f:" + f, color: COLOR.File, title: "changed" });
        });
      });
    });
    var shownSessions = [];
    (data.agents || []).forEach(function (a) { shownSessions = shownSessions.concat(a.sessions.slice(0, 6).map(sessionById).filter(Boolean)); });
    addNotes(nodes, edges, {}, shownSessions, 2, 3, files, 3);
    laneGraph("agents", host, {
      label: "Agents, their latest sessions, what they follow, their team notes and what they changed",
      lanes: [{ title: "AGENTS", centre: true }, { title: "LATEST SESSIONS" }, { title: "FOLLOWS · TEAM NOTES", centre: true }, { title: "FILES", centre: true }],
      nodes: nodes, edges: edges,
      empty: "No agent session yet. Start Claude Code or Codex in a connected folder.",
      details: details,
      overview: function () {
        var box = hint("Select an agent to see its sessions, or a session to see what it did.");
        box.appendChild(el("p", { class: "fold-label" }, "\u201cBy the way\u201d hints"));
        box.appendChild(el("p", { class: "ov-hint-total" }, hintSummary(data.hint_counts)));
        var kinds = Object.keys(data.told_by_kind || {}).sort();
        if (kinds.length) {
          var held = data.held_back || {};
          var kl = el("ul", { class: "ov-hints" });
          kinds.forEach(function (k) {
            var li = el("li", null);
            li.appendChild(el("span", { class: "hint-verdict" }, k));
            li.appendChild(el("span", null, " " + hintSummary(data.told_by_kind[k]) +
              (held[k] ? " · held back: told once a session (" + held[k] + ")" : "")));
            kl.appendChild(li);
          });
          box.appendChild(kl);
        }
        box.appendChild(el("p", { class: "hint" }, "A hint tells an agent what the graph knows about a file it is about to work on: what worked and the test that proved it, " +
          "what was tried or failed, facts, earlier sessions' steps, and the skills and rules for it. A kind that agents measurably ignore is told only once a session. " +
          "Used: it changed that file or ran the test command it was given. Not used: it read the file again without changing it, " +
          "looked for how to run the tests anyway, or ran its own test command. Watched over its next 25 tool calls."));
        return box;
      },
    });
  }

  function liveGraph(host) {
    var working = (data.sessions || []).filter(function (s) { return s.status === "working"; });
    var overlap = {};
    (data.overlaps || []).forEach(function (o) { overlap[o.file] = true; });
    var nodes = [], edges = [], seen = {}, files = {};
    working.forEach(function (s) {
      if (!seen[s.tool]) { seen[s.tool] = true; nodes.push(agentNode(s.tool, 0)); }
      var n = sessionNode(s, 1);
      n.sub = s.doing || n.sub;
      nodes.push(n);
      edges.push({ src: "a:" + s.tool, dst: "s:" + s.id, color: COLOR.Agent, title: "running" });
      var now = {};
      (s.events || []).forEach(function (e) { (e.files || []).forEach(function (f) { now[f] = now[f] || "read"; if (/^Changed/.test(e.text)) now[f] = "changed"; }); });
      s.files_changed.forEach(function (f) { now[f] = "changed"; });
      Object.keys(now).slice(0, 12).forEach(function (f) {
        if (!files[f]) {
          files[f] = true;
          nodes.push(fileNode(f, 3, overlap[f] ? { color: "#c9a227", ring: "#c9a227", overlap: true, sub: "more than one session here" } : null));
        }
        edges.push({ src: "s:" + s.id, dst: "f:" + f, color: overlap[f] ? "#c9a227" : COLOR.File, cls: now[f] === "read" ? "read" : null,
          title: now[f] === "changed" ? "changing" : "reading" });
      });
    });
    addNotes(nodes, edges, {}, working, 2, 3, files, 4);
    var quiet = (data.sessions || [])[0];
    laneGraph("live", host, {
      label: "Agents working right now, their team notes and the files they are on",
      lanes: [{ title: "AGENTS", centre: true }, { title: "WORKING NOW" }, { title: "TEAM NOTES", centre: true }, { title: "FILES NOW", centre: true }],
      nodes: nodes, edges: edges,
      empty: "No agent is working right now (nothing in the last " + Math.round((data.live_seconds || 600) / 60) + " minutes)." +
        (quiet ? " Latest: " + toolName(quiet.tool) + ", \u201c" + quiet.title + "\u201d, " + ago(quiet.last_at, data.now) + "." : ""),
      details: details,
      overview: function () {
        var box = el("div");
        box.appendChild(el("p", { class: "hint" }, "Select a session to see its latest actions, or a note to see who wrote it and who the graph sent it to. " +
          "Solid lines: changing a file; dashed: reading it."));
        (data.overlaps || []).forEach(function (o) { box.appendChild(el("p", { class: "ov-overlap" }, "Two sessions are on " + o.file + " right now.")); });
        ((data.board && data.board.collisions) || []).forEach(function (c) {
          box.appendChild(el("p", { class: "ov-overlap" }, "Two open claims overlap on " + c.files.join(", ") + "."));
        });
        box.appendChild(boardList());
        return box;
      },
    });
  }

  // Graph | List on each of the three tabs; the choice is remembered in this browser
  var VIEWS = { goals: { list: "ov-goals", draw: goalsGraph }, agents: { list: "ov-agents", draw: agentsGraph }, live: { list: "ov-live", draw: liveGraph } };
  Object.keys(VIEWS).forEach(function (tab) {
    var list = document.getElementById(VIEWS[tab].list);
    var bar = el("div", { class: "view-switch", role: "group", "aria-label": "Show as" });
    ["graph", "list"].forEach(function (v) {
      var b = el("button", { type: "button", class: "view-btn", "data-view": v }, v === "graph" ? "Graph" : "List");
      b.addEventListener("click", function () { setView(tab, v); });
      bar.appendChild(b);
    });
    var host = el("div", { class: "ov-graph-host", id: "ov-" + tab + "-graph" });
    list.parentNode.insertBefore(bar, list);
    list.parentNode.insertBefore(host, list);
    VIEWS[tab].host = host;
    VIEWS[tab].bar = bar;
    var saved = null;
    try { saved = localStorage.getItem("zenos.view." + tab); } catch (_) { /* private mode */ }
    setView(tab, saved === "list" ? "list" : "graph", true);
  });

  function setView(tab, view, quiet) {
    viewOf[tab] = view;
    var v = VIEWS[tab];
    v.host.hidden = view !== "graph";
    document.getElementById(v.list).hidden = view !== "list";
    v.bar.querySelectorAll(".view-btn").forEach(function (b) { b.setAttribute("aria-pressed", b.getAttribute("data-view") === view ? "true" : "false"); });
    if (!quiet) { try { localStorage.setItem("zenos.view." + tab, view); } catch (_) { /* private mode */ } }
    if (!quiet && data) renderGraphs();
  }

  function renderGraphs() {
    Object.keys(VIEWS).forEach(function (tab) { if (viewOf[tab] === "graph") VIEWS[tab].draw(VIEWS[tab].host); });
  }

  // ---- loading -------------------------------------------------------------------------
  var openFolds = {};
  function keepFolds(fn) {
    // a refresh must not close what the user opened
    document.querySelectorAll(".ov-goals details, .ov-agents details, .ov-live details, .ov-graph-panel details").forEach(function (d, i) {
      if (d.open) openFolds[foldKey(d)] = true; else delete openFolds[foldKey(d)];
    });
    fn();
    document.querySelectorAll(".ov-goals details, .ov-agents details, .ov-live details, .ov-graph-panel details").forEach(function (d) {
      if (openFolds[foldKey(d)]) d.open = true;
    });
  }
  function foldKey(d) {
    var card = d.closest(".ov-session, .ov-agent");
    if (d.closest(".ov-graph-panel")) return "panel|" + (card ? (card.querySelector(".ov-title") || {}).textContent : "") + "|" + d.querySelector("summary").textContent;
    var title = card ? (card.querySelector(".ov-title, h3") || {}).textContent : "";
    var panel = d.closest(".tab-panel");
    return (panel ? panel.id : "") + "|" + title + "|" + d.querySelector("summary").textContent;
  }

  var lastSig = null, lastDraw = 0;
  function load() {
    var run = currentRun();
    if (!run) return;
    fetch("/api/runs/" + encodeURIComponent(run) + "/overview", { cache: "no-store",
      headers: sessionStorage.getItem("zenosMember") ? { "Authorization": "Bearer " + sessionStorage.getItem("zenosMember") } : {} })
      .then(function (response) { return response.json(); })
      .then(function (body) {
        if (body.error) {
          ["ov-goals", "ov-agents", "ov-live"].forEach(function (id) {
            var box = document.getElementById(id);
            box.innerHTML = "";
            box.appendChild(el("p", { class: "empty-state" }, "This workspace has no agent sessions to show."));
          });
          return;
        }
        // redraw only when something changed (and once a minute for the "x min ago" times)
        var sig = JSON.stringify(Object.assign({}, body, { now: null }));
        if (sig === lastSig && Date.now() - lastDraw < 60000) return;
        lastSig = sig;
        lastDraw = Date.now();
        data = body;
        keepFolds(function () { renderGoals(); renderAgents(); renderLive(); renderGraphs(); });
        if (!shownTab) {
          var wanted = location.hash.replace("#", "");
          var anyWorking = body.sessions.some(function (s) { return s.status === "working"; });
          showTab(document.getElementById("tab-" + wanted) ? wanted : anyWorking ? "live" : "goals", false);
        }
      })
      .catch(function () {});
  }

  var pick = document.getElementById("run-pick");
  if (pick) pick.addEventListener("change", function () { lastSig = null; focusOf = {}; load(); });
  // app.js fills the workspace list; wait for its first choice
  var tries = 0;
  (function first() {
    if (currentRun()) { load(); return; }
    if (tries++ < 50) setTimeout(first, 100);
  })();
  setInterval(function () { if (!document.hidden) load(); }, 4000);
})();
