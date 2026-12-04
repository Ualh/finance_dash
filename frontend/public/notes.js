// A copy of ship's Observations widget, as http://100.127.215.65:8096/notes.js hands it out; index.html names
// the service with data-endpoint, and the note, voice and upload calls go there.
// Two changes from the service's copy: the button rises by --ship-notes-lift, and « Joindre une capture de
// la page » loads html2canvas-pro from the service too (it serves it beside notes.js), not from this app.
// To refresh: curl -o frontend/public/notes.js http://100.127.215.65:8096/notes.js, then put both back.
(function () {
  "use strict";
  var me = document.currentScript || document.querySelector('script[src*="/notes.js"][data-app]');
  if (!me || window.shipNotes) return;
  window.shipNotes = true;

  var app = me.getAttribute("data-app") || location.host;
  var endpoint = new URL("/note", me.getAttribute("data-endpoint") || me.src).href;
  var listener = new URL("/voice", me.getAttribute("data-endpoint") || me.src).href;
  var waker = new URL("/wake", me.getAttribute("data-endpoint") || me.src).href;
  var uploader = new URL("/upload", me.getAttribute("data-endpoint") || me.src).href;
  var attacher = new URL("/attach", me.getAttribute("data-endpoint") || me.src).href;
  var key = "ship-notes:" + app;
  var MOST = 50;  // notes in a stack, as the service takes them
  var LONGEST_FILE = 25 * 1024 * 1024;  // bytes per file joined to a note, as the service takes them
  var MOST_FILES = 10;  // files one note names, as the service takes them
  var THUMB = 112;  // pixels on a thumbnail's side, twice as shown
  var thumbs = {};  // a file's id -> its thumbnail, for as long as the page lives
  var SVG = "http://www.w3.org/2000/svg";
  var ICONS = {  // drawn in the page itself, as no page's img-src refuses
    mic: "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3",
    stop: "M7 7h10v10H7z",
    clip: "M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.5 3.5 0 0 1 5 5L10 17.5a2 2 0 0 1-3-3l7.5-7.5",
    camera: "M4 8h3l2-3h6l2 3h3a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1zM12 17a4 4 0 1 0 0-8a4 4 0 0 0 0 8z"
  };
  var OLDER = {"words": {"capture trop lourde": "capture too heavy", "html2canvas-pro ne s'est pas installé": "html2canvas-pro did not install", "html2canvas-pro n'a pas pu être chargé": "html2canvas-pro could not be loaded", "rien entendu": "nothing heard", "pas de service Whisper": "no Whisper service", "Whisper n'a pas répondu de texte": "Whisper answered no text"}, "openings": {"Whisper a répondu ": "Whisper answered ", "Whisper n'a pas répondu (": "Whisper did not answer (", "Réponse · ": "Answer · ", "Fichier déposé : ": "File dropped: "}, "endings": {" pièce jointe": " attachment", " pièces jointes": " attachments"}};
  var store = load();

  var css =
    ":host{all:initial}" +
    "*{box-sizing:border-box;font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text','Segoe UI',system-ui,sans-serif}" +
    "[hidden]{display:none!important}" +
    ".pill,.sheet{position:fixed;z-index:2147483647;right:max(16px,env(safe-area-inset-right))}" +
    ".pill{bottom:calc(max(16px,env(safe-area-inset-bottom)) + var(--ship-notes-lift,0px));border:0;border-radius:999px;padding:0 16px;height:40px;" +
    "font-size:14px;font-weight:500;color:#fff;background:rgba(29,29,31,.62);cursor:pointer;opacity:.75;" +
    "-webkit-backdrop-filter:blur(10px);backdrop-filter:blur(10px);box-shadow:0 2px 10px rgba(0,0,0,.16);" +
    "transition:opacity .15s}" +
    ".pill:hover,.pill:focus-visible,.pill.held{opacity:1}" +
    ".sheet{bottom:16px;width:380px;max-width:calc(100vw - 32px);max-height:calc(100vh - 32px);overflow:auto;" +
    "padding:12px;border-radius:18px;background:#fff;color:#1d1d1f;" +
    "box-shadow:0 14px 44px rgba(0,0,0,.2),0 0 0 1px rgba(0,0,0,.06)}" +
    "textarea{display:block;width:100%;min-height:128px;padding:10px 12px 6px;border:0;outline:0;resize:none;" +
    "background:transparent;color:inherit;font-size:16px;line-height:1.45}" +
    "textarea::placeholder{color:#a1a1a6}" +
    ".row{display:flex;align-items:center;justify-content:flex-end;gap:8px;margin-top:8px;flex-wrap:wrap}" +
    ".say{flex:1 1 100%;min-height:18px;padding-left:6px;font-size:13px;color:#6e6e73}" +
    "button{border:0;border-radius:999px;padding:0 16px;height:38px;font-size:15px;font-weight:600;cursor:pointer}" +
    ".send{color:#fff;background:#0a62d0}.aside,.drop{color:#0a62d0;background:#eef3fb}" +
    ".shot{display:flex;align-items:center;gap:8px;padding:4px 6px 0;font-size:14px;color:#6e6e73;cursor:pointer}" +
    ".about{display:block;width:100%;height:34px;margin-top:4px;padding:0 6px;border:1px solid #e4e4e2;border-radius:10px;" +
    "background:transparent;color:inherit;font-size:14px}" +
    ".shot input{width:18px;height:18px;margin:0;accent-color:#0a62d0}" +
    ".composer{border:1px solid #e4e4e2;border-radius:16px;background:transparent}" +
    ".composer:focus-within{border-color:#0a62d0}" +
    ".tools{display:flex;align-items:center;gap:4px;padding:2px 4px 4px}" +
    ".tools button{display:inline-flex;align-items:center;gap:6px;height:44px;min-width:44px;padding:0 12px;" +
    "border-radius:12px;font-size:14px;font-weight:600;color:#0a62d0;background:transparent}" +
    ".tools button:hover{background:#eef3fb}" +
    ".tools .dictate{touch-action:none;-webkit-user-select:none;user-select:none;-webkit-touch-callout:none}" +
    ".tools .dictate.on{color:#fff;background:#c4321c;animation:ring 1.2s ease-out infinite}" +
    "@keyframes ring{from{box-shadow:0 0 0 0 rgba(196,50,28,.55)}to{box-shadow:0 0 0 12px rgba(196,50,28,0)}}" +
    "@media (prefers-reduced-motion:reduce){.tools .dictate.on{animation:none;box-shadow:0 0 0 4px rgba(196,50,28,.35)}}" +
    "svg{flex:none;width:20px;height:20px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;" +
    "stroke-linejoin:round}.word{white-space:nowrap}" +
    "button:disabled{opacity:.35;cursor:default}" +
    ".set-aside{margin-top:12px;padding-top:12px;border-top:1px solid #e4e4e2}" +
    ".set-aside .row{margin:0 0 8px}.count{flex:1;padding-left:6px;font-size:14px;font-weight:600}" +
    "ol{list-style:none;margin:0;padding:0}li{margin-top:8px;padding:8px;border-radius:12px;background:#f4f4f2}" +
    "li textarea{min-height:24px;padding:2px 0;font-size:15px;overflow:hidden}" +
    ".label{display:block;font-size:12px;color:#6e6e73;overflow-wrap:anywhere}" +
    ".drop{height:30px;padding:0 12px;font-size:13px}a{font-size:13px;color:#0a62d0}" +
    "li .row{margin-top:4px}" +
    ".failed{color:#c4321c}" +
    "ul.joined{display:grid;gap:6px;list-style:none;margin:0;padding:0 6px 6px;font-size:13px;color:#6e6e73}" +
    "ul.joined:empty{display:none}" +
    ".joined li{display:flex;align-items:center;gap:8px;margin:0;padding:6px;border-radius:12px;background:#f4f4f2}" +
    ".joined .thumb,.joined .icon{flex:none;width:44px;height:44px;border-radius:8px}" +
    ".joined .icon{display:flex;align-items:center;justify-content:center;background:#e4e4e2;font-size:11px;font-weight:600}" +
    ".joined .name{flex:1;min-width:0;color:#1d1d1f;overflow-wrap:anywhere}" +
    ".unjoin,.rejoin{height:28px;padding:0 8px;font-size:13px;font-weight:500;color:#0a62d0;background:transparent}" +
    "@media (pointer:fine){.snap{display:none}}" +
    ".done{padding:8px 6px 0}.done-head{margin:0 0 4px;font-size:17px;font-weight:600}" +
    ".done-head.failed{color:#c4321c}" +
    "@media (max-width:520px){.sheet{left:8px;right:8px;bottom:8px;width:auto;max-width:none;" +
    "padding-bottom:max(12px,env(safe-area-inset-bottom))}textarea{min-height:150px}li textarea{min-height:24px}}" +
    "@media (prefers-color-scheme:dark){.pill{color:#1d1d1f;background:rgba(242,242,243,.8)}" +
    ".sheet{background:#1c1c1f;color:#f2f2f3;box-shadow:0 14px 44px rgba(0,0,0,.5),0 0 0 1px rgba(255,255,255,.08)}" +
    "textarea::placeholder{color:#6a6a70}.say,.label,.shot{color:#9a9aa1}.send{color:#0b0b0c;background:#5aa7ff}" +
    ".about{border-color:#2c2c30;background:#26262a}.shot input{accent-color:#5aa7ff}.composer{border-color:#2c2c30}" +
    ".composer:focus-within{border-color:#5aa7ff}.tools button{color:#5aa7ff}.tools button:hover{background:#24262c}" +
    ".tools .dictate.on{color:#0b0b0c;background:#ff8a75}ul.joined{color:#9a9aa1}" +
    ".aside,.drop{color:#5aa7ff;background:#24262c}li{background:#26262a}.set-aside{border-color:#2c2c30}a{color:#5aa7ff}" +
    ".failed,.done-head.failed{color:#ff8a75}.joined li{background:#26262a}" +
    ".joined .icon{background:#2c2c30}.joined .name{color:#f2f2f3}.unjoin,.rejoin{color:#5aa7ff}}" +
    "@media print{.pill,.sheet{display:none!important}}";

  var host = document.createElement("div");
  var root = host.attachShadow({ mode: "open" });
  try {
    var sheet = new CSSStyleSheet();
    sheet.replaceSync(css);  // a constructed sheet passes a page's style-src policy
    root.adoptedStyleSheets = [sheet];
  } catch (e) {
    var style = document.createElement("style");
    style.textContent = css;
    root.appendChild(style);
  }

  var pill = make("button", "pill", "Note");
  var panel = make("div", "sheet");
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Observation");
  panel.hidden = true;
  var form = make("div");
  var box = make("textarea");
  box.placeholder = "An observation…";
  box.maxLength = 4000;
  box.setAttribute("aria-label", "Observation");
  var shot = make("label", "shot");  // off each time: a capture goes only when asked for
  var shoot = make("input");
  shoot.setAttribute("type", "checkbox");
  shot.append(shoot, make("span", "", "Attach a capture of the page"));
  var names = (me.getAttribute("data-projects") || "").split(",").filter(Boolean);
  var about = make("select", "about");
  about.setAttribute("aria-label", "Project");
  about.append(option("", "No project"));
  names.forEach(function (name) { about.append(option(name, name)); });
  about.value = names.indexOf(store.project) >= 0 ? store.project : "";
  about.addEventListener("change", function () {
    store.project = about.value;
    store.id = "";  // another project is another note, not a retry of the last
    keep();
  });
  var row = make("div", "row");
  var say = make("span", "say");
  say.setAttribute("aria-live", "polite");
  var aside = make("button", "aside", "Set aside");
  var send = make("button", "send", "Send now");
  var setAsideList = make("div", "set-aside");
  var head = make("div", "row");
  var count = make("span", "count");
  var sendAll = make("button", "send", "Send all");
  var list = make("ol");
  var done = make("div", "done");
  var doneHead = make("p", "done-head");
  var gone = make("ol");
  var shut = make("button", "aside", "Close");
  var doneRow = make("div", "row");
  doneRow.append(shut);
  done.append(doneHead, gone, doneRow);
  done.hidden = true;
  row.append(say, aside, send);
  head.append(count, sendAll);
  setAsideList.append(head, list);
  form.append(box);
  if (names.length) form.append(about);
  form.append(shot, row, setAsideList);
  panel.append(form, done);
  root.append(pill, panel);

  var busy = false;
  var tell = teller(say);
  var hearing = 0;  // recordings being made or written out, and files on their way, on this page: nothing is sent meanwhile
  var hooks = [];  // ship's answer boxes and grilling rounds on this page: each redraws itself from the store
  var voices = [];  // every composer on the page: its recording button, its files
  var grown = [];  // every box that grows with its text
  var composed = composer({
    area: box,
    tell: tell,
    voices: {
      list: function () { return store.voices; },
      add: function (voice) {
        store.voices.push(voice);
        store.id = "";  // the note with its recording is another note than without
        keep();
      },
      drop: function (id) {
        store.voices = store.voices.filter(function (voice) { return voice.id !== id; });
        store.id = "";
        keep();
      }
    },
    files: {
      list: function () { return store.files; },
      add: function (file) {
        store.files.push(file);
        store.id = "";  // the note with its file is another note than without
        keep();
      },
      drop: function (id) {
        store.files = store.files.filter(function (file) { return file.id !== id; });
        store.id = "";
        keep();
      }
    }
  });
  growing(box);

  pill.addEventListener("click", open);
  send.addEventListener("click", submit);
  aside.addEventListener("click", function () {
    var text = box.value.trim();
    if (busy || hearing || !(text || store.files.length)) return;
    var entry = { slot: "note:" + newId(), label: location.pathname, page: location.href, text: text, voices: store.voices,
                  files: store.files };
    if (about.value) entry.project = about.value;
    if (store.stack.length >= MOST) return tell(full());
    if (!shoot.checked) return setAside(entry, "Set aside");
    busy = true;
    ready();
    tell("Capturing the page…");
    drawn().then(function (canvas) {
      busy = false;
      if (hold(entry.slot, canvas)) {
        entry.pictured = true;
        return setAside(entry, "Set aside with the capture");
      }
      warn("No room left in this browser to keep the capture: send the stack, or this note now");
      ready();
    }, function (error) {
      busy = false;
      entry.unpictured = reason(error);
      setAside(entry, "Set aside without the capture (" + entry.unpictured + ")", true);
    });
  });
  shoot.addEventListener("change", function () {
    store.id = "";  // the note with its capture is another note than without
    keep();
    ready();
  });
  sendAll.addEventListener("click", submitAll);
  shut.addEventListener("click", close);
  box.addEventListener("input", function () {
    store.text = box.value;
    store.id = "";
    keep();
    say.textContent = "";
    ready();
  });
  box.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) submit();
  });
  panel.addEventListener("keydown", function (event) {
    if (event.key === "Escape") close();
  });
  document.addEventListener("pointerdown", function (event) {
    if (!panel.hidden && event.composedPath().indexOf(host) < 0) close();
  }, true);
  window.addEventListener("storage", function (event) {
    if (event.key !== key || busy) return;  // another tab changed the stack: show it here too
    store = load();
    redraw();
  });
  if (window.visualViewport) {
    visualViewport.addEventListener("resize", lift);
    visualViewport.addEventListener("scroll", lift);
  }

  function open() {
    box.value = store.text || "";
    say.textContent = "";
    form.hidden = false;
    done.hidden = true;
    pill.hidden = true;
    panel.hidden = false;
    growAll();
    ready();
    lift();
    box.focus();
  }

  function close() {
    panel.hidden = true;
    pill.hidden = false;
  }

  function ready() {
    box.readOnly = busy;  // what is typed during a send would be lost when it succeeds
    send.disabled = busy || hearing > 0 || !(box.value.trim() || store.voices.length || store.files.length);
    aside.disabled = busy || hearing > 0 || !(box.value.trim() || store.files.length);
    shoot.disabled = busy;
    sendAll.disabled = busy;
    var areas = list.querySelectorAll("textarea");
    for (var i = 0; i < areas.length; i++) areas[i].readOnly = busy || areas[i].hasAttribute("data-fixed");
    hooks.forEach(function (hook) { hook.ready(); });
    voices.forEach(function (control) { control.ready(); });
  }

  function lift() {
    var view = window.visualViewport;
    var hidden = view ? Math.max(0, innerHeight - view.height - view.offsetTop) : 0;
    panel.style.transform = hidden ? "translateY(-" + hidden + "px)" : "";
  }


  function redraw() {
    var n = store.stack.length;
    pill.textContent = n ? "Note · " + n : "Note";
    pill.className = n ? "pill held" : "pill";
    setAsideList.hidden = !n;
    count.textContent = "Set aside · " + n;
    list.replaceChildren.apply(list, store.stack.map(item));
    hooks.forEach(function (hook) { hook.draw(); });
    growAll();
    voices.forEach(function (control) { control.draw(); });
    ready();
  }

  function fit() {  // each entry as tall as its text, once the sheet is open to measure it
    each(list.querySelectorAll("textarea"), grow);
  }

  function grow(area) {
    area.style.height = "auto";
    var wanted = area.scrollHeight + area.offsetHeight - area.clientHeight;  // the text and the border
    if (!area.scrollHeight) return;
    var most = Math.round(innerHeight * 0.6);
    area.style.height = Math.min(wanted, most) + "px";
    area.style.overflowY = wanted > most ? "auto" : "hidden";
  }

  function growing(area) {  // a box that stays on the page: it follows what is typed, said, or put there
    grown.push(area);
    area.addEventListener("input", function () { grow(area); });
    grow(area);
  }

  function growAll() {
    grown.forEach(grow);
    fit();
  }

  function item(entry) {
    var li = make("li");
    var area = make("textarea");
    area.value = entry.text;
    area.rows = 1;
    area.maxLength = 4000;
    area.setAttribute("aria-label", entry.label);
    var line = make("div", "row");
    var drop = make("button", "drop", "Remove");
    drop.addEventListener("click", function () {
      if (busy) return;
      remove(entry.slot);
    });
    if (entry.grilling) {  // a round is edited on its own page
      area.setAttribute("data-fixed", "");
      var edit = make("a", "", "Edit");
      edit.href = entry.page;
      line.append(edit);
    } else {
      area.addEventListener("input", function () {
        entry.text = area.value;
        changed(entry);
        fit();
      });
    }
    line.append(drop);
    var said = entry.project ? " · " + entry.project : "";
    said += entry.voices && entry.voices.length ? " · " + spokenSaid(entry.voices.length) : "";
    said += entry.files && entry.files.length ? " · " + filesSaid(entry.files.length) : "";
    said += entry.pictured ? " · capture attached" : entry.unpictured ? " · without the capture" : "";
    li.append(make("span", "label", entry.label + said), area, line);
    return li;
  }

  function setAside(entry, words, failed) {
    if (!put(entry)) return;
    store.text = store.id = "";
    store.voices = [];
    store.files = [];
    box.value = "";
    grow(box);
    shoot.checked = false;
    composed.draw();
    noProject();
    if (failed) warn(words);
    else tell(words);
    keep();
    ready();
  }

  function noProject() {
    about.value = store.project = "";
    keep();
  }

  function option(value, label) {
    var choice = make("option", "", label);
    choice.value = value;
    choice.setAttribute("value", value);
    return choice;
  }

  function warn(words) {
    if (panel.hidden) open();
    tell(words, true);
  }

  function find(slot) {
    return store.stack.filter(function (entry) { return entry.slot === slot; })[0];
  }

  function put(entry) {
    var held = find(entry.slot);
    if (!held && store.stack.length >= MOST) {
      say.textContent = full();
      return false;
    }
    if (held) store.stack[store.stack.indexOf(held)] = entry;
    else store.stack.push(entry);
    changed(entry);
    redraw();
    return true;
  }

  function full() {
    return "The stack is full (" + MOST + ")";
  }

  function remove(slot) {
    store.stack = store.stack.filter(function (entry) { return entry.slot !== slot; });
    release(slot);
    store.batch = "";
    keep();
    redraw();
  }

  function changed(entry) {
    entry.id = "";  // a note that changed is a new note, and so is the stack holding it
    store.batch = "";
    keep();
  }

  function payload(entry) {
    var fields = entry.answer ? { answer: entry.answer, text: entry.text.trim() }
      : entry.grilling ? { grilling: { slug: entry.grilling.slug, answers: answers(entry) } }
      : { page: entry.page, text: entry.text.trim() };
    if (entry.project) fields.project = entry.project;
    if (entry.pictured) {
      var image = held(entry.slot);
      if (image) fields.capture = image;
      else fields.capture_failed = "the capture is no longer in this browser";
    } else if (entry.unpictured) {
      fields.capture_failed = entry.unpictured;
    }
    return enclose(spoke(fields, entry.voices), entry.files);
  }

  function spoke(fields, said) {
    if (said && said.length) fields.voices = said.map(function (voice) {
      return voice.failed ? { id: voice.id, failed: voice.failed } : { id: voice.id };
    });
    return fields;
  }

  function enclose(fields, files) {
    if (files && files.length) fields.attachments = files.map(function (file) { return { id: file.id, name: file.name }; });
    return fields;
  }

  function answers(entry) {
    var given = entry.grilling.answers;
    return Object.keys(given).map(Number).sort(function (a, b) { return a - b; })
      .map(function (n) { return { n: n, text: given[n].trim() }; });
  }


  function post(fields) {
    fields.app = app;
    fields.device = navigator.userAgent;
    return fetch(endpoint, {
      method: "POST",
      mode: "cors",
      credentials: "omit",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields)
    }).then(function (response) {
      return response.json().then(function (body) { return { status: response.status, body: body }; },
                                  function () { return { status: response.status, body: {} }; });
    }, function () { return { status: 0, body: {} }; });
  }

  function why(status) {
    return status === 429 ? "Too many notes, later"
      : status === 413 ? "Too heavy to go: remove a note from the stack"
      : status === 503 ? "Not passed on yet. Try again?" : "Not sent. Try again?";
  }

  function go(fields, tell, sent) {
    if (busy) return;
    busy = true;
    ready();
    tell("Sending…");
    Promise.resolve(fields).then(post).then(function (reply) {
      busy = false;
      if (reply.status === 202) sent(reply.body);
      else tell(why(reply.status), true);
      ready();
    });
  }

  function teller(element) {
    return function (words, failed) {
      element.textContent = words;
      element.className = failed ? "say failed" : "say";
    };
  }

  function submit() {
    var text = box.value.trim();
    if (busy || hearing || !(text || store.voices.length || store.files.length)) return;
    if (!store.id || store.text !== box.value) {  // another tab's draft never lends this one its id
      store.text = box.value;
      store.id = newId();
    }
    keep();
    var fields = enclose(spoke({ page: location.href, text: text, request_id: store.id }, store.voices), store.files);
    if (about.value) fields.project = about.value;
    var pictured = shoot.checked, said = store.voices.length, filed = store.files.length;
    go(pictured ? capture(fields) : fields, tell, function (reply) {
      store.text = store.id = "";
      store.voices = [];
      store.files = [];
      keep();
      box.value = "";
      grow(box);
      shoot.checked = false;
      composed.draw();
      noProject();
      var carried = (said ? [said > 1 ? "the voice notes" : "the voice note"] : [])
        .concat(filed ? [filed > 1 ? "the " + filed + " attachments" : "the attachment"] : []);
      var words = "Sent to firstmate" + (carried.length ? " with " + carried.join(" and ") : "");
      var lost = missing(reply);
      finish(words + (!pictured ? "" : lost[1] || !fields.capture ? " without the capture" : " with the capture"),
             [text || (said ? "(voice note)" : "(attachment)")], lost);
    });
  }

  function submitAll() {
    if (busy || hearing || !store.stack.length) return;
    if (store.stack.some(function (entry) { return !entry.grilling && !entry.text.trim() && !(entry.files && entry.files.length); })) {
      say.textContent = "A note in the stack is empty";
      return;
    }
    if (!store.batch) store.batch = newId();
    keep();
    var stack = store.stack.slice();
    go({ notes: stack.map(payload), request_id: store.batch }, tell, function (reply) {
      var at = Date.now();
      stack.forEach(function (entry) {
        store.sent[entry.slot] = { at: at, text: told(entry) };
        delete store.boxes[entry.slot];  // what was put aside is what went
        release(entry.slot);
      });
      store.stack = [];
      store.batch = "";
      keep();
      redraw();
      var n = (reply.captures || []).length, lost = missing(reply), short = Object.keys(lost).length;
      var words = !n ? "" : short ? ", without " + short + " capture" + (short > 1 ? "s" : "") + " of " + n
        : n > 1 ? " with " + n + " captures" : " with the capture";
      finish("Stack sent to firstmate" + words, stack.map(told), lost);
    });
  }

  function told(entry) {
    var n = entry.files ? entry.files.length : 0;
    return entry.text + (n ? (entry.text ? "\n" : "") + "+ " + filesSaid(n) : "");
  }

  function missing(reply) {
    var lost = {};
    (reply.captures || []).forEach(function (shot) { if (shot.failed) lost[shot.n] = shot.failed; });
    return lost;
  }

  function finish(words, texts, lost) {
    say.textContent = "";
    doneHead.textContent = words + " · " + clock(Date.now());
    doneHead.className = Object.keys(lost).length ? "done-head failed" : "done-head";
    gone.replaceChildren.apply(gone, texts.map(function (text, i) {
      var li = make("li", "", text);
      if (lost[i + 1]) li.append(make("span", "label failed", "Without the capture: " + lost[i + 1]));
      return li;
    }));
    form.hidden = true;
    done.hidden = false;
  }

  function clock(at) {
    var time = new Date(at);
    return [time.getHours(), time.getMinutes()].map(function (n) { return (n < 10 ? "0" : "") + n; }).join(":");
  }


  var LONGEST_CAPTURE = 3 * 1024 * 1024;  // bytes, as the service takes them
  var WIDEST = 1600;  // pixels on the capture's longer side
  var JPEG = "data:image/jpeg;base64,";
  var QUALITIES = [0.8, 0.5, 0.3];
  var ROOM = 256 * 1024;  // characters a full stack's words need

  function drawn() {
    return capturer().then(function (html2canvas) {
      var width = document.documentElement.clientWidth || innerWidth, height = innerHeight;
      return html2canvas(document.documentElement, {
        x: scrollX, y: scrollY, width: width, height: height, logging: false,
        scale: Math.min(window.devicePixelRatio || 1, WIDEST / Math.max(width, height)),
        ignoreElements: function (element) { return element === host; },
        onclone: folded
      });
    });
  }

  function folded(copy) {
    each(copy.querySelectorAll("details"), function (details) {
      if (details.hasAttribute("open")) return;
      each(Array.prototype.slice.call(details.children), function (child) {
        if (child.tagName !== "SUMMARY") child.remove();
      });
    });
  }

  function capture(fields) {
    return drawn().then(function (canvas) {
      var image = canvas.toDataURL("image/jpeg", QUALITIES[0]);
      if (image.length * 3 / 4 > LONGEST_CAPTURE) throw new Error("capture too heavy");
      fields.capture = image;
    }).catch(function (error) {
      fields.capture_failed = reason(error);
    }).then(function () { return fields; });
  }

  function reason(error) {
    return String((error && error.message) || error);
  }

  function heldAt(slot) {
    return key + ":capture:" + slot;
  }

  function hold(slot, canvas) {
    return QUALITIES.some(function (quality) {
      var image = canvas.toDataURL("image/jpeg", quality);
      if (image.indexOf(JPEG) !== 0) return false;
      var bytes = atob(image.slice(JPEG.length));
      if (bytes.length > LONGEST_CAPTURE) return false;
      try {
        localStorage.setItem(heldAt(slot), bytes);
        localStorage.setItem(key + ":room", new Array(ROOM + 1).join(" "));
        localStorage.removeItem(key + ":room");
        if (localStorage.getItem(heldAt(slot)) === bytes) return true;
      } catch (e) { /* full, or no storage here: a poorer one may fit */ }
      release(slot);
      return false;
    });
  }

  function held(slot) {
    try {
      var bytes = localStorage.getItem(heldAt(slot));
      return bytes ? JPEG + btoa(bytes) : null;
    } catch (e) {
      return null;
    }
  }

  function release(slot) {
    try {
      localStorage.removeItem(heldAt(slot));
    } catch (e) { /* no storage here: nothing was kept */ }
  }

  function capturer() {
    if (typeof window.html2canvas === "function") return Promise.resolve(window.html2canvas);
    return new Promise(function (resolve, reject) {
      var script = document.createElement("script");
      script.src = new URL("/html2canvas-pro.min.js", me.getAttribute("data-endpoint") || me.src).href;
      script.onload = function () {
        if (typeof window.html2canvas === "function") resolve(window.html2canvas);
        else reject(new Error("html2canvas-pro did not install"));
      };
      script.onerror = function () { reject(new Error("html2canvas-pro could not be loaded")); };
      document.head.appendChild(script);
    });
  }


  var LONGEST_VOICE = 10 * 1024 * 1024;  // bytes, as the service takes them
  var LONGEST_SPOKEN = 300;  // seconds: five minutes
  var HOLD = 400;  // milliseconds: a press released sooner is a tap, which records until the next press

  function composer(spec) {
    var area = spec.area, mine = spec.mine || function () { return true; };
    var frame = make("div", "composer");
    area.before(frame);
    frame.append(area);
    var tools = make("div", "tools");
    var record = tool("dictate", "mic", "Record", "Record a voice note");
    var pick = tool("join", "clip", "Attach", "Attach a file");
    var snap = tool("join snap", "camera", "Photo", "Take a photo");
    var heard = picker("audio/*"), input = picker(), camera = picker("image/*");
    heard.setAttribute("capture", "");  // the phone's recorder, when one answers; else its files
    camera.setAttribute("capture", "environment");
    var shown = make("ul", "joined");
    shown.setAttribute("aria-live", "polite");
    tools.append(record, pick, snap, heard, input, camera);
    frame.append(tools, shown);
    var recorder = null, since = 0, again = null;  // `again`: a recording the service did not answer for
    var pressed = 0, holder = null;  // when the press now held went down, and the pointer holding it
    var handedBack = false;  // the phone's recorder handed back a recording sent before: its files, next
    var going = [];  // files on their way, or that did not go: {id, name, size, file, loaded, failed}

    record.addEventListener("pointerdown", function (event) {
      if (!inPage() || event.button) return;
      event.preventDefault();
      holder = event.pointerId;
      press(Date.now());
    });
    window.addEventListener("pointerup", released);
    window.addEventListener("pointercancel", released);
    record.addEventListener("contextmenu", function (event) { if (inPage()) event.preventDefault(); });
    record.addEventListener("click", function (event) {
      if (!(inPage() && event.detail)) press(0);
    });

    function press(at) {
      if (recorder) return recorder.stop();
      if (busy || hearing) return;
      if (again) return listen(again.blob, again.id);
      pressed = at;
      start();
    }

    function inPage() {  // the page records itself; else the phone's recorder
      return !!window.isSecureContext;
    }

    function released(event) {
      if (!pressed || event.pointerId !== holder) return;
      var held = Date.now() - pressed;
      pressed = 0;
      if (recorder && held >= HOLD) return recorder.stop();
      if (recorder) spec.tell("Recording… press again to stop");
    }

    function start() {
      wake();
      if (inPage() && navigator.mediaDevices && navigator.mediaDevices.getUserMedia &&
          typeof window.MediaRecorder === "function") return capture();
      if (inPage()) return spec.tell("This browser cannot record in the page", true);
      if (handedBack) heard.removeAttribute("capture");  // the files, where the new recording is
      else heard.setAttribute("capture", "");
      heard.click();
    }
    heard.addEventListener("change", function () {
      var file = heard.files && heard.files[0];
      heard.value = "";  // the next recording is another file, even under the same name
      if (file) picked(file);
    });
    pick.addEventListener("click", function () { if (!busy) input.click(); });
    snap.addEventListener("click", function () { if (!busy) camera.click(); });
    [input, camera].forEach(function (from) {
      from.addEventListener("change", function () {
        take(from.files);
        from.value = "";  // the same file may be picked again
      });
    });
    area.addEventListener("paste", function (event) {
      var files = carried(event.clipboardData);
      if (!files.length) return;  // words pasted stay words
      event.preventDefault();
      take(files);
    });
    area.addEventListener("dragover", function (event) {
      if (carriesFiles(event.dataTransfer)) event.preventDefault();
    });
    area.addEventListener("drop", function (event) {
      if (!carriesFiles(event.dataTransfer)) return;  // dragged words drop as words
      event.preventDefault();  // a file dropped in the box must not replace the page
      take(carried(event.dataTransfer));
    });

    function tool(name, icon, label, said) {
      var button = make("button", name);
      button.type = "button";
      button.setAttribute("aria-label", said);
      var svg = drawn(icon);
      button.icon = svg.path;
      button.append(svg, make("span", "word", label));
      return button;
    }

    function drawn(icon) {
      var svg = document.createElementNS(SVG, "svg");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("aria-hidden", "true");
      var path = document.createElementNS(SVG, "path");
      path.setAttribute("d", ICONS[icon]);
      svg.appendChild(path);
      svg.path = path;
      return svg;
    }

    function picker(accept) {
      var element = make("input");
      element.setAttribute("type", "file");
      if (accept) element.setAttribute("accept", accept);
      else element.setAttribute("multiple", "");
      element.hidden = true;
      return element;
    }


    function capture() {
      hearing++;
      ready();
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
        var chunks = [];
        recorder = new MediaRecorder(stream);
        recorder.addEventListener("dataavailable", function (event) { if (event.data && event.data.size) chunks.push(event.data); });
        recorder.addEventListener("stop", function () {
          var type = recorder.mimeType || "audio/webm";
          stream.getTracks().forEach(function (track) { track.stop(); });
          recorder = null;
          hearing--;
          listen(new Blob(chunks, { type: type }), newId());
        });
        recorder.start();
        since = Date.now();
        spec.tell(pressed ? "Recording… release to stop" : "Recording… press again to stop");
        tick();
      }, function (error) {
        hearing--;
        pressed = 0;
        var name = (error && error.name) || String(error);
        spec.tell(name === "NotAllowedError"
          ? "Microphone refused: allow it for this page in the browser's site settings, then press again"
          : "Microphone unavailable (" + name + ")", true);
        draw();
        ready();
      });
    }

    function tick() {
      if (!recorder) return;
      if (Date.now() - since >= LONGEST_SPOKEN * 1000) return recorder.stop();
      draw();
      ready();
      setTimeout(tick, 500);
    }

    function picked(file) {
      if (file.size > LONGEST_VOICE) return spec.tell("Voice note too heavy: 10 MB at most", true);
      hearing++;
      ready();
      measure(file).then(function (seconds) {
        hearing--;
        if (seconds > LONGEST_SPOKEN + 1) {
          spec.tell("Voice note too long: 5 minutes at most", true);
          return ready();
        }
        listen(file, newId());
      });
    }

    function listen(blob, id) {
      again = null;
      hearing++;
      draw();
      ready();
      spec.tell("Transcribing the voice note…");
      var waiting = true;
      setTimeout(function () {
        if (waiting) spec.tell("Transcribing the voice note… Whisper is waking up, this can take a few minutes");
      }, 20000);
      fetch(listener + "?id=" + id, {
        method: "POST",
        mode: "cors",
        credentials: "omit",
        headers: { "Content-Type": blob.type || "application/octet-stream" },
        body: blob
      }).then(function (response) {
        return response.json().then(function (body) { return { status: response.status, body: body }; },
                                    function () { return { status: response.status, body: {} }; });
      }, function () { return { status: 0, body: {} }; }).then(function (reply) {
        waiting = false;
        hearing--;
        if (reply.status === 200 && reply.body && reply.body.voice) {
          handedBack = false;
          transcribed(reply.body);
        } else if (reply.status === 409) {  // nothing joins the box: what it already says stays as it is
          handedBack = true;
          var at = reply.body && reply.body.recorded ? " from " + clock(reply.body.recorded * 1000) : "";
          spec.tell("The phone's recorder handed back the voice note" + at + ", not the new one: " +
                    "pick the new recording from the phone's files", true);
        } else if (!reply.status || reply.status >= 500) {
          again = { blob: blob, id: id };
          spec.tell("Voice note not sent. Try again?", true);
        } else {
          spec.tell(reply.status === 429 ? "Too many voice notes, later"
            : reply.status === 413 ? "Voice note too heavy: 10 MB at most" : "This is not an audio recording", true);
        }
        draw();
        ready();
      });
    }

    function transcribed(reply) {
      var voice = { id: reply.voice };
      if (reply.failed) voice.failed = reply.failed;
      spec.voices.add(voice);
      var cut = false;
      if (reply.text) {
        var before = area.value.replace(/\s+$/, "");
        var text = (before ? before + "\n" : "") + reply.text;
        cut = text.length > 4000;
        area.value = text.slice(0, 4000);
        area.dispatchEvent(new Event("input", { bubbles: true }));
      }
      if (reply.failed) spec.tell("No transcript (" + reply.failed + "): the voice note still goes with the note", true);
      else if (cut) spec.tell("Transcript cut at 4000 characters: the whole voice note goes with the note");
      else spec.tell("Voice note transcribed: read it over before sending");
    }


    function take(files) {
      if (busy) return;
      var refusals = [];
      each(files, function (file) {
        var name = file.name || "image";
        if (spec.files.list().length + waiting() >= MOST_FILES) refusals.push(name + ": " + MOST_FILES + " attachments at most per note");
        else if (!file.size) refusals.push(name + ": empty, or it is a folder");
        else if (file.size > LONGEST_FILE) refusals.push(name + ": too heavy, " + LONGEST_FILE / 1048576 + " MB at most per file");
        else send({ id: newId(), name: name, size: file.size, file: file, loaded: 0 });
      });
      if (refusals.length) spec.tell(refusals.join(" · "), true);
    }

    function waiting() {
      return going.filter(function (up) { return !up.failed; }).length;
    }

    function send(up) {
      up.failed = "";
      up.loaded = 0;
      if (going.indexOf(up) < 0) going.push(up);
      if (!(up.id in thumbs)) {
        thumbs[up.id] = null;
        thumbnail(up.file).then(function (canvas) {
          thumbs[up.id] = canvas;
          draw();
        });
      }
      hearing++;
      draw();
      ready();
      var request = up.request = new XMLHttpRequest();
      request.open("POST", attacher + "?id=" + up.id + "&name=" + encodeURIComponent(up.name));
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.upload.addEventListener("progress", function (event) {
        if (!event.lengthComputable) return;
        up.loaded = event.loaded / event.total;
        draw();
      });
      request.addEventListener("load", function () { sent(up, request.status, request.responseText); });
      request.addEventListener("error", function () { sent(up, 0, ""); });
      request.send(up.file);
    }

    function sent(up, status, text) {
      if (up.request === null) return;  // taken off on its way
      up.request = null;
      hearing--;
      var body = {};
      try { body = JSON.parse(text) || {}; } catch (e) { /* its own name is still known */ }
      if (status === 200 && body.attachment === up.id) {
        going.splice(going.indexOf(up), 1);
        spec.files.add({ id: up.id, name: body.name || up.name, size: up.size });
      } else {
        up.failed = status === 413 ? "too heavy, " + LONGEST_FILE / 1048576 + " MB at most"
          : status === 429 ? "too many files this hour, later"
          : status === 507 ? "no room to keep it on the server" : "not sent";
        up.again = !status || (status >= 500 && status !== 507);
      }
      draw();
      ready();
    }


    function draw() {
      var spoken = spec.voices.list().filter(mine);
      label(record, recorder ? "Stop · " + minutes(Date.now() - since) : again ? "Send again"
        : handedBack ? "Pick" : "Record");
      record.setAttribute("aria-label", recorder ? "Stop recording" : again ? "Send the voice note again"
        : handedBack ? "Pick the new recording from the phone's files" : "Record a voice note");
      record.icon.setAttribute("d", ICONS[recorder ? "stop" : "mic"]);
      record.className = recorder ? "dictate on" : "dictate";
      if (inPage()) record.setAttribute("title", "Press and hold to record");
      shown.replaceChildren.apply(shown, spoken.map(function (voice, i) {
        var li = row(voice, spoken.length > 1 ? "Voice note " + (i + 1) : "Voice note",
                     voice.failed ? "not transcribed" : "transcribed", "Remove the voice note", function () {
          spec.voices.drop(voice.id);
          spec.tell("");
        });
        li.className = "voiced";
        return li;
      }).concat(spec.files.list().filter(mine).map(function (file) {
        return row(file, file.name, sizeSaid(file.size), "Remove " + file.name, function () {
          spec.files.drop(file.id);
          spec.tell("");
        });
      })).concat(going.map(function (up) {
        var li = row(up, up.name, up.failed ? "✗ " + up.failed : Math.floor(100 * up.loaded) + "%", "Remove " + up.name,
                     function () {
          if (up.request) {
            up.request.abort();
            up.request = null;
            hearing--;
          }
          going.splice(going.indexOf(up), 1);
        });
        if (up.failed) li.className = "failed";
        if (up.failed && up.again) {
          var retry = make("button", "rejoin", "Try again");
          retry.type = "button";
          retry.addEventListener("click", function () { if (!busy && !up.request) send(up); });
          li.append(retry);
        }
        return li;
      })));
      allow();
    }

    function label(button, text) {
      button.querySelector(".word").textContent = text;
    }

    function allow() {
      record.disabled = !recorder && (busy || hearing > 0);
      pick.disabled = snap.disabled = busy;
      each(shown.querySelectorAll("button"), function (button) { button.disabled = busy; });
    }

    function row(held, name, said, removing, remove) {
      var li = make("li");
      var icon = held.size === undefined ? make("span", "icon") : thumbs[held.id] || make("span", "icon", kind(held.name));
      if (held.size === undefined) icon.append(drawn("mic"));
      li.append(icon, make("span", "name", name), make("span", "size", said));
      var drop = make("button", "unjoin", "Remove");
      drop.type = "button";
      drop.setAttribute("aria-label", removing);
      drop.addEventListener("click", function () {
        if (busy) return;
        remove();
        draw();
        ready();
      });
      li.append(drop);
      return li;
    }

    var control = {
      element: frame,
      draw: draw,
      ready: allow
    };
    voices.push(control);
    draw();
    return control;
  }

  function wake() {
    fetch(waker, { method: "POST", mode: "cors", credentials: "omit" }).catch(function () { /* it wakes on the recording then */ });
  }

  function spokenSaid(n) {
    return n > 1 ? n + " voice notes attached" : "voice note attached";
  }

  function filesSaid(n) {
    return n + (n > 1 ? " attachments" : " attachment");
  }

  function minutes(ms) {
    var s = Math.floor(ms / 1000);
    return Math.floor(s / 60) + ":" + (s % 60 < 10 ? "0" : "") + (s % 60);
  }

  function measure(file) {
    return new Promise(function (resolve) {
      try {
        var audio = document.createElement("audio"), url = URL.createObjectURL(file);
        var done = function (seconds) {
          URL.revokeObjectURL(url);
          resolve(seconds);
        };
        audio.preload = "metadata";
        audio.addEventListener("loadedmetadata", function () { done(isFinite(audio.duration) ? audio.duration : null); });
        audio.addEventListener("error", function () { done(null); });
        setTimeout(function () { done(null); }, 3000);
        audio.src = url;
      } catch (e) {
        resolve(null);
      }
    });
  }

  function carriesFiles(transfer) {
    var types = transfer && transfer.types;
    return !!types && Array.prototype.indexOf.call(types, "Files") >= 0;
  }

  function carried(transfer) {
    if (!transfer) return [];
    if (transfer.files && transfer.files.length) return Array.prototype.slice.call(transfer.files);
    return Array.prototype.slice.call(transfer.items || []).filter(function (item) { return item.kind === "file"; })
      .map(function (item) { return item.getAsFile(); }).filter(Boolean);
  }

  function thumbnail(file) {
    if (!/^image\//.test(file.type || "") || typeof createImageBitmap !== "function") return Promise.resolve(null);
    return createImageBitmap(file).then(function (bitmap) {
      var side = Math.min(bitmap.width, bitmap.height), canvas = make("canvas", "thumb");
      canvas.width = canvas.height = THUMB;
      canvas.setAttribute("aria-hidden", "true");
      canvas.getContext("2d").drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side,
                                        0, 0, THUMB, THUMB);
      if (bitmap.close) bitmap.close();
      return canvas;
    }).catch(function () { return null; });
  }

  function kind(name) {
    var dot = name.lastIndexOf(".");
    return dot > 0 && name.length - dot <= 6 ? name.slice(dot + 1).toUpperCase() : "File";
  }

  function sizeSaid(bytes) {
    return bytes < 1048576 ? Math.max(1, Math.round(bytes / 1024)) + " KB"
      : (bytes / 1048576).toFixed(1) + " MB";
  }


  each(document.querySelectorAll("[data-ship-answer]"), function (form) {
    var about = { task: form.getAttribute("data-ship-answer") };
    if (form.getAttribute("data-key")) about.key = form.getAttribute("data-key");
    var slot = "answer:" + about.task + ":" + (about.key || "") + ":" + form.getAttribute("data-asked");
    var answered = wire(form, slot, function (said, title, filed) {  // files alone answer too
      return said[0] || filed ? { label: "Answer · " + title, answer: about, text: said[0] || "" } : null;
    });
    each(document.querySelectorAll('[data-ship-drop="' + about.task + '"]'), function (zone) {
      dropping(zone, about.task, answered);
    });
  });

  each(document.querySelectorAll("[data-ship-grilling]"), function (form) {
    var slug = form.getAttribute("data-ship-grilling");
    wire(form, "grilling:" + slug, function (said, title) {
      var given = {};
      Object.keys(said).forEach(function (n) { if (said[n]) given[n] = said[n]; });
      if (!Object.keys(given).length) return null;
      var entry = { label: "Grilling · " + title, grilling: { slug: slug, answers: given } };
      entry.text = answers(entry).map(function (a) { return a.n + ". " + a.text; }).join("\n");
      return entry;
    });
  });


  var FRESH = 2 * 60 * 1000;  // ms a card's answer is told on it, whatever its ship says

  each(document.querySelectorAll("[data-ship-reply]"), function (reply) {
    var about = { task: reply.getAttribute("data-ship-reply") };
    if (reply.getAttribute("data-key")) about.key = reply.getAttribute("data-key");
    var slot = ["reply", about.task, about.key || "", reply.getAttribute("data-asked")].join(":");
    var buttons = reply.querySelectorAll("button[value]"), words = teller(reply.querySelector(".say"));
    var went = make("p", "went"), change = make("button", "change", "Change");
    change.type = "button";
    went.hidden = true;
    reply.append(went);
    reply.hidden = false;

    function shown(given) {
      went.replaceChildren(make("span", "", "Sent to firstmate · " + clock(given.at) + ": "),
                           make("b", "", given.label), change);
      went.hidden = false;
      each(buttons, function (button) { button.hidden = true; });
      words("");
    }

    change.addEventListener("click", function () {
      went.hidden = true;
      each(buttons, function (button) { button.hidden = false; });
    });
    each(buttons, function (button) {
      var choice = button.getAttribute("value");  // what firstmate wrote; the button says its first words
      button.addEventListener("click", function () {
        var draft = store.boxes[slot];
        if (busy) return;
        if (!draft || draft.pick !== choice) store.boxes[slot] = draft = { pick: choice, id: newId() };
        keep();
        go({ answer: about, text: choice, request_id: draft.id }, words, function () {
          delete store.boxes[slot];
          store.sent[slot] = { at: Date.now(), text: choice, label: button.textContent };
          keep();
          shown(store.sent[slot]);
        });
      });
    });
    var given = store.sent[slot];
    if (given && Date.now() - given.at < FRESH) shown(given);
    hooks.push({
      draw: function () {},
      ready: function () { each(buttons, function (button) { button.disabled = busy; }); }
    });
  });

  function ticks(q) {
    return Array.prototype.filter.call(q.querySelectorAll("input"), function (input) {
      return input.getAttribute("type") !== "file";
    });
  }

  function wire(form, slot, compose) {
    var questions = form.querySelectorAll("fieldset");
    var tell = form.querySelector(".say"), later = form.querySelector(".later"), now = form.querySelector(".now");
    var ask = form.querySelector(".ask");
    var title = form.getAttribute("data-title") || "";
    var words = teller(tell);
    var block = form.querySelector(".sent");  // where the answer stands: ship's word on it, then ours
    var again = block && block.querySelector(".again");
    var shownAt = Date.now();  // a send from before this page is ship's to tell, from firstmate's inbox
    form.querySelector(".answer-row").hidden = false;
    each(questions, function (q) { q.removeAttribute("disabled"); });
    if (again) {
      again.hidden = false;
      again.addEventListener("click", reopen);
    }

    function reopen() {
      block.hidden = true;
      ask.hidden = false;
      growAll();
    }

    function went(text, at) {
      if (!block) {
        block = make("div", "sent");
        again = make("button", "again", "Edit and send again");
        again.type = "button";
        again.addEventListener("click", reopen);
        block.append(make("p", "sent-head"), make("p", "sent-text"), again);
        form.prepend(block);
      }
      var reply = block.querySelector(".reply");  // firstmate's reply was to the answer before
      if (reply) reply.remove();
      block.className = "sent";
      block.querySelector(".sent-head").textContent = "Sent to firstmate · " + clock(at);
      block.querySelector(".sent-text").textContent = text;
      block.hidden = again.hidden = false;
      ask.hidden = true;
      shownAt = at;
      words("");
    }

    function read() {
      var given = {};
      each(questions, function (q) {
        var pick = [];
        each(ticks(q), function (input) { if (input.checked) pick.push(input.value); });
        given[q.getAttribute("data-n")] = { pick: pick, note: q.querySelector("textarea").value };
      });
      return given;
    }

    function advised(q) {  // the ticks the page came with, in the order read() finds them
      var ticked = [];
      each(ticks(q), function (input) { if (input.hasAttribute("checked")) ticked.push(input.value); });
      return ticked;
    }

    function show(given) {
      each(questions, function (q) {
        var kept = given[q.getAttribute("data-n")], area = q.querySelector("textarea");
        if (!kept) return;
        each(ticks(q), function (input) { input.checked = kept.pick.indexOf(input.value) >= 0; });
        if (document.activeElement !== area) {
          area.value = kept.note;
          grow(area);
        }
      });
    }

    function entry() {
      var said = {}, given = read(), draft = store.boxes[slot];
      each(questions, function (q) {
        var n = q.getAttribute("data-n"), note = given[n].note.trim(), pick = given[n].pick;
        if (/\?/.test(note) && pick.join("\n") === advised(q).join("\n")) pick = [];
        said[n] = pick.filter(Boolean).concat(note ? [note] : []).join(" — ");  // "Other" is its text alone
      });
      var made = compose(said, title, filed().length > 0);
      if (made) {
        made.slot = slot;
        made.page = location.href;
        if (draft && draft.voices && draft.voices.length) made.voices = draft.voices;
        if (draft && draft.files && draft.files.length) made.files = draft.files;
      }
      return made;
    }

    function said() {
      var draft = store.boxes[slot];
      return (draft && draft.voices) || [];
    }

    function filed() {
      var draft = store.boxes[slot];
      return (draft && draft.files) || [];
    }

    function changed() {
      update(said());
    }

    function update(voices, files) {
      store.boxes[slot] = { given: read(), id: "", voices: voices, files: files || filed() };  // a changed answer is a new one
      keep();
      words("");
      if (find(slot)) {
        var made = entry();
        if (made) put(made);
        else remove(slot);
      }
      ready();
    }

    var spoken = [], first = questions.length ? questions[0].getAttribute("data-n") : "";
    each(questions, function (q) {
      var area = q.querySelector("textarea"), n = q.getAttribute("data-n");
      each(ticks(q), function (input) {
        input.addEventListener("change", function () {
          changed();
          if (input.checked && input.hasAttribute("data-other")) area.focus();
        });
      });
      area.addEventListener("input", changed);
      growing(area);
      spoken.push(composer({
        area: area,
        tell: words,
        mine: function (held) { return String(held.n || first) === n; },
        voices: {
          list: said,
          add: function (voice) {
            voice.n = n;
            update(said().concat([voice]));
          },
          drop: function (id) { update(said().filter(function (voice) { return voice.id !== id; })); }
        },
        files: {
          list: filed,
          add: function (file) {
            file.n = n;
            update(said(), filed().concat([file]));
          },
          drop: function (id) { update(said(), filed().filter(function (file) { return file.id !== id; })); }
        }
      }));
    });
    later.addEventListener("click", function () {
      var made = entry();
      if (busy || hearing || !made) return;
      words(put(made) ? "Set aside" : full());
    });
    now.addEventListener("click", function () {
      var made = entry();
      if (busy || hearing || !made) return;
      var draft = store.boxes[slot] || (store.boxes[slot] = { given: read(), id: "" });
      if (!draft.id) draft.id = newId();
      keep();
      var fields = payload(made);
      fields.request_id = draft.id;
      go(fields, words, function () {
        delete store.boxes[slot];
        store.sent[slot] = { at: Date.now(), text: told(made) };
        if (find(slot)) remove(slot);  // the answer sent now replaces the one put aside
        keep();
        spoken.forEach(function (control) { control.draw(); });
        went(store.sent[slot].text, store.sent[slot].at);
      });
    });
    hooks.push({
      draw: function () {
        var draft = store.boxes[slot], sent = store.sent[slot];
        if (draft && draft.given) show(draft.given);
        if (sent && sent.at > shownAt && !draft && !find(slot)) went(sent.text, sent.at);  // with the stack, or from another tab
        if (find(slot)) words("Set aside");
        else if (/Set aside$/.test(tell.textContent)) words("");
      },
      ready: function () {
        each(questions, function (q) {
          q.querySelector("textarea").readOnly = busy;
          each(ticks(q), function (input) { input.disabled = busy; });
        });
        later.disabled = now.disabled = busy || hearing > 0 || !entry();
      }
    });
    return function (text) {  // answered some other way: by a file
      var at = Date.now();
      store.sent[slot] = { at: at, text: text };
      keep();
      went(text, at);
    };
  }


  function dropping(root, task, answered) {
    var zone = root.querySelector(".drop-zone"), input = root.querySelector("input"), list = root.querySelector(".dropped");
    var words = teller(root.querySelector(".say")), longest = Number(root.getAttribute("data-longest"));
    var waiting = [], going = false;
    root.hidden = false;

    function carriesFiles(event) {
      var types = event.dataTransfer && event.dataTransfer.types;
      return !!types && Array.prototype.indexOf.call(types, "Files") >= 0;
    }
    ["dragover", "drop"].forEach(function (type) {  // a file that misses the zone must not replace the page
      window.addEventListener(type, function (event) { if (carriesFiles(event)) event.preventDefault(); });
    });
    zone.addEventListener("dragover", function (event) {
      if (carriesFiles(event)) zone.classList.add("over");
    });
    zone.addEventListener("dragleave", function () { zone.classList.remove("over"); });
    zone.addEventListener("drop", function (event) {
      zone.classList.remove("over");
      if (!carriesFiles(event)) return;
      event.preventDefault();
      take(event.dataTransfer.files);
    });
    input.addEventListener("change", function () {
      take(input.files);
      input.value = "";  // the same file may be picked again
    });

    function take(files) {
      each(files, function (file) { waiting.push(file); });
      next();
    }

    function next() {
      if (going || !waiting.length) return;
      var file = waiting.shift();
      if (!file.size) return refuse(file, "empty, or it is a folder");
      if (file.size > longest) return refuse(file, "over " + Math.floor(longest / 1048576) + " MB");
      going = true;
      words(file.name + ": sending…");
      var request = new XMLHttpRequest();
      request.open("POST", uploader + "?task=" + encodeURIComponent(task) + "&id=" + newId()
                   + "&name=" + encodeURIComponent(file.name));
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.upload.addEventListener("progress", function (event) {
        if (event.lengthComputable) words(file.name + ": " + Math.floor(100 * event.loaded / event.total) + "%");
      });
      request.addEventListener("load", function () { ended(file, request.status, request.responseText); });
      request.addEventListener("error", function () { ended(file, 0, ""); });
      request.send(file);
    }

    function refuse(file, because) {
      list.append(make("li", "failed", "✗ " + file.name + ": " + because));
      words("");
      next();
    }

    function ended(file, status, text) {
      going = false;
      if (status !== 202) return refuse(file, failure(status));
      var body = {};
      try { body = JSON.parse(text); } catch (error) { /* its name is still known */ }
      list.append(make("li", "", "✓ " + (body.name || file.name) + ", passed on to firstmate"));
      words("");
      answered(body.text || "File dropped: " + (body.name || file.name));
      next();
    }

    function failure(status) {
      return status === 429 ? "too many files this hour, later"
        : status === 413 ? "too heavy"
        : status === 404 ? "this card no longer takes a file"
        : status === 507 ? "no room to keep it on the server"
        : status === 502 || status === 503 ? "kept, but firstmate was not told: drop it again"
        : "not sent, drop it again";
    }
  }


  each(document.querySelectorAll("[data-ship-todo]"), function (form) {
    var area = form.querySelector("textarea"), pick = form.querySelector("select"), now = form.querySelector(".now");
    var words = teller(form.querySelector(".say"));
    var draft = { text: "", id: "" };
    var said = [], files = [];  // its recordings, its files
    form.hidden = false;
    var composed = composer({
      area: area,
      tell: words,
      voices: {
        list: function () { return said; },
        add: function (voice) {
          said.push(voice);
          draft.id = "";
        },
        drop: function (id) {
          said = said.filter(function (voice) { return voice.id !== id; });
          draft.id = "";
        }
      },
      files: {
        list: function () { return files; },
        add: function (file) {
          files.push(file);
          draft.id = "";
        },
        drop: function (id) {
          files = files.filter(function (file) { return file.id !== id; });
          draft.id = "";
        }
      }
    });
    growing(area);

    function todo() {
      var whom = form.getAttribute("data-for") || "me";
      each(form.querySelectorAll('input[name="for"]'), function (input) { if (input.checked) whom = input.value; });
      var made = { for: whom };
      var project = pick ? pick.value : form.getAttribute("data-project");
      if (project) made.project = project;
      return made;
    }

    area.addEventListener("input", function () { words(""); ready(); });
    each(form.querySelectorAll('input[name="for"]'), function (input) { input.addEventListener("change", function () { draft.id = ""; }); });
    if (pick) pick.addEventListener("change", function () { draft.id = ""; });
    now.addEventListener("click", function () {
      var text = area.value.trim();
      if (busy || hearing || !(text || said.length || files.length)) return;
      if (!draft.id || draft.text !== area.value) draft = { text: area.value, id: newId() };
      go(enclose(spoke({ todo: todo(), text: text, request_id: draft.id }, said), files), words, function () {
        area.value = "";
        grow(area);
        draft = { text: "", id: "" };
        said = [];
        files = [];
        composed.draw();
        words("Sent to firstmate · " + clock(Date.now()));
      });
    });
    hooks.push({
      draw: function () {},
      ready: function () {
        area.readOnly = busy;
        now.disabled = busy || hearing > 0 || !(area.value.trim() || said.length || files.length);
      }
    });
  });


  each(document.querySelectorAll("[data-ship-step]"), function (take) {
    var button = take.querySelector("button"), words = teller(take.querySelector(".say"));
    var id = "", went = false;
    take.hidden = false;
    button.addEventListener("click", function () {
      if (busy || went) return;
      id = id || newId();
      var made = { for: button.getAttribute("data-for"), project: button.getAttribute("data-project") };
      go({ todo: made, text: button.getAttribute("data-step"), request_id: id }, words, function () {
        went = true;
        each(take.querySelectorAll("button"), function (other) { other.remove(); });
        words(button.getAttribute("data-went"));
        take.className = "taken";
      });
    });
    hooks.push({
      draw: function () {},
      ready: function () { button.disabled = busy || went; }
    });
  });


  each(document.querySelectorAll("details.ideas-group"), function (fold) {
    var ideas = fold.querySelectorAll("[data-ship-idea]"), marks = {}, dropped = false;
    each(ideas, function (idea) {
      var mark = idea.getAttribute("data-ship-idea"), later = idea.querySelector("[data-ship-later]");
      marks[mark] = true;
      later.addEventListener("click", function () {
        if (busy) return;
        store.later[mark] = Date.now();
        keep();
        lay();
      });
    });
    Object.keys(store.later).forEach(function (mark) {
      if (!marks[mark]) { delete store.later[mark]; dropped = true; }
    });
    if (dropped) keep();

    function lay() {
      var left = 0;
      each(fold.querySelectorAll("[data-ship-ideas-of]"), function (project) {
        var shown = 0;
        each(project.querySelectorAll("[data-ship-idea]"), function (idea) {
          idea.hidden = store.later.hasOwnProperty(idea.getAttribute("data-ship-idea"));
          if (!idea.hidden) shown++;
        });
        project.hidden = !shown;
        left += shown;
      });
      fold.querySelector(".count").textContent = String(left);
      fold.hidden = !left;
    }
    hooks.push({
      draw: lay,
      ready: function () { each(fold.querySelectorAll("[data-ship-later]"), function (later) { later.disabled = busy; }); }
    });
  });


  each(document.querySelectorAll("[data-ship-verdict]"), function (form) {
    var task = form.getAttribute("data-ship-verdict");
    var fix = form.querySelector(".fix"), area = fix.querySelector("textarea"), now = fix.querySelector(".now");
    var good = form.querySelector(".good"), bad = form.querySelector(".bad");
    var words = teller(form.querySelector(".say"));
    var draft = {}, said = [], files = [], went = false;
    form.hidden = false;
    composer({
      area: area,
      tell: words,
      voices: {
        list: function () { return said; },
        add: function (voice) { said.push(voice); draft.id = ""; },
        drop: function (id) { said = said.filter(function (voice) { return voice.id !== id; }); draft.id = ""; }
      },
      files: {
        list: function () { return files; },
        add: function (file) { files.push(file); draft.id = ""; },
        drop: function (id) { files = files.filter(function (file) { return file.id !== id; }); draft.id = ""; }
      }
    });
    growing(area);

    function send(word, text) {
      if (busy || hearing || went) return;
      if (!draft.id || draft.word !== word || draft.text !== text) draft = { word: word, text: text, id: newId() };
      var fields = { verdict: { task: task, word: word }, request_id: draft.id };
      if (word !== "good") fields.text = text;
      go(word === "good" ? fields : enclose(spoke(fields, said), files), words, function () {
        went = true;
        ready();
        location.reload();
      });
    }

    good.addEventListener("click", function () { send("good", ""); });
    bad.addEventListener("click", function () {
      fix.hidden = false;
      area.focus();
    });
    area.addEventListener("input", function () { words(""); ready(); });
    now.addEventListener("click", function () {
      var text = area.value.trim();
      if (text || said.length || files.length) send("fix", text);
    });
    hooks.push({
      draw: function () {},
      ready: function () {
        good.disabled = bad.disabled = busy || went;
        area.readOnly = busy || went;
        now.disabled = busy || went || hearing > 0 || !(area.value.trim() || said.length || files.length);
      }
    });
  });


  function load() {
    var kept;
    try {
      kept = JSON.parse(localStorage.getItem(key)) || { english: 1 };  // nothing older
    } catch (e) {
      kept = { english: 1 };
    }
    kept.stack = Array.isArray(kept.stack) ? kept.stack : [];
    kept.voices = Array.isArray(kept.voices) ? kept.voices : [];
    kept.files = Array.isArray(kept.files) ? kept.files : [];
    kept.boxes = kept.boxes || {};
    kept.sent = kept.sent || {};
    kept.later = kept.later || {};
    if (!kept.english && OLDER.words) inEnglish(kept);  // none if served raw: not yet
    var month = Date.now() - 30 * 86400000;
    Object.keys(kept.sent).forEach(function (slot) {
      if (!(kept.sent[slot] && kept.sent[slot].at > month)) delete kept.sent[slot];  // also a bare time, as once kept
    });
    return kept;
  }

  function inEnglish(kept) {
    function turned(text) {
      if (typeof text !== "string") return text;
      if (OLDER.words.hasOwnProperty(text)) return OLDER.words[text];
      for (var old in OLDER.openings) if (text.indexOf(old) === 0) return OLDER.openings[old] + text.slice(old.length);
      for (old in OLDER.endings) {
        var rest = text.slice(0, -old.length);
        if (text.slice(-old.length) === old && /(^|\n)\+ \d+$/.test(rest)) return rest + OLDER.endings[old];
      }
      return text;
    }
    function voices(list) {
      (Array.isArray(list) ? list : []).forEach(function (voice) { if (voice && voice.failed) voice.failed = turned(voice.failed); });
    }
    kept.stack.forEach(function (entry) {
      if (!entry) return;
      entry.unpictured = turned(entry.unpictured);
      entry.label = turned(entry.label);
      voices(entry.voices);
    });
    voices(kept.voices);
    Object.keys(kept.boxes).forEach(function (slot) { if (kept.boxes[slot]) voices(kept.boxes[slot].voices); });
    Object.keys(kept.sent).forEach(function (slot) { if (kept.sent[slot]) kept.sent[slot].text = turned(kept.sent[slot].text); });
    kept.english = 1;
    try {
      localStorage.setItem(key, JSON.stringify(kept));
    } catch (e) { /* private window: again next time */ }
  }

  function keep() {
    try {
      localStorage.setItem(key, JSON.stringify(store));
    } catch (e) { /* private window: what is kept lives as long as the page */ }
  }

  function newId() {
    var bytes = new Uint8Array(12);
    crypto.getRandomValues(bytes);  // randomUUID needs https; the tailnet is plain http
    return Array.prototype.map.call(bytes, function (b) { return (b + 256).toString(16).slice(1); }).join("");
  }

  function each(things, f) {
    for (var i = 0; i < things.length; i++) f(things[i]);
  }

  function make(tag, name, text) {
    var element = document.createElement(tag);
    if (name) element.className = name;
    if (text) element.textContent = text;
    return element;
  }

  each(document.querySelectorAll("details"), function (details) { details.addEventListener("toggle", growAll); });
  window.addEventListener("resize", growAll);  // the 60% moves with the screen, and so does the text's wrapping
  redraw();

  function attach() {
    document.body.appendChild(host);
  }
  if (document.body) attach();
  else document.addEventListener("DOMContentLoaded", attach);
})();
