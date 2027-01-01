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
    Session: "#2563eb", Checkpoint: "#7b1e12", CodeEntity: "#1f8a4c",
    KPI: "#c0392b", Objective: "#d68910", Agent: "#2563eb", Path: "#8e44ad",
    Task: "#16a085", PR: "#16a085", Repo: "#8a8a86", Overview: "#0F1115",
  };
  var EDGE_COLOR = {
    follows: "#7b1e12", received: "#2563eb", applies_to: "#c0392b", reached: "#c0392b",
    ran: "#2563eb", solved_by: "#8e44ad", test_pattern: "#16a085", group: "#8a8a86",
  };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&lt;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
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

  window.zenosGraph = { renderFocus: FocusGraph };
})();
