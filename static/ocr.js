(function () {
  "use strict";

  var config = window.OCR_CONFIG || { fields: [] };
  var pdf = null;
  var currentPage = 1;
  var scale = 1.4;
  var zones = [];
  var zoneId = 0;
  var worker = null;
  var workerLoading = null;
  var renderTask = null;
  var pendingRect = null;
  var scanning = false;

  var el = {
    file: document.getElementById("ocr-file"),
    scanAll: document.getElementById("ocr-scan-all"),
    status: document.getElementById("ocr-status"),
    error: document.getElementById("ocr-error"),
    viewer: document.getElementById("ocr-viewer"),
    stage: document.getElementById("ocr-stage"),
    canvas: document.getElementById("ocr-canvas"),
    overlay: document.getElementById("ocr-overlay"),
    pageInfo: document.getElementById("ocr-page-info"),
    zoomInfo: document.getElementById("ocr-zoom-info"),
    zones: document.getElementById("ocr-zones"),
    results: document.getElementById("ocr-results"),
    dialog: document.getElementById("ocr-dialog"),
    dialogField: document.getElementById("ocr-dialog-field")
  };

  function fail(message) {
    el.error.textContent = message;
    el.error.hidden = false;
  }

  function setStatus(text) {
    el.status.textContent = text || "";
  }

  function fieldById(id) {
    for (var i = 0; i < config.fields.length; i++) {
      if (config.fields[i].id === id) return config.fields[i];
    }
    return null;
  }

  function ocrDate(text) {
    var m = (text || "").match(/(\d{2})[\/\-.](\d{2})[\/\-.](\d{4})/);
    if (m) return m[3] + "-" + m[2] + "-" + m[1];
    m = (text || "").match(/(\d{4})-(\d{2})-(\d{2})/);
    if (m) return m[1] + "-" + m[2] + "-" + m[3];
    return null;
  }

  function ocrMoney(text) {
    var s = (text || "").replace(/[^\d.,]/g, "");
    if (!s || !/\d/.test(s)) return null;
    if (s.indexOf(",") >= 0 && s.indexOf(".") >= 0) {
      if (s.lastIndexOf(",") > s.lastIndexOf(".")) {
        s = s.replace(/\./g, "").replace(",", ".");
      } else {
        s = s.replace(/,/g, "");
      }
    } else if (s.indexOf(",") >= 0) {
      s = s.replace(/,/g, ".");
    }
    var v = parseFloat(s);
    if (!isFinite(v)) return null;
    return v.toFixed(3).replace(".", ",");
  }

  function ocrIdentifiant(text) {
    var s = (text || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    return s || null;
  }

  function ocrText(text) {
    var s = (text || "").replace(/\s+/g, " ").trim();
    return s || null;
  }

  function ocrTaux(text, options) {
    var m = (text || "").replace("%", " ").match(/\d+(?:[.,]\d+)?/);
    if (!m) return null;
    var v = parseFloat(m[0].replace(",", "."));
    if (!isFinite(v)) return null;
    var s = String(Math.round(v * 10) / 10).replace(".0", "");
    if (options && options.indexOf(s) < 0) return null;
    return s;
  }

  function formatValue(field, rawText) {
    var type = field.type;
    if (type === "date") return ocrDate(rawText);
    if (type === "money") return ocrMoney(rawText);
    if (type === "identifiant") return ocrIdentifiant(rawText);
    if (type === "taux") return ocrTaux(rawText, field.options);
    return ocrText(rawText);
  }

  function fillInput(field, value) {
    var input = document.querySelector('[name="' + field.target + '"]');
    if (!input || !value) return false;
    input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.classList.add("ocr-filled");
    setTimeout(function () { input.classList.remove("ocr-filled"); }, 2500);
    return true;
  }

  function ensureWorker() {
    if (worker) return Promise.resolve(worker);
    if (!workerLoading) {
      setStatus("Chargement du moteur OCR…");
      workerLoading = Tesseract.createWorker(config.lang || "fra").then(function (w) {
        worker = w;
        return w;
      });
    }
    return workerLoading;
  }

  function renderPage(pageNum) {
    if (!pdf) return Promise.resolve();
    currentPage = Math.min(Math.max(1, pageNum), pdf.numPages);
    if (renderTask) renderTask.cancel();
    return pdf.getPage(currentPage).then(function (page) {
      var viewport = page.getViewport({ scale: scale });
      var ctx = el.canvas.getContext("2d");
      el.canvas.width = viewport.width;
      el.canvas.height = viewport.height;
      el.overlay.style.width = viewport.width + "px";
      el.overlay.style.height = viewport.height + "px";
      el.pageInfo.textContent = "Page " + currentPage + " / " + pdf.numPages;
      el.zoomInfo.textContent = Math.round(scale * 100) + " %";
      renderTask = page.render({ canvasContext: ctx, viewport: viewport });
      return renderTask.promise;
    }).then(function () {
      renderTask = null;
      drawZones();
    }).catch(function () {});
  }

  function drawZones() {
    el.overlay.innerHTML = "";
    zones.forEach(function (z) {
      if (z.page !== currentPage) return;
      var div = document.createElement("div");
      div.className = "ocr-zone";
      div.style.left = (z.x * 100) + "%";
      div.style.top = (z.y * 100) + "%";
      div.style.width = (z.w * 100) + "%";
      div.style.height = (z.h * 100) + "%";
      div.title = fieldById(z.field) ? fieldById(z.field).label : "";
      el.overlay.appendChild(div);
    });
  }

  function renderZoneList() {
    el.zones.innerHTML = "";
    if (!zones.length) return;
    var wrap = document.createElement("div");
    wrap.className = "ocr-zone-list";
    var title = document.createElement("div");
    title.className = "small muted";
    title.textContent = "Zones définies :";
    wrap.appendChild(title);
    zones.forEach(function (z) {
      var f = fieldById(z.field);
      var row = document.createElement("div");
      row.className = "ocr-zone-row";
      var label = document.createElement("span");
      label.textContent = (f ? f.label : z.field) + " — page " + z.page;
      label.className = "ocr-zone-label";
      label.addEventListener("click", function () { renderPage(z.page); });
      var read = document.createElement("button");
      read.type = "button";
      read.className = "btn btn-secondary btn-sm";
      read.textContent = "Lire";
      read.addEventListener("click", function () { lireZone(z); });
      var del = document.createElement("button");
      del.type = "button";
      del.className = "btn btn-danger btn-sm";
      del.textContent = "✕";
      del.addEventListener("click", function () {
        zones = zones.filter(function (x) { return x.id !== z.id; });
        renderZoneList();
        drawZones();
      });
      row.appendChild(label);
      row.appendChild(read);
      row.appendChild(del);
      wrap.appendChild(row);
    });
    el.zones.appendChild(wrap);
  }

  function cropZone(zone) {
    return pdf.getPage(zone.page).then(function (page) {
      var viewport = page.getViewport({ scale: 3 });
      var full = document.createElement("canvas");
      full.width = viewport.width;
      full.height = viewport.height;
      return page.render({
        canvasContext: full.getContext("2d"),
        viewport: viewport
      }).promise.then(function () {
        var crop = document.createElement("canvas");
        crop.width = Math.max(1, Math.round(zone.w * full.width));
        crop.height = Math.max(1, Math.round(zone.h * full.height));
        crop.getContext("2d").drawImage(full,
          Math.round(zone.x * full.width), Math.round(zone.y * full.height),
          crop.width, crop.height, 0, 0, crop.width, crop.height);
        return crop;
      });
    });
  }

  function lireZone(zone, apply) {
    return ensureWorker().then(function (w) {
      setStatus("Lecture OCR « " + (fieldById(zone.field) || {}).label + " » (page " + zone.page + ")…");
      return cropZone(zone).then(function (canvas) {
        return w.recognize(canvas);
      }).then(function (res) {
        var f = fieldById(zone.field);
        var value = formatValue(f, res.data.text);
        var applied = apply !== false && value && fillInput(f, value);
        setStatus(applied
          ? "✓ " + f.label + " = " + value
          : (value ? "Valeur reconnue : " + value : "Aucun texte reconnu"));
        return { field: f, page: zone.page, value: value, applied: applied };
      });
    });
  }

  function addResultRow(table, res) {
    var tr = document.createElement("tr");
    var tdF = document.createElement("td");
    tdF.textContent = res.field.label;
    var tdP = document.createElement("td");
    tdP.textContent = "page " + res.page;
    var tdV = document.createElement("td");
    tdV.textContent = res.value || "—";
    var tdA = document.createElement("td");
    if (res.value) {
      if (res.applied) {
        tdA.textContent = "✓ appliqué";
        tdA.className = "muted small";
      } else {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-secondary btn-sm";
        btn.textContent = "Utiliser";
        btn.addEventListener("click", function () { fillInput(res.field, res.value); });
        tdA.appendChild(btn);
      }
    }
    tr.appendChild(tdF);
    tr.appendChild(tdP);
    tr.appendChild(tdV);
    tr.appendChild(tdA);
    table.appendChild(tr);
  }

  function scannerToutesLesPages() {
    if (!pdf || scanning || !zones.length) return;
    scanning = true;
    el.scanAll.disabled = true;
    el.results.innerHTML = "";
    var table = document.createElement("table");
    table.className = "ocr-results-table";
    var applied = {};
    var chain = Promise.resolve();
    var page;
    for (page = 1; page <= pdf.numPages; page++) {
      (function (p) {
        chain = chain.then(function () {
          setStatus("Scan des pages… " + p + " / " + pdf.numPages);
          return renderPage(p);
        }).then(function () {
          var inner = Promise.resolve();
          zones.forEach(function (z) {
            inner = inner.then(function () {
              return lireZone({ id: z.id, field: z.field, page: p, x: z.x, y: z.y, w: z.w, h: z.h }, false);
            }).then(function (res) {
              if (res.value) {
                if (!applied[res.field.id]) {
                  res.applied = fillInput(res.field, res.value);
                  applied[res.field.id] = true;
                }
                addResultRow(table, res);
              }
            });
          });
          return inner;
        });
      })(page);
    }
    chain.then(function () {
      scanning = false;
      el.scanAll.disabled = false;
      setStatus("Scan terminé : " + pdf.numPages + " page(s) parcourue(s).");
      if (!table.children.length) {
        var p = document.createElement("p");
        p.className = "muted";
        p.textContent = "Aucune valeur reconnue sur les pages du PDF.";
        el.results.appendChild(p);
      } else {
        el.results.appendChild(table);
      }
    }).catch(function (e) {
      scanning = false;
      el.scanAll.disabled = false;
      fail("Erreur pendant le scan : " + e.message);
    });
  }

  function initViewerHead() {
    document.getElementById("ocr-prev").addEventListener("click", function () { renderPage(currentPage - 1); });
    document.getElementById("ocr-next").addEventListener("click", function () { renderPage(currentPage + 1); });
    document.getElementById("ocr-zoom-in").addEventListener("click", function () { scale = Math.min(3, scale + 0.3); renderPage(currentPage); });
    document.getElementById("ocr-zoom-out").addEventListener("click", function () { scale = Math.max(0.5, scale - 0.3); renderPage(currentPage); });
    el.scanAll.addEventListener("click", scannerToutesLesPages);
  }

  function initDialog() {
    el.dialogField.innerHTML = "";
    config.fields.forEach(function (f) {
      var opt = document.createElement("option");
      opt.value = f.id;
      opt.textContent = f.label;
      el.dialogField.appendChild(opt);
    });
    el.dialog.addEventListener("close", function () {
      if (el.dialog.returnValue !== "ok" || !pendingRect) return;
      var zone = pendingRect;
      zone.field = el.dialogField.value;
      zone.id = ++zoneId;
      zones.push(zone);
      renderZoneList();
      drawZones();
      lireZone(zone);
      pendingRect = null;
    });
  }

  function initDrawing() {
    var drawing = false;
    var start = null;
    var rect = null;
    function toRel(ev) {
      var b = el.overlay.getBoundingClientRect();
      return {
        x: Math.min(1, Math.max(0, (ev.clientX - b.left) / b.width)),
        y: Math.min(1, Math.max(0, (ev.clientY - b.top) / b.height))
      };
    }
    el.overlay.addEventListener("mousedown", function (ev) {
      drawing = true;
      start = toRel(ev);
      rect = document.createElement("div");
      rect.className = "ocr-selection";
      el.overlay.appendChild(rect);
      ev.preventDefault();
    });
    el.overlay.addEventListener("mousemove", function (ev) {
      if (!drawing) return;
      var p = toRel(ev);
      rect.style.left = (Math.min(start.x, p.x) * 100) + "%";
      rect.style.top = (Math.min(start.y, p.y) * 100) + "%";
      rect.style.width = (Math.abs(p.x - start.x) * 100) + "%";
      rect.style.height = (Math.abs(p.y - start.y) * 100) + "%";
    });
    document.addEventListener("mouseup", function (ev) {
      if (!drawing) return;
      drawing = false;
      var p = toRel(ev);
      var zone = {
        page: currentPage,
        x: Math.min(start.x, p.x),
        y: Math.min(start.y, p.y),
        w: Math.abs(p.x - start.x),
        h: Math.abs(p.y - start.y)
      };
      rect.remove();
      if (zone.w < 0.01 || zone.h < 0.005) return;
      pendingRect = zone;
      el.dialog.returnValue = "";
      el.dialog.showModal();
    });
  }

  function initFile() {
    el.file.addEventListener("change", function () {
      var f = el.file.files && el.file.files[0];
      if (!f) return;
      if (!window.pdfjsLib) { fail("Module PDF non chargé (connexion internet requise)."); return; }
      if (!window.Tesseract) { fail("Module OCR non chargé (connexion internet requise)."); return; }
      el.error.hidden = true;
      setStatus("Chargement du PDF…");
      pdfjsLib.GlobalWorkerOptions.workerSrc =
        "https://cdnjs.cloudflare.com/ajax/libs/pdf.js/3.11.174/pdf.worker.min.js";
      var reader = new FileReader();
      reader.onload = function () {
        pdfjsLib.getDocument({ data: reader.result }).promise.then(function (doc) {
          pdf = doc;
          zones = [];
          zoneId = 0;
          el.viewer.hidden = false;
          el.scanAll.disabled = false;
          el.results.innerHTML = "";
          renderZoneList();
          setStatus(doc.numPages + " page(s) chargée(s).");
          renderPage(1);
        }).catch(function (e) {
          fail("Impossible de lire le PDF : " + e.message);
        });
      };
      reader.readAsArrayBuffer(f);
    });
  }

  initFile();
  initViewerHead();
  initDialog();
  initDrawing();
})();
