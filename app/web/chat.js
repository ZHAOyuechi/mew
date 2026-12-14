const $ = selector => document.querySelector(selector);
const viewport = $("#viewport");
const thread = $("#thread");
const composer = $("#composer");
const input = $("#message");
const send = $("#send");
const dialog = $("dialog");
const picker = $("#picker");
const conversations = [];
const segmenter = new Intl.Segmenter("zh", { granularity: "grapheme" });

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + name);
  svg.append(use);
  return svg;
}

const questions = [
  ["订单 1001 的状态如何", "订单 1001 的物流到哪了", "退货政策是什么", "邮费是多少"],
  ["收到的商品有破损怎么办？", "包裹显示签收但没收到？", "退货运费由谁承担？", "怎么查看退款进度？"],
  ["订单少发了商品怎么办？", "如何查询快递单号？", "换货需要保留包装吗？", "优惠券退款后能退回吗？"],
];
let page = 0;
function showQuestions() {
  const buttons = questions[page].map((question, i) => {
    const button = element("button", "");
    button.append(icon(["box", "truck", "return", "wallet"][i]), question, icon("arrow"));
    button.onclick = () => ask(question);
    return button;
  });
  $("#questions").replaceChildren(...buttons);
}
$("#shuffle").onclick = () => {
  page = (page + 1) % questions.length;
  showQuestions();
};
showQuestions();

function newChat() {
  return { log: element("div", "log"), draft: "", title: "", closed: false };
}
let chat = newChat();
let active = null;
let restoring = false;
const storageKey = "mew.current";

function remember() {
  try {
    if (chat.id) sessionStorage.setItem(storageKey, chat.id);
    else sessionStorage.removeItem(storageKey);
  } catch { /* A restricted browser can still chat until refresh. */ }
}

function updateComposer() {
  input.style.height = "";
  input.style.height = Math.max(38, input.scrollHeight) + "px";
  input.disabled = $("#emoji").disabled = restoring || chat.closed;
  input.placeholder = restoring ? "正在恢复对话…" : chat.closed ? "请新建对话继续咨询" : "输入你想咨询的问题…";
  send.disabled = input.disabled || (!active && !input.value.trim());
  send.classList.toggle("busy", !!active);
  send.querySelector("span").textContent = active ? (active.done ? "显示全部" : "停止") : "发送";
  $("#history").disabled = $("#new").disabled = !!active || restoring;
  $("#thread").setAttribute("aria-busy", String(!!active));
}

function switchChat(next) {
  chat.draft = input.value;
  chat = next;
  remember();
  thread.replaceChildren(chat.log);
  $("#welcome").hidden = !!chat.title;
  thread.hidden = !chat.title;
  input.value = chat.draft;
  updateComposer();
  viewport.scrollTop = viewport.scrollHeight;
  input.focus({ preventScroll: true });
}

$("#new").onclick = () => switchChat(newChat());
$("#history").onclick = () => {
  $("#chats").replaceChildren(...conversations.map(item => {
    const button = element("button", "");
    if (item === chat) button.setAttribute("aria-current", "true");
    button.append(element("span", "", item.title), element("time", "", item.time));
    button.onclick = () => {
      dialog.close();
      switchChat(item);
    };
    return button;
  }));
  dialog.showModal();
};
$("#close-history").onclick = () => dialog.close();
dialog.onclick = event => {
  if (event.target === dialog && !dialog.matches(":hover")) dialog.close();
};

function setPicker(open) {
  picker.hidden = !open;
  $("#emoji").setAttribute("aria-expanded", String(open));
}
$("#emoji").onclick = () => setPicker(picker.hidden);
for (const face of ["😊","😄","🥰","😉","🤔","😅","😢","😫","😮","😡","🙏","👍","👌","👏","❤️","🎉","📦","🐱"]) {
  const button = element("button", "", face);
  button.type = "button";
  button.onclick = () => {
    input.setRangeText(face, input.selectionStart, input.selectionEnd, "end");
    setPicker(false);
    input.focus();
    updateComposer();
  };
  picker.append(button);
}
document.addEventListener("click", event => {
  if (!event.target.closest("#emoji, #picker")) setPicker(false);
});
input.addEventListener("input", updateComposer);
input.addEventListener("keydown", event => {
  if (event.key === "Escape") setPicker(false);
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
    event.preventDefault();
    if (!active) composer.requestSubmit();
  }
});

function now() {
  return new Date().toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

function appendMessage(role, text, restored = false) {
  const line = element("article", "line " + role);
  const message = element("div", "message");
  const meta = element("div", "meta");
  if (role === "assistant") {
    line.append(element("div", "avatar"));
    meta.append("小喵");
  }
  if (!restored) meta.append(element("time", "", now()));
  const bubble = element("div", "bubble", text);
  message.append(meta, bubble);
  line.append(message);
  chat.log.append(line);
  return bubble;
}

const toolLabels = {
  query_order: ["box", "订单"], query_product: ["box", "商品"],
  query_logistics: ["truck", "物流"], query_faq: ["stars", "常见问题"],
  create_ticket: ["return", "人工工单"],
};

function showTool(bubble, { name, status }) {
  const [symbol, label] = toolLabels[name] || ["stars", "工具"];
  const states = { running: "执行中", success: name === "create_ticket" ? "已登记" : "已查到",
                   empty: "未查到", error: "执行失败", stopped: "已中断" };
  let badge = bubble.querySelector(".trace");
  if (!badge) {
    badge = element("div", "trace");
    badge.setAttribute("role", "status");
    bubble.prepend(badge);
  }
  badge.dataset.state = status;
  badge.replaceChildren(icon(symbol), element("span", "", label),
    element("code", "", name), element("span", "result", states[status]));
}

function answerText(target, text) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  target.replaceChildren(...parts.map((part, i) => i % 2 ? element("strong", "", part) : part));
}

async function restore() {
  let id;
  try { id = sessionStorage.getItem(storageKey); } catch { return; }
  if (!id) return;
  restoring = true;
  updateComposer();
  $("#welcome").hidden = true;
  thread.hidden = false;
  thread.replaceChildren(chat.log);
  chat.id = id;
  try {
    const response = await fetch("/chat/history", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: id }),
    });
    if (!response.ok) throw new Error(errors[response.status]);
    const { turns, closed } = await response.json();
    chat.closed = closed;
    chat.title = turns[0]?.question || "上次对话";
    chat.time = "已恢复";
    conversations.push(chat);
    for (const turn of turns) {
      appendMessage("user", turn.question, true);
      const bubble = appendMessage("assistant", "", true);
      answerText(bubble, turn.answer);
      if (turn.tool) showTool(bubble, turn.tool);
    }
    if (closed || !turns.length) chat.log.append(element("p", "notice",
      closed ? "对话已结束，可以新建对话。" : "上次回复未完成，可以继续提问。"));
  } catch (error) {
    chat.closed = true;
    chat.title = "无法恢复对话";
    chat.log.append(element("p", "notice", "暂时无法恢复这段对话，请刷新重试或新建对话。"));
  } finally {
    restoring = false;
    updateComposer();
    viewport.scrollTop = viewport.scrollHeight;
  }
}

// One network read may contain part of an event, or many events.
async function* streamEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) throw new Error("回复中断了，请重试。");
      buffer += value;
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop();
      for (const frame of frames) {
        const lines = frame.split(/\r?\n/);
        const event = lines.find(line => line.startsWith("event:"))?.slice(6).trim();
        if (event === "done") return;
        if (event === "error") throw new Error("小喵暂时无法回复，请稍后重试。");
        if (!["token", "tool", "session"].includes(event)) continue;
        const data = lines.filter(line => line.startsWith("data:")).map(line => line.slice(5));
        yield [event, JSON.parse(data.join("\n"))];
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

const errors = {
  403: "此对话的凭据已失效，请新建对话。",
  409: "上一条回复还未结束，请稍后重试。",
  413: "消息太长了，请分成几次发送。",
  422: "请检查消息内容后再试。",
  503: "暂时无法连接会话服务，请稍后重试。",
};

// Keep reading the stream while revealing buffered graphemes at a readable pace.
function typewriter(bubble, answer) {
  let queue = [];
  let timer;
  let text = "";
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
  let finish;
  const finished = new Promise(resolve => { finish = resolve; });

  function draw(flush = false) {
    clearTimeout(timer);
    const follow = viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop < 70;
    if (queue.length) {
      const n = flush || reducedMotion || document.hidden ? queue.length : Math.ceil(queue.length / 150);
      text += queue.splice(0, n).join("");
      bubble.className = "bubble typing";
      answer.textContent = text;
      if (follow) viewport.scrollTop = viewport.scrollHeight;
    }
    if (queue.length) timer = setTimeout(draw, 32);
    else {
      timer = null;
      if (active.done || flush) finish(text);
    }
  }

  return {
    push(chunk) {
      for (const { segment } of segmenter.segment(chunk)) queue.push(segment);
      if (!timer) timer = setTimeout(draw, 16);
    },
    end() {
      if (!timer) finish(text);
      return finished;
    },
    flush() { draw(true); },
  };
}

async function ask(question) {
  if (active || restoring || chat.closed || !question) return;
  setPicker(false);
  if (!chat.title) {
    chat.title = question;
    thread.replaceChildren(chat.log);
    thread.hidden = false;
    $("#welcome").hidden = true;
  }
  const index = conversations.indexOf(chat);
  if (index >= 0) conversations.splice(index, 1);
  chat.time = now();
  conversations.unshift(chat);

  appendMessage("user", question);
  const bubble = appendMessage("assistant", "");
  bubble.classList.add("waiting");
  const answer = element("span", "answer");
  bubble.append(answer);
  const writer = typewriter(bubble, answer);
  let trace;
  const controller = new AbortController();
  active = { controller, writer, done: false };
  input.value = "";
  updateComposer();
  viewport.scrollTop = viewport.scrollHeight;
  if (matchMedia("(pointer: fine)").matches) input.focus({ preventScroll: true });

  try {
    const response = await fetch("/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ session_id: chat.id, message: question }),
      signal: controller.signal,
    });
    if (!response.ok) {
      const detail = (await response.json()).detail;
      chat.closed = response.status === 403 || detail === "session_closed";
      if (detail === "session_closed") throw new Error("对话已结束，请新建对话。");
      throw new Error(errors[response.status] || "客服暂时不可用，请稍后重试。");
    }
    for await (const [event, data] of streamEvents(response)) {
      if (event === "session") {
        chat.id = data.session_id;
        remember();
      } else if (event === "tool") {
        trace = data;
        showTool(bubble, trace);
        viewport.scrollTop = viewport.scrollHeight;
      } else writer.push(data.text);
    }
    active.done = true;
    updateComposer();
    const text = await writer.end();
    // Support emphasis without inserting model-provided HTML.
    answerText(answer, text);
  } catch (error) {
    writer.flush();
    if (trace?.status === "running") showTool(bubble, { ...trace, status: "stopped" });
    const stopped = controller.signal.aborted;
    const message = stopped ? "已停止生成" :
      error instanceof TypeError || error instanceof SyntaxError ? "连接异常，请稍后重试。" : error.message;
    const notice = element("div", "notice", message);
    const retry = element("button", "", "重新发送");
    retry.onclick = () => {
      if (active) return;
      retry.remove();
      ask(question);
    };
    if (trace?.name === "create_ticket") notice.append(" 请先核实工单状态，避免重复提交。");
    else if (!chat.closed) notice.append(retry);
    bubble.after(notice);
    bubble.hidden = !bubble.textContent;
    viewport.scrollTop = viewport.scrollHeight;
  } finally {
    bubble.className = "bubble";
    active = null;
    updateComposer();
  }
}

composer.onsubmit = event => {
  event.preventDefault();
  if (!active) ask(input.value.trim());
  else if (active.done) active.writer.flush();
  else active.controller.abort();
};
updateComposer();
restore();
