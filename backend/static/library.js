const byId = id => document.getElementById(id);
const filter = byId("filter");
const dialog = document.querySelector("dialog");
let page = 1;
let latestList = 0;
let latestDetail = 0;

async function get(path, method = "GET", body) {
  const response = await fetch(path, {
    method,
    ...(body === undefined ? {} : {
      headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    })
  });
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "查询参数有误");
  return data;
}

function node(tag, text, cls) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  if (cls) element.className = cls;
  return element;
}

function jump(key, value) {
  filter.reset();
  filter.elements.namedItem(key).value = value;
  page = 1;
  loadCases();
}

function facet(key, label, count, max) {
  const button = node("button", label + " · " + count, "bucket");
  button.style.setProperty("--width", (max ? 100 * count / max : 0) + "%");
  button.disabled = count === 0;
  button.addEventListener("click", () => jump(key, label));
  return button;
}

function option(key, value) {
  const entry = node("option", value);
  entry.value = value;
  filter.elements.namedItem(key).append(entry);
}

async function loadOverview() {
  try {
    const stats = await get("/api/overview");
    byId("total").textContent = stats.total;
    for (const [label, count] of Object.entries(stats.materials)) {
      option("material_kind", label);
      byId("scope").append(facet("material_kind", label, count, stats.total));
    }
    const max = Math.max(...stats.categories.map(row => row.count));
    for (const {name, count} of stats.categories) {
      option("category", name);
      byId("categories").append(facet("category", name, count, max));
    }
    for (const {tag, count} of stats.tags) {
      option("tag", tag);
      const button = node("button", tag + " · " + count);
      button.addEventListener("click", () => jump("tag", tag));
      byId("tags").append(button);
    }
    for (const {topic} of stats.topics) option("topic", topic);
  } catch (error) {
    byId("scope").textContent = error.message;
  }
}

function meta(row) {
  return [row.material_kind, row.category, row.topic, row.date, row.case_number].filter(Boolean).join(" · ");
}

async function loadCases() {
  const stamp = ++latestList;
  const params = new URLSearchParams({page});
  for (const [key, value] of new FormData(filter)) if (value.trim()) params.set(key, value.trim());
  byId("status").textContent = "正在查询…";
  byId("items").replaceChildren();
  byId("prev").disabled = byId("next").disabled = true;
  try {
    const data = await get("/api/cases?" + params);
    if (stamp !== latestList) return;
    const pages = Math.max(1, Math.ceil(data.total / data.page_size));
    byId("status").textContent = data.total ? "共 " + data.total + " 份 · 第 " + page + " / " + pages + " 页" : "没有匹配的文书";
    byId("prev").disabled = page <= 1;
    byId("next").disabled = page >= pages;
    for (const row of data.items) {
      const article = node("article");
      const title = node("button", row.title, "case-button");
      title.addEventListener("click", () => openCase(row.id, row.title));
      article.append(node("div", meta(row), "meta"), title, node("p", row.summary));
      if (row.match === "semantic") article.append(node("p", "语义匹配", "meta"));
      byId("items").append(article);
    }
  } catch (error) {
    if (stamp === latestList) byId("status").textContent = error.message;
  }
}

async function openCase(id, title) {
  const stamp = ++latestDetail;
  const detail = byId("detail");
  byId("case-title").textContent = title;
  detail.textContent = "正在加载…";
  if (!dialog.open) dialog.showModal();
  try {
    const row = await get("/api/cases/" + encodeURIComponent(id));
    if (stamp !== latestDetail || !dialog.open) return;
    byId("case-title").textContent = row.title;
    detail.replaceChildren(node("p", meta(row), "meta"), node("p", row.summary));
    detail.append(studyControls(row));
    if (row.review) detail.append(node("p", row.review, "meta"));
    if (row.learning_question) detail.append(node("h3", "学习问题"), node("p", row.learning_question));
    if (row.mo_tags.length) detail.append(node("h3", "手法"), node("p", row.mo_tags.join("、")));
    if (row.evidence.length) {
      const list = node("ul");
      for (const text of row.evidence) list.append(node("li", text));
      detail.append(node("h3", "关键证据信息"), list);
    }
    const original = node("details");
    const pre = node("pre");
    original.append(node("summary", "英文原文"), pre);
    if (row.reference) {
      const characters = Array.from(row.original_text);
      const mark = node("mark", row.reference.quote);
      pre.append(characters.slice(0,row.reference.start).join(""), mark,
                 characters.slice(row.reference.end).join(""));
      const locate = node("button", "定位原文");
      locate.addEventListener("click", () => {
        original.open = true;
        mark.scrollIntoView({block: "center"});
      });
      detail.append(locate);
    } else {
      pre.textContent = row.original_text;
    }
    detail.append(original);
    const related = node("section");
    related.append(node("h3", "相似案例"));
    const modes = node("div", null, "tags");
    const results = node("div");
    let requestId = 0;
    for (const [mode, label] of [["summary", "找相似案情"], ["method", "找相似手法"]]) {
      const button = node("button", label);
      button.addEventListener("click", async () => {
        const current = ++requestId;
        results.textContent = "正在查找…";
        try {
          const data = await get("/api/cases/" + encodeURIComponent(id) + "/similar?mode=" + mode);
          if (current !== requestId || stamp !== latestDetail || !dialog.open) return;
          results.replaceChildren();
          if (mode !== data.mode) results.append(node("p", "本案缺少手法描述，已按案情查找。", "meta"));
          if (!data.items.length) results.append(node("p", "没有找到足够相似的文书。"));
          for (const item of data.items) {
            const entry = node("article");
            const open = node("button", item.title, "case-button");
            open.addEventListener("click", () => openCase(item.id, item.title));
            const reason = item.shared_tags.length
              ? item.match_reason + " · 共同标签 " + item.shared_tags.join("、") : item.match_reason;
            entry.append(open, node("p", reason, "meta"), node("p", item.summary));
            results.append(entry);
          }
        } catch (error) {
          if (current === requestId && stamp === latestDetail) results.textContent = error.message;
        }
      });
      modes.append(button);
    }
    related.append(modes, results);
    detail.append(related);
  } catch (error) {
    if (stamp === latestDetail) detail.textContent = error.message;
  }
}

filter.addEventListener("submit", event => { event.preventDefault(); page = 1; loadCases(); });
filter.addEventListener("reset", () => setTimeout(() => {
  if ([...new FormData(filter).values()].every(value => !value)) { page = 1; loadCases(); }
}, 0));
byId("prev").addEventListener("click", () => { --page; loadCases(); });
byId("next").addEventListener("click", () => { ++page; loadCases(); });

const selected = new Map();
const noteCache = new Map();
const topicForm = byId("topic-edit");
let editTopic = null;
let selectionRevision = 0;
let topicRevision = 0;

function button(label, action) {
  const el = node("button", label);
  el.type = "button";
  el.addEventListener("click", action);
  return el;
}

function caseLink(id, title) {
  return button(title, () => openCase(id, title));
}

function refreshSelection() {
  byId("selection-count").textContent = "· 已选 " + selected.size + " 份";
  const list = byId("study-selection");
  list.replaceChildren();
  for (const row of selected.values()) {
    const line = node("div", null, "tags");
    line.append(caseLink(row.id, row.title), button("移除", () => toggleCompare(row)));
    list.append(line);
  }
  byId("run-compare").disabled = byId("draft-topic").disabled = selected.size < 2;
}

function toggleCompare(row) {
  if (selected.has(row.id)) selected.delete(row.id);
  else if (selected.size < 5) selected.set(row.id, row);
  else return false;
  ++selectionRevision;
  byId("compare-result").replaceChildren();
  refreshSelection();
  return true;
}

async function refreshNotes() {
  const {items} = await get("/api/notes");
  noteCache.clear();
  byId("saved-notes").replaceChildren();
  for (const item of items) {
    noteCache.set(item.case_id, item);
    const entry = node("p", null, "tags");
    entry.append(caseLink(item.case_id, item.title));
    if (item.favorite) entry.append(node("span", "已收藏", "meta"));
    if (item.note) entry.append(node("span", item.note));
    byId("saved-notes").append(entry);
  }
}

function studyControls(row) {
  const area = node("div", null, "study-detail");
  const actions = node("div", null, "tags");
  const status = node("span", null, "meta");
  status.setAttribute("role", "status");
  const selectedLabel = () => selected.has(row.id) ? "移出对比" : "加入对比";
  const choose = button(selectedLabel(), () => {
    if (!toggleCompare(row)) {
      status.textContent = "最多对比 5 份文书。";
      return;
    }
    choose.textContent = selectedLabel();
    status.textContent = "已选 " + selected.size + " 份，可在对比与学习记录中查看。";
  });
  const record = noteCache.get(row.id);
  let favorite = record?.favorite ?? false;
  const note = node("textarea");
  note.rows = 3;
  note.maxLength = 20000;
  note.value = record?.note ?? "";
  const noteLabel = node("label", "学习笔记");
  noteLabel.append(note);
  const saveFavorite = button(favorite ? "取消收藏" : "收藏", async () => {
    saveFavorite.disabled = true;
    try {
      const saved = await get("/api/notes/" + row.id, "PATCH", {favorite: !favorite});
      favorite = saved.favorite;
      saveFavorite.textContent = favorite ? "取消收藏" : "收藏";
      await refreshNotes();
    } catch (error) { status.textContent = error.message; }
    finally { saveFavorite.disabled = false; }
  });
  const saveNote = button("保存笔记", async () => {
    saveNote.disabled = true;
    try {
      await get("/api/notes/" + row.id, "PATCH", {note: note.value});
      status.textContent = "笔记已保存。";
      await refreshNotes();
    } catch (error) { status.textContent = error.message; }
    finally { saveNote.disabled = false; }
  });
  const points = node("div");
  const getPoints = button("查看学习要点", async () => {
    getPoints.disabled = true;
    try {
      const result = await get("/api/cases/" + row.id + "/learning-points", "POST");
      const list = node("ul");
      for (const point of result.points) {
        const item = node("li");
        item.append(node("p", point.text), node("span", point.source, "meta"));
        if (point.reference) {
          const excerpt = node("details");
          excerpt.append(node("summary", "查看该证据的原文"), node("blockquote", point.reference.quote));
          item.append(excerpt);
        }
        list.append(item);
      }
      points.replaceChildren(list);
      if (!result.points.length) points.textContent = "本案暂无可摘取的学习要点。";
    } catch (error) { status.textContent = error.message; }
    finally { getPoints.disabled = false; }
  });
  actions.append(choose, saveFavorite, getPoints);
  area.append(actions, points, noteLabel, saveNote, status);
  return area;
}

byId("run-compare").addEventListener("click", async () => {
  const target = byId("compare-result");
  const revision = selectionRevision;
  target.textContent = "正在对比…";
  try {
    const {cases} = await get("/api/compare", "POST", {case_ids: [...selected.keys()]});
    if (revision !== selectionRevision) return;
    const table = node("table");
    const header = table.createTHead().insertRow();
    header.append(node("th", "维度"));
    for (const item of cases) {
      const cell = node("th");
      cell.append(caseLink(item.id, item.title));
      header.append(cell);
    }
    const body = table.createTBody();
    for (const [label, field] of [["分类", "category"], ["案情", "summary"], ["手法", "mo_description"], ["证据", "evidence"], ["原文摘录", "reference"]]) {
      const line = body.insertRow();
      const heading = node("th", label);
      heading.scope = "row";
      line.append(heading);
      for (const item of cases) {
        const value = item[field];
        const content = Array.isArray(value) ? value.join("；") : value?.quote || value;
        line.append(node("td", content || (field === "category" ? item.material_kind : "待从原文核对")));
      }
    }
    const scroll = node("div", null, "compare-scroll");
    scroll.append(table);
    target.replaceChildren(scroll);
  } catch (error) {
    if (revision === selectionRevision) target.textContent = error.message;
  }
});

function showTopic(topic) {
  editTopic = topic;
  topicForm.elements.title.value = topic.title;
  topicForm.elements.content.value = topic.content;
  byId("save-topic").disabled = false;
  byId("topic-sources").replaceChildren(...topic.case_ids.map((id, index) =>
    caseLink(id, selected.get(id)?.title || "查看来源 " + (index + 1))
  ));
}

async function refreshTopics() {
  const {items} = await get("/api/topics");
  byId("saved-topics").replaceChildren(...items.map(item => button(item.title, async () => {
    const revision = ++topicRevision;
    try {
      const topic = await get("/api/topics/" + item.id);
      if (revision === topicRevision) showTopic(topic);
    } catch (error) { byId("study-status").textContent = error.message; }
  })));
}

byId("draft-topic").addEventListener("click", async () => {
  const title = topicForm.elements.title.value.trim();
  const revision = ++topicRevision;
  if (!title) { topicForm.elements.title.reportValidity(); return; }
  if (topicForm.elements.content.value.trim() && !window.confirm("用当前选择替换编辑区里的草稿？")) return;
  try {
    const topic = await get("/api/topics/draft", "POST", {title, case_ids: [...selected.keys()]});
    if (revision === topicRevision) showTopic(topic);
  } catch (error) { byId("study-status").textContent = error.message; }
});

topicForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!editTopic) return;
  const current = editTopic;
  byId("save-topic").disabled = true;
  try {
    const path = "/api/topics" + (current.id ? "/" + current.id : "");
    const stored = await get(path, current.id ? "PUT" : "POST", {
      title: topicForm.elements.title.value, content: topicForm.elements.content.value,
      case_ids: current.case_ids
    });
    if (editTopic === current) editTopic = stored;
    byId("study-status").textContent = "专题已保存。";
    await refreshTopics();
  } catch (error) { byId("study-status").textContent = error.message; }
  finally { byId("save-topic").disabled = false; }
});

byId("study").addEventListener("toggle", () => {
  if (byId("study").open) Promise.all([refreshNotes(), refreshTopics()]).catch(error => {
    byId("study-status").textContent = error.message;
  });
});
refreshSelection();
refreshNotes().catch(error => { byId("study-status").textContent = error.message; });
loadOverview();
loadCases();
