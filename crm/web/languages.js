/* Languages the agents speak: the picker used by chat and Voice Studio, and the
   customer's preferred language on Account 360. Loads after offers.js. */

// Mirrors GET /languages; replaced by the server's list once it loads.
let LANGS = [
  { code: "en", label: "English", native: "English" },
  { code: "hi", label: "Hindi", native: "हिन्दी" },
  { code: "hinglish", label: "Hinglish", native: "Hinglish" },
  { code: "pa", label: "Punjabi", native: "ਪੰਜਾਬੀ" },
  { code: "bgc", label: "Haryanvi", native: "हरियाणवी" },
  { code: "mr", label: "Marathi", native: "मराठी" },
  { code: "bn", label: "Bengali", native: "বাংলা" },
  { code: "ta", label: "Tamil", native: "தமிழ்" },
  { code: "kn", label: "Kannada", native: "ಕನ್ನಡ" },
  { code: "te", label: "Telugu", native: "తెలుగు" },
];
api(`${CMS}/languages`).then((r) => { if (r?.items?.length) LANGS = r.items; }).catch(() => {});

function languageLabel(code) {
  const l = LANGS.find((x) => x.code === code);
  return l ? (l.native && l.native !== l.label ? `${l.label} · ${l.native}` : l.label) : (code || "—");
}

/* <option>s for a language <select>. With auto=true the first option lets the
   agent follow the customer (their message, then their saved preference). */
function languageOptions(selected = "", auto = true) {
  const first = auto ? `<option value="">Follow the customer</option>` : "";
  return first + LANGS.map((l) => `<option value="${esc(l.code)}" ${l.code === selected ? "selected" : ""}>${esc(languageLabel(l.code))}</option>`).join("");
}

/* ---------------- Account 360: preferred language ---------------- */

async function renderLanguageChip() {
  const acc = state.accountId;
  const head = document.querySelector("#support-body .acct-title");
  if (!acc || !head || head.querySelector(".lang-chip")) return;
  let pref;
  try { pref = await api(`${CMS}/accounts/${acc}/language`); } catch (_) { return; }
  if (acc !== state.accountId || head.querySelector(".lang-chip")) return;
  const chip = document.createElement("button");
  chip.type = "button";
  chip.className = "lang-chip";
  chip.dataset.languageChange = "1";
  chip.title = canFeature("support", "contact_update") ? "Change the language agents use" : "Language agents use";
  chip.textContent = pref.is_default ? "English (default)" : languageLabel(pref.language);
  chip.setAttribute("aria-label", `Language agents use: ${chip.textContent}`);
  if (!canFeature("support", "contact_update")) chip.disabled = true;
  head.appendChild(chip);
}

const _renderAccountPanelLang = renderAccountPanel;
renderAccountPanel = async function renderAccountPanelLang() {
  const out = await _renderAccountPanelLang();
  renderLanguageChip();
  return out;
};

ACTION_GROUPS.forEach((g) => {
  if (g[0] === "Account" && !g[1].some(([, k]) => k === "language")) g[1].push(["contact_update", "language", "Change language"]);
});

const _openA360Lang = openA360ActionModal;
openA360ActionModal = async function openA360ActionModalLang(action, preset = {}) {
  if (action !== "language") return _openA360Lang(action, preset);
  let current = "";
  try { const p = await api(`${CMS}/accounts/${state.accountId}/language`); current = p.is_default ? "" : p.language; } catch (_) { /* default */ }
  return showHtmlModal("Change language", `<form data-form="x-language-set" class="form-grid">
    <p class="hint full">Agents open calls and chats in this language. It applies to every product the customer holds.</p>
    <div class="field full"><label for="ls-l">Language</label><select id="ls-l" name="language" required>${languageOptions(current || "en", false)}</select></div>
    <div class="full"><button class="btn" type="submit">Save</button></div></form>`);
};

document.addEventListener("click", (e) => {
  const chip = e.target.closest("[data-language-change]");
  if (chip && !chip.disabled) openA360ActionModal("language");
});

const _handleEnhanceFormLang = window.handleEnhanceForm;
window.handleEnhanceForm = async function handleEnhanceFormLang(kind, data, form) {
  if (kind !== "x-language-set") return _handleEnhanceFormLang ? _handleEnhanceFormLang(kind, data, form) : false;
  try {
    const out = await api(`${CMS}/accounts/${state.accountId}/language`, { method: "PUT", body: { language: data.language } });
    closeModal();
    toast(`Agents will now use ${out.label} with this customer.`, "ok");
    document.querySelectorAll("#support-body .lang-chip").forEach((c) => c.remove());
    renderLanguageChip();
  } catch (err) { toast(err.message, "error"); }
  return true;
};
