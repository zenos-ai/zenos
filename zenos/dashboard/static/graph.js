/* zenos dashboard - graph drill-down: focus + context (Mo, 2026-12-04), not the whole graph.
   One node (a session, KPI/Objective, agent or R&D pattern) drawn large at the centre, its own
   direct neighbours on a ring around it, and everything further out collapsed into group nodes
   (with counts) on an outer ring - click a neighbour or a group member to refocus on it, click
   an expandable group to pull its members onto the neighbour ring in place (no new request -
   the initial focus response already carries them). The public pool is the one group that
   never expands past its own count, by design. Pan/zoom unchanged from the original force-
   graph version; the per-session replay slider is gone - it had no place in a focus view. */
(function () {
  "use strict";

  var TYPE_COLOR = {
    Session: "#2563eb", Checkpoint: "#7b1e12", File: "#1f8a4c", CodeEntity: "#1f8a4c",
    KPI: "#c0392b", Objective: "#d68910", Skill: "#168b83", Rule: "#67717e",
    Reasoning: "#8e44ad", Step: "#b7791f", Document: "#6d5bd0", Pattern: "#8e44ad", Agent: "#2563eb", Path: "#8e44ad",
    Task: "#16a085", PR: "#16a085", Area: "#5d6d7e", Repo: "#8a8a86", Overview: "var(--accent)",
  };
  var EDGE_COLOR = {
    follows: "#7b1e12", received: "#2563eb", applies_to: "#c0392b", contains: "#168b83",
    covers: "#d68910", tests: "#c0392b", imported_from: "#8e44ad", similar: "#8e44ad", reached: "#c0392b",
    ran: "#2563eb", checkpoint: "#7b1e12", related: "#8e44ad", solved_by: "#8e44ad",
    test_pattern: "#16a085", group: "#8a8a86", step: "#b7791f", then: "#b7791f", read: "#5b8def", changed: "#d68910",
    names: "#6d5bd0", about: "#aab1ad", suggested_for: "#16a085", published_as: "#8e44ad",
  };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&lt;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function el(tag, attrs, text) {
    var node = document.createElement(tag);
    if (attrs) Object.keys(attrs).forEach(function (key) { node.setAttribute(key, attrs[key]); });
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function layoutRing(items, radius, cx, cy) {
    var n = items.length;
    return items.map(function (item, i) {
      var angle = n ? (i / n) * 2 * Math.PI - Math.PI / 2 : 0;
      return { item: item, x: cx + radius * Math.cos(angle), y: cy + radius * Math.sin(angle) };
    });
  }

  function FocusGraph(svgEl, legendEl, data, onRefocus) {
    var cx = 600, cy = 450;
    var neighbors = (data.neighbors || []).slice();
    var groups = (data.groups || []).slice();
    var vb = [0, 0, 1200, 900];
    var selected = null;

    function expand(groupId) {
      var idx = groups.findIndex(function (g) { return g.id === groupId; });
      if (idx === -1) return;
      var group = groups[idx];
      if (!group.members) return; // the public group: never expands
      group.members.forEach(function (m) {
        neighbors.push({ id: m.id, type: m.type, label: m.label, edge_type: "group", why: null, score: null });
      });
      groups.splice(idx, 1);
      draw();
    }

    function draw() {
      var neighborRadius = Math.max(260, 14 * neighbors.length);
      var groupRadius = neighborRadius + 160;
      var neighborPositions = layoutRing(neighbors, neighborRadius, cx, cy);
      var groupPositions = layoutRing(groups, groupRadius, cx, cy);

      var typeCounts = {};
      neighbors.forEach(function (n) { typeCounts[n.type] = (typeCounts[n.type] || 0) + 1; });
      legendEl.innerHTML = '<span><b style="color:' + (TYPE_COLOR[data.focus.type] || "#777") +
        '">●</b> focus: ' + esc(data.focus.type) + "</span>" +
        Object.keys(typeCounts).sort().map(function (t) {
          return '<span><b style="color:' + (TYPE_COLOR[t] || "#777") + '">●</b> ' + esc(t) + " " + typeCounts[t] + "</span>";
        }).join("") +
        '<span><b style="color:#8a8a86">■</b> group (click to expand)</span>';

      var s = "";
      neighborPositions.forEach(function (p) {
        var color = EDGE_COLOR[p.item.edge_type] || "#999";
        s += '<line x1="' + cx + '" y1="' + cy + '" x2="' + p.x + '" y2="' + p.y +
             '" stroke="' + color + '" stroke-width="1.5" stroke-opacity="0.6"></line>';
      });
      groupPositions.forEach(function (p) {
        s += '<line x1="' + cx + '" y1="' + cy + '" x2="' + p.x + '" y2="' + p.y +
             '" stroke="#8a8a86" stroke-width="1" stroke-opacity="0.4" stroke-dasharray="5,4"></line>';
      });

      // focus node, large, centred
      s += '<circle cx="' + cx + '" cy="' + cy + '" r="42" fill="' + (TYPE_COLOR[data.focus.type] || "#777") +
           '" stroke="#0F1115" stroke-width="2"/>' +
           '<text x="' + cx + '" y="' + (cy + 60) + '" text-anchor="middle" font-weight="600">' +
           esc(String(data.focus.label).slice(0, 36)) + "</text>";

      neighborPositions.forEach(function (p) {
        var r = 16;
        var isSel = selected === p.item.id;
        s += '<g style="cursor:pointer" data-focus-id="' + esc(p.item.id) + '"><title>' +
             esc(p.item.id + " (" + p.item.type + (p.item.why ? ", " + p.item.why : "") + ")") + '</title>' +
             '<circle cx="' + p.x + '" cy="' + p.y + '" r="' + r + '" fill="' + (TYPE_COLOR[p.item.type] || "#777") +
             '" stroke="' + (isSel ? "#0F1115" : "#fff") + '" stroke-width="' + (isSel ? 3 : 1) + '"/>' +
             '<text x="' + p.x + '" y="' + (p.y + r + 12) + '" text-anchor="middle">' +
             esc(String(p.item.label || p.item.id).slice(0, 22)) + "</text></g>";
      });

      groupPositions.forEach(function (p) {
        var half = 20;
        var expandable = !!p.item.members;
        s += '<g style="cursor:' + (expandable ? "pointer" : "default") + '" data-group-id="' + esc(p.item.id) + '"><title>' +
             esc(p.item.label + " (" + p.item.count + ")" + (expandable ? " - click to expand" : " - counts only")) + '</title>' +
             '<rect x="' + (p.x - half) + '" y="' + (p.y - half) + '" width="' + (2 * half) + '" height="' + (2 * half) +
             '" fill="' + (expandable ? "#8a8a86" : "#c7c7c3") + '" stroke="#fff" stroke-width="1"/>' +
             '<text x="' + p.x + '" y="' + (p.y + 4) + '" text-anchor="middle" fill="#fff" font-size="11">' + p.item.count + "</text>" +
             '<text x="' + p.x + '" y="' + (p.y + half + 14) + '" text-anchor="middle">' +
             esc(p.item.label.slice(0, 24)) + "</text></g>";
      });

      var minX = cx - groupRadius - 80, minY = cy - groupRadius - 80;
      vb = [minX, minY, 2 * (groupRadius + 80), 2 * (groupRadius + 80)];
      svgEl.setAttribute("viewBox", vb.join(" "));
      svgEl.innerHTML = s;

      svgEl.querySelectorAll("[data-focus-id]").forEach(function (el) {
        el.addEventListener("click", function () {
          selected = el.getAttribute("data-focus-id");
          onRefocus(selected);
        });
      });
      svgEl.querySelectorAll("[data-group-id]").forEach(function (el) {
        el.addEventListener("click", function () { expand(el.getAttribute("data-group-id")); });
      });
    }

    var drag = null;
    svgEl.onmousedown = function (e) { drag = [e.clientX, e.clientY, vb[0], vb[1]]; };
    window.addEventListener("mouseup", function () { drag = null; });
    svgEl.onmousemove = function (e) {
      if (!drag) return;
      var k = vb[2] / svgEl.clientWidth;
      vb[0] = drag[2] - (e.clientX - drag[0]) * k;
      vb[1] = drag[3] - (e.clientY - drag[1]) * k;
      svgEl.setAttribute("viewBox", vb.join(" "));
    };
    svgEl.onwheel = function (e) {
      e.preventDefault();
      var f = e.deltaY > 0 ? 1.15 : 1 / 1.15;
      var r = svgEl.getBoundingClientRect();
      var mx = vb[0] + (e.clientX - r.left) / r.width * vb[2];
      var my = vb[1] + (e.clientY - r.top) / r.height * vb[3];
      vb = [mx - (mx - vb[0]) * f, my - (my - vb[1]) * f, vb[2] * f, vb[3] * f];
      svgEl.setAttribute("viewBox", vb.join(" "));
    };

    draw();
  }

  function renderKnowledge(svgEl, legendEl, overlayEl, detailEl, data) {
    var nodes = (data.nodes || []).slice();
    var edges = data.edges || [];
    var overlays = data.overlays || [];
    var laneNames = { Session: "SESSIONS", Checkpoint: "CHECKPOINTS", File: "FILES READ AND CHANGED", KPI: "TEAM KPIs", Objective: "OBJECTIVES", Step: "REASONING STEPS", Document: "DOCUMENTS",
      Skill: "SKILLS", Rule: "RULES", Knowledge: "KNOWLEDGE", Task: "TASKS", Area: "SUBJECT AREAS", Pattern: "PUBLIC PATTERNS LINKED TO OUR WORK" };
    var grouped = {};
    nodes.forEach(function (node) { (grouped[node.type] = grouped[node.type] || []).push(node); });
    Object.keys(grouped).forEach(function (type) {
      if (type === "Session" || type === "Checkpoint" || type === "File" || type === "Step") return;  // as sent: newest first; steps in order
      var kindOrder = { subject: 0, goal: 1, concept: 2, reasoning: 3 };
      grouped[type].sort(function (a, b) {
        var byKind = (kindOrder[a.kind] === undefined ? 4 : kindOrder[a.kind]) -
          (kindOrder[b.kind] === undefined ? 4 : kindOrder[b.kind]);
        return byKind || String(a.label).localeCompare(String(b.label), undefined, { numeric: true });
      });
    });
    // One column per type that has nodes, from the left edge: empty types take no space.
    var laneOrder = ["Session", "Checkpoint", "Step", "File", "Area", "Document", "Task", "KPI", "Objective", "Knowledge", "Skill", "Rule", "Pattern"];
    var laneX = {}, laneStep = 330;
    laneOrder.concat(Object.keys(grouped)).forEach(function (type) {
      if (grouped[type] && laneX[type] === undefined) laneX[type] = 60 + Object.keys(laneX).length * laneStep;
    });
    var fullWidth = Math.max(850, Object.keys(laneX).length * laneStep + 40);
    var maxCount = Math.max.apply(null, [1].concat(Object.keys(grouped).map(function (k) { return grouped[k].length; })));
    var height = Math.max(680, 160 + maxCount * 64);
    var positions = {};
    Object.keys(grouped).forEach(function (type) {
      grouped[type].forEach(function (node, i) {
        positions[node.id] = { x: laneX[type], y: 105 + i * 64 };
      });
    });
    var nodeOverlays = {};
    overlays.forEach(function (agent) {
      (agent.sessions || []).forEach(function (session) {
        (session.node_ids || []).forEach(function (id) {
          (nodeOverlays[id] = nodeOverlays[id] || []).push({ agent: agent.agent, session: session });
        });
      });
    });
    var selectedNode = null;
    var focusNode = null;
    var vb = [0, 0, fullWidth, height];

    function agentColor(name) {
      var hash = 0;
      String(name).split("").forEach(function (c) { hash = (hash * 31 + c.charCodeAt(0)) | 0; });
      return ["#2563eb", "#bd5b13", "#a23ba5", "#158477", "#ab3042"][Math.abs(hash) % 5];
    }

    function showNode(node) {
      selectedNode = node.id;
      focusNode = node.id;
      detailEl.innerHTML = "";
      detailEl.appendChild(el("div", { class: "graph-detail-heading" }, node.type));
      detailEl.appendChild(el("strong", null, node.label));
      if (node.detail) detailEl.appendChild(el("pre", { class: "graph-detail-body" }, node.detail));
      else detailEl.appendChild(el("p", { class: "hint" }, "No additional node detail."));
      var connected = edges.filter(function (edge) { return edge.src === node.id || edge.dst === node.id; });
      var relationTitle = el("h4", { class: "graph-connected-title" }, "Connected edges · " + connected.length);
      detailEl.appendChild(relationTitle);
      if (!connected.length) {
        detailEl.appendChild(el("p", { class: "hint" }, "No graph edges connect to this node yet."));
      } else {
        var list = el("ul", { class: "graph-connected-list" });
        connected.forEach(function (edge) {
          var otherId = edge.src === node.id ? edge.dst : edge.src;
          var other = nodes.find(function (item) { return item.id === otherId; });
          var relation = edge.src === node.id ? "→ " : "← ";
          var label = relation + edge.type + " · " + (other ? other.label : otherId);
          list.appendChild(el("li", null, label + (edge.why ? " — " + edge.why : "")));
        });
        detailEl.appendChild(list);
      }
      document.getElementById("graph-home-btn").textContent = "Back to full graph";
      var focusLabel = document.getElementById("graph-focus-label");
      if (focusLabel) focusLabel.textContent = "Focused on “" + node.label + "” · " +
        connected.length + " connected edge(s) · select a connected node to focus it";
      draw();
    }

    function draw() {
      var focusEdges = focusNode ? edges.filter(function (edge) {
        return edge.src === focusNode || edge.dst === focusNode;
      }) : edges;
      var focusIds = {};
      if (focusNode) {
        focusIds[focusNode] = true;
        focusEdges.forEach(function (edge) { focusIds[edge.src] = true; focusIds[edge.dst] = true; });
      }
      var visibleNodes = focusNode ? nodes.filter(function (node) { return focusIds[node.id]; }) : nodes;
      var displayPositions = {};
      if (focusNode) {
        var center = { x: 580, y: 380 };
        displayPositions[focusNode] = center;
        var neighbors = visibleNodes.filter(function (node) { return node.id !== focusNode; });
        var radius = Math.max(190, Math.min(300, 95 + neighbors.length * 22));
        neighbors.forEach(function (node, index) {
          var angle = (index / Math.max(1, neighbors.length)) * Math.PI * 2 - Math.PI / 2;
          displayPositions[node.id] = { x: center.x + radius * Math.cos(angle),
            y: center.y + radius * Math.sin(angle) };
        });
        vb = [0, 0, 1160, 760];
      } else {
        displayPositions = positions;
        vb = [0, 0, fullWidth, height];
      }
      var s = "";
      if (!focusNode) Object.keys(grouped).forEach(function (type) {
        var x = laneX[type];
        s += '<line x1="' + x + '" y1="58" x2="' + x + '" y2="' + (height - 32) +
          '" stroke="var(--line)" stroke-opacity=".55" stroke-dasharray="2,8"/>';
        s += '<text x="' + x + '" y="35" text-anchor="start" dx="-12" class="graph-lane-title">' +
          esc(laneNames[type] || type.toUpperCase()) + ' · ' + grouped[type].length + '</text>';
      });
      focusEdges.forEach(function (edge) {
        var a = displayPositions[edge.src], b = displayPositions[edge.dst];
        if (!a || !b) return;
        var color = EDGE_COLOR[edge.type] || "#aab1ad";
        var mx = (a.x + b.x) / 2;
        s += '<path d="M ' + a.x + ' ' + a.y + ' Q ' + mx + ' ' + a.y + ' ' + mx + ' ' +
          ((a.y + b.y) / 2) + ' T ' + b.x + ' ' + b.y + '" fill="none" stroke="' + color +
          '" stroke-width="1.5" stroke-opacity=".56" marker-end="url(#graph-arrow)"><title>' +
          esc(edge.type + (edge.why ? " · " + edge.why : "")) + '</title></path>';
      });
      visibleNodes.forEach(function (node) {
        var p = displayPositions[node.id], marks = nodeOverlays[node.id] || [];
        var color = TYPE_COLOR[node.type] || "#68746e";
        var stroke = selectedNode === node.id ? "#111827" : "#fff";
        var r = node.type === "Objective" || node.type === "KPI" || node.kind === "subject" ? 15 :
          (node.kind === "goal" ? 12 : 9);
        if (marks.length) {
          var overlayColor = agentColor(marks[0].agent);
          var first = marks[0].session;
          var point = (first.checkpoint && first.checkpoint.title) || "No checkpoint yet";
          s += '<circle cx="' + p.x + '" cy="' + p.y + '" r="' + (r + 7) +
            '" fill="none" stroke="' + overlayColor + '" stroke-width="3" stroke-opacity=".8"><title>' +
            esc(marks.length + " agent/session overlay(s) · " + marks[0].agent + " · " + point) + '</title></circle>';
        }
        s += '<g data-knowledge-id="' + esc(node.id) + '" style="cursor:pointer"><title>' +
          esc(node.type + " · " + node.label + (node.part === "public" ? " · accepted public" : "")) +
          '</title><circle cx="' + p.x + '" cy="' + p.y + '" r="' + r + '" fill="' + color +
          '" stroke="' + stroke + '" stroke-width="' + (selectedNode === node.id ? 4 : 1.5) + '"/>' +
          '<text x="' + (p.x + 12) + '" y="' + (p.y - 13) + '">' +
          esc(String(node.label || node.id).length > 44 ? String(node.label).slice(0, 43) + "…" : String(node.label || node.id)) + '</text></g>';
      });
      if (!nodes.length) s += '<text x="425" y="330" text-anchor="middle">Start a session or import a document to fill the graph.</text>';
      s = '<defs><marker id="graph-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto" markerUnits="strokeWidth"><path d="M0,0 L8,4 L0,8 z" fill="#68746e"/></marker></defs>' + s;
      svgEl.setAttribute("viewBox", vb.join(" "));
      svgEl.style.width = focusNode ? "100%" : fullWidth + "px";
      svgEl.style.height = focusNode ? "600px" : height + "px";
      svgEl.innerHTML = s;
      svgEl.querySelectorAll("[data-knowledge-id]").forEach(function (item) {
        item.addEventListener("click", function () {
          var node = nodes.find(function (n) { return n.id === item.getAttribute("data-knowledge-id"); });
          if (node) showNode(node);
        });
      });
      legendEl.innerHTML = Object.keys(grouped).sort().map(function (type) {
        return '<span><b style="color:' + (TYPE_COLOR[type] || "#68746e") + '">●</b> ' +
          esc(type) + " " + grouped[type].length + "</span>";
      }).join("") + (focusNode ? '<span>Showing one node and its direct connections</span>' : "") + (Object.keys(nodeOverlays).length ?
        '<span><b style="color:#2563eb">◎</b> agent/session overlay</span>' : "");
    }

    overlayEl.innerHTML = "";
    if (!overlays.length) {
      overlayEl.appendChild(el("p", { class: "hint" }, "No agent sessions or checkpoints yet."));
    } else {
      overlays.forEach(function (agent) {
        var detail = el("details", { class: "graph-agent-overlay" });
        var sessions = agent.sessions || [];
        var active = sessions.filter(function (session) { return session.active; }).length;
        detail.appendChild(el("summary", null, agent.agent + " · " + sessions.length +
          " session(s) · " + active + " active"));
        sessions.forEach(function (session) {
          var item = el("div", { class: "graph-overlay-session", "data-overlay-session": session.id });
          item.appendChild(el("strong", null, session.task));
          item.appendChild(el("span", null, session.tool + (session.active ? " · active" : " · ended")));
          if (session.checkpoint) {
            item.appendChild(el("p", null, "Checkpoint · " + session.checkpoint.title));
            if (session.checkpoint.next) item.appendChild(el("p", { class: "small" }, "Next · " + session.checkpoint.next));
          }
          detail.appendChild(item);
        });
        overlayEl.appendChild(detail);
      });
    }

    detailEl.innerHTML = "";
    detailEl.appendChild(el("p", { class: "hint" }, "Select any node to focus on it and see its direct graph connections."));
    svgEl.onmousedown = function (e) { drag = [e.clientX, e.clientY, vb[0], vb[1]]; };
    var drag = null;
    window.addEventListener("mouseup", function () { drag = null; });
    svgEl.onmousemove = function (e) {
      if (!drag) return;
      var scale = vb[2] / svgEl.clientWidth;
      vb[0] = drag[2] - (e.clientX - drag[0]) * scale;
      vb[1] = drag[3] - (e.clientY - drag[1]) * scale;
      svgEl.setAttribute("viewBox", vb.join(" "));
    };
    svgEl.onwheel = function (e) {
      e.preventDefault();
      var factor = e.deltaY > 0 ? 1.15 : 1 / 1.15;
      var rect = svgEl.getBoundingClientRect();
      var mx = vb[0] + (e.clientX - rect.left) / rect.width * vb[2];
      var my = vb[1] + (e.clientY - rect.top) / rect.height * vb[3];
      vb = [mx - (mx - vb[0]) * factor, my - (my - vb[1]) * factor,
        vb[2] * factor, vb[3] * factor];
      svgEl.setAttribute("viewBox", vb.join(" "));
    };
    draw();
    return {
      selectAgent: function (name) {
        var matches = Array.prototype.slice.call(overlayEl.querySelectorAll(".graph-agent-overlay"));
        var found = matches.find(function (item) { return item.querySelector("summary").textContent.indexOf(name) === 0; });
        if (found) { found.open = true; found.scrollIntoView({ behavior: "smooth", block: "center" }); }
      },
      selectSession: function (id) {
        var item = overlayEl.querySelector('[data-overlay-session="' + CSS.escape(id) + '"]');
        if (item) { item.closest("details").open = true; item.scrollIntoView({ behavior: "smooth", block: "center" }); }
      },
    };
  }

  window.zenosGraph = { renderFocus: FocusGraph, renderKnowledge: renderKnowledge };
})();
