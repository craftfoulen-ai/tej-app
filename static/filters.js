(function () {
  "use strict";

  var state = {};

  function tbodyRows(table) {
    return Array.prototype.slice.call(table.querySelectorAll("tbody tr"));
  }

  function cellText(row, col) {
    var cell = row.children[col];
    return cell ? cell.textContent.trim() : "";
  }

  function colIndex(table, name) {
    var head = table.querySelector("thead tr");
    if (!head) return -1;
    var ths = head.querySelectorAll("th");
    for (var i = 0; i < ths.length; i++) {
      if (ths[i].textContent.trim() === name) return i;
    }
    return -1;
  }

  function apply(table) {
    var st = state[table.id];
    if (!st) return;
    tbodyRows(table).forEach(function (row) {
      if (row.querySelector("td[colspan]")) return;
      var ok = row.textContent.toLowerCase().indexOf(st.text) >= 0;
      if (ok) {
        for (var col in st.cols) {
          var want = st.cols[col];
          if (want && cellText(row, parseInt(col, 10)) !== want) {
            ok = false;
            break;
          }
        }
      }
      row.style.display = ok ? "" : "none";
    });
  }

  function initControl(el) {
    var table = document.getElementById(el.getAttribute("data-table"));
    if (!table) return;
    var tid = table.id;
    if (!state[tid]) state[tid] = { text: "", cols: {} };
    if (el.hasAttribute("data-col-name")) {
      var col = colIndex(table, el.getAttribute("data-col-name"));
      if (col < 0) return;
      state[tid].cols[col] = "";
      el.addEventListener("change", function () {
        state[tid].cols[col] = el.value;
        apply(table);
      });
    } else {
      el.addEventListener("input", function () {
        state[tid].text = el.value.trim().toLowerCase();
        apply(table);
      });
    }
  }

  document.querySelectorAll(".filter-text, .filter-select").forEach(initControl);
  Object.keys(state).forEach(function (tid) {
    var t = document.getElementById(tid);
    if (t) apply(t);
  });
})();
