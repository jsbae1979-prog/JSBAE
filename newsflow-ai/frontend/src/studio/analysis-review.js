// Both the Studio panel and the progress dialog use the original local review form.
export function openAnalysisReview(runId, trigger) {
  if (!Number.isSafeInteger(runId) || runId < 1 || document.querySelector("dialog.news-review")) return;
  const path = "/news/curation/" + runId + "/review";
  const dialog = document.createElement("dialog");
  dialog.className = "news-review";
  dialog.setAttribute("aria-label", "저장된 분석 결과 검토");
  const header = document.createElement("header");
  const heading = document.createElement("h2");
  heading.textContent = "TOP 3 출처 검토 · #" + runId;
  const close = document.createElement("button");
  close.type = "button";
  close.textContent = "닫기";
  close.onclick = () => dialog.close();
  header.append(heading, close);
  const content = document.createElement("div");
  const message = document.createElement("p");
  message.setAttribute("role", "status");
  message.textContent = "저장된 분석을 불러오는 중입니다.";
  dialog.append(header, message, content);
  document.body.append(dialog);
  const controller = new AbortController();
  let saving = false;
  dialog.oncancel = event => { if (saving) event.preventDefault(); };
  dialog.addEventListener("close", () => {
    controller.abort();
    dialog.remove();
    if (trigger?.isConnected) trigger.focus();
  }, {once: true});
  dialog.showModal();
  async function load() {
    try {
      const response = await fetch(path, {cache: "no-store", signal: controller.signal});
      if (!response.ok) throw new Error();
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const original = page.querySelector('form[action="' + path + '"]');
      if (!original) throw new Error();
      // Recreate only local text and form controls. Never import a second navigation shell.
      const tags = new Set(["FORM","FIELDSET","LEGEND","LABEL","P","STRONG","BR","TEXTAREA","SELECT","OPTION","INPUT","BUTTON"]);
      const attrs = ["type","name","value","selected","required","maxlength","rows"];
      function copy(node) {
        if (node.nodeType === Node.TEXT_NODE) return document.createTextNode(node.textContent);
        if (!tags.has(node.nodeName)) return document.createDocumentFragment();
        const el = document.createElement(node.nodeName.toLowerCase());
        for (const attr of attrs) if (node.hasAttribute(attr)) el.setAttribute(attr, node.getAttribute(attr));
        for (const child of node.childNodes) el.append(copy(child));
        return el;
      }
      const form = copy(original);
      if (!form.elements.namedItem("csrf_token") || !form.elements.namedItem("confirmed")) throw new Error();
      for (const fields of Array.from(form.querySelectorAll("fieldset"))) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        const selected = fields.querySelector("select")?.selectedOptions[0]?.textContent;
        const title = selected || fields.querySelector("strong")?.textContent;
        summary.textContent = [fields.querySelector("legend")?.textContent, title].filter(Boolean).join(" · ");
        fields.replaceWith(details);
        details.append(summary, fields);
      }
      // Legacy group reviews include a read-only article list above their JSON editor.
      const catalogue = original.parentElement?.querySelector("details");
      if (catalogue) {
        const details = document.createElement("details");
        const summary = document.createElement("summary");
        summary.textContent = "수집 기사 번호와 제목";
        details.append(summary);
        for (const p of catalogue.querySelectorAll("p")) details.append(copy(p));
        content.append(details);
      }
      content.append(form);
      message.textContent = "기사와 문구를 확인한 뒤 저장하세요. 추가 API 비용은 없습니다.";
      form.onsubmit = async event => {
        event.preventDefault();
        if (saving) return;
        saving = true;
        const save = form.querySelector('[type="submit"]');
        save.disabled = close.disabled = true;
        message.textContent = "출처를 검증하고 있습니다.";
        try {
          const result = await fetch(path, {method: "POST", headers: {Accept:"application/json"},
            body: new URLSearchParams(new FormData(form)), redirect: "error"});
          const data = await result.json();
          if (!result.ok || data.runId !== runId || !data.saved) {
            throw new Error(typeof data.detail === "string" ? data.detail : "저장 상태를 확인해 주세요.");
          }
          dialog.close();
          window.location.reload();
        } catch (error) {
          message.textContent = error.message || "저장 상태를 확인해 주세요.";
          message.scrollIntoView({block:"nearest"});
        } finally { saving = false; save.disabled = close.disabled = false; }
      };
    } catch {
      if (!controller.signal.aborted) message.textContent = "검토 기록을 불러오지 못했습니다. 창을 닫고 작업 상태를 다시 확인하세요.";
    }
  }
  void load();
}

export function createReviewEntry(React) {
  return function ReviewEntry({collectionId}) {
    const [pending, setPending] = React.useState(null);
    React.useEffect(() => {
      setPending(null);
      if (!Number.isSafeInteger(collectionId) || collectionId < 1) return;
      const controller = new AbortController();
      async function read() {
        try {
          const response = await fetch("/api/curation/analysis-status?collection_context_id=" + collectionId,
            {cache:"no-store", signal:controller.signal});
          const value = response.ok && await response.json();
          if (!controller.signal.aborted) setPending(value && ((value.state === "failed" && value.canReview) || (value.state === "success" && value.titles?.length)) ? value : null);
        } catch { /* The standard progress dialog also reports connection failures. */ }
      }
      void read();
      window.addEventListener("newsflow-analysis-finished", read);
      return () => { controller.abort(); window.removeEventListener("newsflow-analysis-finished", read); };
    }, [collectionId]);
    if (pending?.state === "success") {
      return React.createElement("details", null,
        React.createElement("summary", null, "이번 수집 TOP 3 · #" + pending.runId),
        React.createElement("ol", null, pending.titles.map((title, index) =>
          React.createElement("li", {key:index}, title))));
    }
    return pending ? React.createElement("button", {type:"button", className:"primary",
      onClick: event => openAnalysisReview(pending.runId, event.currentTarget)}, "TOP 3 결과 검토 · #" + pending.runId) : null;
  };
}
