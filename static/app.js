// Small progressive enhancements (the app works without JS).
document.addEventListener("DOMContentLoaded", () => {
  // Persistent role-aware dashboard chatbot.
  const copilotToggle = document.getElementById("copilotToggle");
  const copilotPanel = document.getElementById("copilotPanel");
  const copilotClose = document.getElementById("copilotClose");
  const copilotMessages = document.getElementById("copilotMessages");
  const copilotForm = document.getElementById("copilotForm");
  const copilotRoot = document.getElementById("claimCopilot");
  const pageClaim = copilotForm && copilotForm.querySelector("input[name=claim_id]");
  const pageClaimId = pageClaim && pageClaim.value ? pageClaim.value : "";
  const historyKey = copilotRoot
    ? `claimsphere.chat.${copilotRoot.dataset.sessionKey}`
    : "";
  let activeClaimId = "";
  let lastPageClaimId = "";

  function storeChat() {
    if (!historyKey || !copilotMessages) return;
    try {
      const history = [...copilotMessages.querySelectorAll(".copilot-message")]
        .map((item) => ({
          role: item.classList.contains("user") ? "user" : "bot",
          text: item.textContent || ""
        }))
        .slice(-60);
      sessionStorage.setItem(historyKey, JSON.stringify({
        history,
        activeClaimId,
        lastPageClaimId
      }));
    } catch (e) {}
  }

  function restoreChat() {
    if (!historyKey || !copilotMessages) return;
    try {
      const saved = JSON.parse(sessionStorage.getItem(historyKey) || "null");
      if (saved && Array.isArray(saved.history)) {
        while (copilotMessages.firstChild) copilotMessages.removeChild(copilotMessages.firstChild);
        saved.history.forEach((entry) => {
          if (!entry || !["user", "bot"].includes(entry.role) || typeof entry.text !== "string") return;
          const item = document.createElement("div");
          item.className = `copilot-message ${entry.role}`;
          item.textContent = entry.text;
          copilotMessages.appendChild(item);
        });
        activeClaimId = typeof saved.activeClaimId === "string" ? saved.activeClaimId : "";
        lastPageClaimId = typeof saved.lastPageClaimId === "string" ? saved.lastPageClaimId : "";
      }
    } catch (e) {}
    if (pageClaimId && pageClaimId !== lastPageClaimId) activeClaimId = pageClaimId;
    lastPageClaimId = pageClaimId;
    storeChat();
    copilotMessages.scrollTop = copilotMessages.scrollHeight;
  }

  restoreChat();
  if (copilotToggle && copilotPanel) {
    copilotToggle.addEventListener("click", () => {
      const opening = copilotPanel.hidden;
      copilotPanel.hidden = !opening;
      copilotToggle.setAttribute("aria-expanded", opening ? "true" : "false");
      if (opening) copilotPanel.querySelector("input").focus();
    });
  }
  if (copilotClose) copilotClose.addEventListener("click", () => {
    copilotPanel.hidden = true;
    copilotToggle.setAttribute("aria-expanded", "false");
  });
  if (copilotForm) copilotForm.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const input = copilotForm.querySelector("input[name=question]");
    const question = input.value.trim();
    if (!question) return;
    const formData = new FormData();
    formData.append("question", question);
    if (activeClaimId) formData.append("claim_id", activeClaimId);
    const userMessage = document.createElement("div");
    userMessage.className = "copilot-message user";
    userMessage.textContent = question;
    copilotMessages.appendChild(userMessage);
    input.value = "";
    const botMessage = document.createElement("div");
    botMessage.className = "copilot-message bot";
    botMessage.textContent = "Checking authorized claim information…";
    copilotMessages.appendChild(botMessage);
    storeChat();
    copilotMessages.scrollTop = copilotMessages.scrollHeight;
    try {
      const r = await fetch(copilotForm.dataset.url, {method: "POST", body: formData});
      const j = await r.json();
      if (Object.prototype.hasOwnProperty.call(j, "active_claim_id")) {
        activeClaimId = j.active_claim_id || "";
      }
      if (j.reset_chat) {
        while (copilotMessages.firstChild) copilotMessages.removeChild(copilotMessages.firstChild);
        botMessage.className = "copilot-message bot";
        copilotMessages.appendChild(botMessage);
      }
      botMessage.textContent = j.text || j.error || "I could not find an answer.";
      storeChat();
    } catch (e) {
      botMessage.textContent = "The assistant is temporarily unavailable. Please try again.";
      storeChat();
    }
    copilotMessages.scrollTop = copilotMessages.scrollHeight;
  });
  // Confirm overrides of the AI recommendation and remember reviewer name.
  const form = document.getElementById("actionForm");
  if (form) {
    const nameInput = form.querySelector("input[name=reviewer]");
    try { if (!nameInput.value) nameInput.value = localStorage.getItem("reviewerName") || ""; } catch (e) {}
    form.addEventListener("submit", (ev) => {
      const btn = ev.submitter;
      try { localStorage.setItem("reviewerName", nameInput.value); } catch (e) {}
      if (btn && btn.dataset.override && !confirm(`You are overriding the AI recommendation with "${btn.value}". This will be flagged in the audit trail. Continue?`)) {
        ev.preventDefault();
      }
      if (btn && btn.value === "Query") {
        const any = [...form.querySelectorAll("input[name=query_items]:checked")].length || form.querySelector("input[name=extra_query]").value.trim();
        if (!nameInput.value.trim()) { ev.preventDefault(); alert("Enter reviewer name."); }
        else if (!any && !form.querySelector("textarea[name=comments]").value.trim()) { ev.preventDefault(); alert("Select or add at least one query item."); }
      }
    });
  }
  // LLM reviewer brief
  const bb = document.getElementById("briefBtn");
  if (bb) bb.addEventListener("click", async () => {
    const out = document.getElementById("briefOut");
    out.hidden = false; out.textContent = "Generating grounded brief…";
    const r = await fetch(bb.dataset.url, { method: "POST" });
    const j = await r.json();
    out.textContent = j.text || j.error;
  });
  // LLM patient message
  const pf = document.getElementById("aiMsgForm");
  if (pf) pf.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const out = document.getElementById("aiMsgOut");
    out.hidden = false; out.textContent = "Writing your update…";
    const r = await fetch(pf.dataset.url, { method: "POST", body: new FormData(pf) });
    const j = await r.json();
    out.textContent = j.text || j.error;
  });

  // Grounded reviewer copilot
  const raf = document.getElementById("reviewerAiForm");
  const askReviewer = async () => {
    if (!raf) return;
    const out = document.getElementById("reviewerAiOut");
    const clausesOut = document.getElementById("reviewerAiClauses");
    const question = document.getElementById("reviewerAiQuestion").value.trim();
    if (!question) return;
    out.hidden = false;
    out.textContent = "Searching claim evidence and policy clauses…";
    clausesOut.textContent = "";
    const r = await fetch(raf.dataset.url, {method: "POST", body: new FormData(raf)});
    const j = await r.json();
    out.textContent = j.text || j.error;
    if (j.clauses) clausesOut.textContent = "Evidence: " + j.clauses.map(c => `${c.id} ${c.title}`).join(" · ");
  };
  if (raf) {
    raf.addEventListener("submit", async (ev) => { ev.preventDefault(); await askReviewer(); });
    document.querySelectorAll(".ai-prompt").forEach(button => button.addEventListener("click", () => {
      document.getElementById("reviewerAiQuestion").value = button.dataset.question;
      askReviewer();
    }));
  }
  const pab = document.getElementById("policyAiBtn");
  if (pab) pab.addEventListener("click", async () => {
    const out = document.getElementById("policyAiOut");
    out.hidden = false;
    out.textContent = "Retrieving relevant policy clauses…";
    const r = await fetch(pab.dataset.url, {method: "POST", body: new FormData()});
    const j = await r.json();
    out.textContent = j.text || j.error;
  });
  const hqb = document.getElementById("hospitalQueryBtn");
  if (hqb) hqb.addEventListener("click", async () => {
    const out = document.getElementById("hospitalQueryOut");
    out.hidden = false;
    out.textContent = "Preparing a document response guide…";
    const r = await fetch(hqb.dataset.url, {method: "POST"});
    const j = await r.json();
    out.textContent = j.text || j.error;
  });
});
